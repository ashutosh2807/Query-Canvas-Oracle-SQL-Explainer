"""Session-authenticated directory and file APIs."""

import codecs
import csv
import io
import json
import logging
import shutil
from functools import partial, wraps
from pathlib import PurePath
from tempfile import TemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import RequestDataTooBig
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError
from django.db.models import F, Q
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from organization.editor_preferences import get_editor_preferences
from organization.models import Section
from sql_analyzer import SUPPORTED_DIALECTS

from .archive_browser import browse_zip
from .document_previews import DOCUMENT_PREVIEW_EXTENSIONS, document_preview
from .file_types import SQL_EXTENSIONS, TEXT_EXTENSIONS, extension, is_editable_text
from .line_diff import build_line_diff
from .middleware import MAX_UPLOAD_FILES
from .models import DRIVE_SECTION, ROOT_FOLDERS, Entry, Kind, Share, default_quota
from .pdf_previews import pdf_text, render_page
from .policy import DrivePolicy, issue_share
from .services import (
    MAX_DEPTH, MAX_UPLOAD_FOLDERS, DriveError, open_blob, create_entries, delete_entries, delete_entry, folder_upload_entries,
    history_byte_limit, history_version_limit, parse_id, quota_values, storage_root, transfer_entries,
    update_entry, validate_name, walk_subtree,
)
from .transfer_receipts import TransferReplay, cancel_publication, publication, transfer_state
from .upload_checks import (
    ArchiveExpansionBudget,
    FILE_ACCEPT, FILE_PREVIEW_MAX_BYTES, IMAGE_TYPES, INVALID_TEXT, PDF_PREVIEW_MAX_BYTES,
    TEXT_PREVIEW_BYTES, binary_type_matches, checked_type, document_name,
    renamed_file, upload_scanner, validate_upload,
)
from .workspaces import workspace_folders


logger = logging.getLogger(__name__)


def private(response):
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def drive_api(*methods):
    def decorator(view):
        @wraps(view)
        def protect(request, *args, **kwargs):
            if not request.user.is_authenticated or not request.user.is_active:
                return private(JsonResponse({"error": "Sign in to access the workspace drive."}, status=401))
            if request.method not in methods:
                response = JsonResponse({"error": "That operation is not available."}, status=405)
                response["Allow"] = ", ".join(methods)
                return private(response)
            try:
                response = view(request, DrivePolicy(request.user), *args, **kwargs)
            except TransferReplay as exc:
                response = JsonResponse(exc.result, status=exc.status)
            except DriveError as exc:
                data = {"error": str(exc)}
                if exc.code:
                    data["code"] = exc.code
                response = JsonResponse(data, status=exc.status)
            except RequestDataTooBig:
                response = JsonResponse({"error": "This request exceeds the allowed size."}, status=413)
            except Entry.DoesNotExist:
                response = JsonResponse({"error": "That item was not found."}, status=404)
            except IntegrityError:
                response = JsonResponse({"error": "The item already exists or the directory changed. Refresh and retry."}, status=409)
            except OperationalError as exc:
                if "locked" not in str(exc).lower():
                    raise
                response = JsonResponse({
                    "error": "Another drive change is in progress. Try again.", "code": "drive_busy",
                }, status=409)
            except OSError:
                logger.exception("Workspace drive I/O failed")
                response = JsonResponse({"error": "The drive could not read or write the file."}, status=503)
            return private(response)
        return protect
    return decorator


@require_safe
@login_required
def index(request):
    return private(render(request, "drive/index.html", {
        "upload_extensions": FILE_ACCEPT,
        "upload_text_extensions": ",".join(sorted(TEXT_EXTENSIONS)),
        "upload_max_files": MAX_UPLOAD_FILES,
        "upload_max_folders": MAX_UPLOAD_FOLDERS,
        "upload_max_depth": MAX_DEPTH,
        "upload_max_file_bytes": settings.DRIVE_MAX_UPLOAD_BYTES,
        "upload_max_batch_bytes": settings.DRIVE_MAX_UPLOAD_BATCH_BYTES,
        "upload_max_text_bytes": text_limit(),
    }))


def json_body(request):
    try:
        data = json.loads(request.body)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise DriveError("Send a valid JSON object.") from exc
    if not isinstance(data, dict):
        raise DriveError("Send a valid JSON object.")
    return data


def section_value(value):
    if value not in (*Section.values, DRIVE_SECTION):
        raise DriveError("Choose a valid workspace section.")
    return value


def dialect_value(value):
    if not value:
        return "oracle"
    if not isinstance(value, str) or value.lower() not in SUPPORTED_DIALECTS:
        raise DriveError("Choose a supported SQL dialect.")
    return value.lower()


def serialize(entry, policy):
    return {
        "id": str(entry.pk), "name": entry.name, "kind": entry.kind, "section": entry.section,
        "parent": str(entry.parent_id) if entry.parent_id else None, "dialect": entry.dialect,
        "size": entry.size, "owner": entry.owner.get_username() if entry.owner_id else "System",
        "created_at": entry.created_at.isoformat(), "updated_at": entry.updated_at.isoformat(),
        "permissions": sorted(policy.permissions(entry)),
        "editable": is_editable_text(entry),
        "system_folder": entry.system_folder,
    }


def breadcrumb(entry, policy):
    path = []
    for item in policy.lineage(entry):
        if "view" not in policy.permissions(item):
            break
        path.append({"id": str(item.pk), "name": item.name})
    return list(reversed(path))


def ordered(rows):
    return sorted(rows, key=lambda row: (row.kind != Kind.FOLDER, row.name_key, str(row.pk)))


def list_entries(request, policy):
    folder = None
    folder_id = request.GET.get("folder") or request.GET.get("parent")
    if folder_id:
        folder = policy.require(policy.get_entry(parse_id(folder_id)))
        if folder.kind != Kind.FOLDER:
            raise DriveError("That item is not a folder.")
    roots, defaults = workspace_folders(request.user)

    if folder:
        children = Entry.objects.filter(parent=folder).select_related("owner")
        if folder.system_folder in ROOT_FOLDERS and not (policy.super_admin or policy.managed):
            children = children.filter(owner_id__in={request.user.pk, *policy.workspace_member_ids()})
        rows = list(children)
        policy.remember(rows)
    else:
        scopes = Q() if policy.super_admin else Q(owner=request.user, section__in=policy.own_sections) | Q(
            section__in=policy.managed,
        )
        if policy.bi_data_steward:
            scopes |= Q(section=Section.BI)
        candidates = list(Entry.objects.filter(
            scopes, Q(parent__isnull=True) | ~Q(section=F("parent__section")),
        ).exclude(system_folder__in=ROOT_FOLDERS).select_related("owner"))
        policy.remember(candidates)
        for share in policy.principal_grants:
            if policy.active(share):
                candidates.append(share.entry)
        missing_parents = {row.parent_id for row in candidates if row.parent_id not in policy.entries} - {None}
        policy.remember(Entry.objects.in_bulk(missing_parents).values())
        rows = []
        for row in {entry.pk: entry for entry in candidates}.values():
            parent = policy.entries.get(row.parent_id)
            if parent is None or "view" not in policy.permissions(parent):
                rows.append(row)

    if folder is None and request.GET.get("managed") == "1":
        rows.extend(roots.values())

    kind = request.GET.get("kind")
    if kind and kind not in Kind.values:
        raise DriveError("Choose a valid file type.")
    all_visible = set(policy.sections) | {
        share.entry.section for share in policy.principal_grants if policy.active(share)
    }
    return JsonResponse({
        "folder": serialize(folder, policy) if folder else None,
        "breadcrumbs": breadcrumb(folder, policy) if folder else [],
        "entries": [
            serialize(entry, policy) for entry in ordered(rows)
            if (not kind or entry.kind in {kind, Kind.FOLDER}) and "view" in policy.permissions(entry)
        ],
        "quota": quota_values(request.user.pk), "sections": list(policy.sections),
        "roots": {name: str(entry.pk) for name, entry in roots.items()},
        "defaults": {name: str(entry.pk) for name, entry in defaults.items()},
        "visible_sections": [key for key in Section.values if key in all_visible],
        "can_create": folder is None or "edit" in policy.permissions(folder),
    })


def create_destination(policy, data):
    if data.get("parent"):
        parent = policy.require(policy.get_entry(parse_id(data["parent"])), "edit")
        if parent.kind != Kind.FOLDER:
            raise DriveError("Choose a folder as the destination.")
        return parent.owner_id, parent.section, parent
    section = section_value(data.get("section") or DRIVE_SECTION)
    if section not in policy.own_sections:
        raise DriveError("You do not have access to create files in this section.", 403)
    return policy.user.pk, section, None


def authorize_destination(user, section, folder):
    current = DrivePolicy(user)
    if folder:
        current.require(folder, "edit")
    elif section not in current.own_sections:
        raise DriveError("You do not have access to create files in this section.", 403)


def text_limit(entry=None):
    limit = getattr(settings, "DRIVE_TEXT_MAX_BYTES", 16 * 1024 ** 2)
    if entry is not None and entry.kind == Kind.FILE:
        return min(limit, settings.DRIVE_MAX_UPLOAD_BYTES)
    return limit


def valid_diagram(value):
    return isinstance(value, dict) and isinstance(value.get("nodes"), list) and isinstance(value.get("edges"), list)


def document_bytes(kind, content, *, limit=None):
    if kind == Kind.DIAGRAM and isinstance(content, dict):
        try:
            content = json.dumps(content, ensure_ascii=False)
        except (ValueError, RecursionError) as exc:
            raise DriveError("The diagram is not valid JSON.") from exc
    if not isinstance(content, str):
        raise DriveError("Enter text to save this document.")
    if INVALID_TEXT.search(content):
        raise DriveError("The document contains invalid control characters.")
    try:
        raw = content.encode("utf-8")
    except UnicodeError as exc:
        raise DriveError("The document must contain valid UTF-8 text.") from exc
    if len(raw) > (text_limit() if limit is None else limit):
        raise DriveError("This document is too large to save in the editor.", 413)
    if kind == Kind.DIAGRAM:
        try:
            value = json.loads(content.removeprefix("\ufeff"))
        except (ValueError, RecursionError) as exc:
            raise DriveError("Choose a valid QueryCanvas diagram.") from exc
        if not valid_diagram(value):
            raise DriveError("Choose a valid QueryCanvas diagram with nodes and edges.")
    return raw


@drive_api("GET", "POST")
def entries(request, policy):
    if request.method == "GET":
        return list_entries(request, policy)
    data = json_body(request)
    owner_id, section, parent = create_destination(policy, data)
    kind = data.get("kind")
    if kind not in (Kind.FOLDER, Kind.SQL, Kind.DIAGRAM):
        raise DriveError("Choose a folder, SQL query, or workflow diagram.")
    spec = {"name": data.get("name"), "kind": kind}
    if kind != Kind.FOLDER:
        spec["name"] = document_name(validate_name(spec["name"]), kind)
        spec["chunks"] = (document_bytes(kind, data.get("content")),)
    if kind == Kind.SQL:
        spec["dialect"] = dialect_value(data.get("dialect"))
    created, = create_entries(owner_id, section, parent, [spec], actor=request.user,
                              authorize=lambda folder: authorize_destination(request.user, section, folder))
    return JsonResponse(serialize(created, policy), status=201)


def upload_manifest(post, field):
    if field not in post:
        return []
    values = post.getlist(field)
    if len(values) != 1:
        raise DriveError("Send one folder upload manifest.")
    try:
        paths = json.loads(values[0])
    except (ValueError, RecursionError) as exc:
        raise DriveError("Send a valid folder upload manifest.") from exc
    if not isinstance(paths, list):
        raise DriveError("Send a list of relative folder paths.")
    return paths


def upload_result(created, parent, policy, folder_upload):
    parent_id = parent.pk if parent else None
    roots = [item for item in created if item.parent_id == parent_id]
    owner = parent.owner if parent else policy.user
    for item in roots:
        item.owner = owner
    policy.remember(roots)
    response = {"entries": [serialize(item, policy) for item in roots]}
    if folder_upload:
        paths = {parent_id: ""}
        folders = {}
        for item in created:
            if item.kind == Kind.FOLDER:
                parent_path = paths[item.parent_id]
                path = f"{parent_path}/{item.name}" if parent_path else item.name
                paths[item.pk] = path
                folders[path] = str(item.pk)
        response["folders"] = folders
    return response


@drive_api("POST")
def upload(request, policy):
    def result(created, parent):
        return upload_result(created, parent, policy, folder_upload)

    receipt = publication(request, "upload", 201, result)
    if request.content_type != "multipart/form-data":
        raise DriveError("Upload files as a multipart form.", 415)
    files = request.FILES.getlist("files") + request.FILES.getlist("file")
    if upload_error := getattr(request, "drive_upload_error", None):
        raise DriveError(*upload_error)
    folder_upload = "paths" in request.POST or "folders" in request.POST
    if len(files) > MAX_UPLOAD_FILES or (not files and not folder_upload):
        raise DriveError(f"Choose between 1 and {MAX_UPLOAD_FILES} files per upload.")
    maximum = getattr(settings, "DRIVE_MAX_UPLOAD_BATCH_BYTES", 250 * 1024 ** 2)
    if sum(file.size for file in files) > maximum:
        raise DriveError("These files exceed the upload batch size limit.", 413)
    owner_id, section, parent = create_destination(policy, request.POST)
    specs = []
    for file in files:
        kind = Kind.SQL if checked_type(validate_name(file.name)) in SQL_EXTENSIONS else Kind.FILE
        specs.append({"name": file.name, "kind": kind, "chunks": file.chunks(),
                      "dialect": dialect_value(request.POST.get("dialect")) if kind == Kind.SQL else ""})
    if folder_upload:
        specs = folder_upload_entries(specs, upload_manifest(request.POST, "paths"), upload_manifest(request.POST, "folders"))
    if files:
        validator = partial(validate_upload, scanner=upload_scanner(), text_limit=text_limit(),
                            archive_budget=ArchiveExpansionBudget())
        for spec in specs:
            if "chunks" in spec:
                spec["validate"] = validator
    created = create_entries(owner_id, section, parent, specs, actor=request.user, receipt=receipt,
                             authorize=lambda folder: authorize_destination(request.user, section, folder))
    return JsonResponse(receipt.result if receipt else result(created, parent), status=201)


def authorize_transfer(user, rows, parent, permission):
    current = DrivePolicy(user)
    current.remember(rows)
    if parent:
        current.require(parent, "edit")
    for row in rows:
        current.require(row, permission)


@drive_api("POST")
def transfer(request, policy):
    data = json_body(request)
    operation = data.get("operation")
    if operation not in ("copy", "move"):
        raise DriveError("Choose copy or move.")
    copying = operation == "copy"
    status = 201 if copying else 200

    def result(transferred, _parent):
        response_policy = DrivePolicy(request.user)
        response_policy.remember(transferred)
        return {"entries": [serialize(entry, response_policy) for entry in transferred]}

    receipt = publication(request, operation, status, result)
    values = data.get("ids")
    if not isinstance(values, list) or not 1 <= len(values) <= 256:
        raise DriveError("Choose between 1 and 256 items to transfer.")
    permission = "download" if copying else "move"
    selected = [
        policy.require(policy.get_entry(entry_id), permission)
        for entry_id in dict.fromkeys(map(parse_id, values))
    ]
    if "parent" not in data:
        raise DriveError("Choose a folder or the Drive root.")
    parent = None
    if data["parent"] is not None:
        parent = policy.require(policy.get_entry(parse_id(data["parent"])), "edit")
        if parent.kind != Kind.FOLDER:
            raise DriveError("Choose a folder as the destination.")
    owner_id = parent.owner_id if parent else policy.user.pk
    transferred = transfer_entries(
        selected, parent, owner_id, copying=copying, receipt=receipt,
        authorize=lambda rows, destination: authorize_transfer(request.user, rows, destination, permission),
    )
    return JsonResponse(receipt.result if receipt else result(transferred, parent), status=status)


@drive_api("GET")
def transfer_status(request, policy, token):
    return JsonResponse(transfer_state(policy.user.pk, token))


@drive_api("POST")
def cancel_transfer(request, policy, token):
    return JsonResponse(cancel_publication(policy.user.pk, token))


@drive_api("POST")
def delete_items(request, policy):
    values = json_body(request).get("ids")
    if not isinstance(values, list) or not 1 <= len(values) <= 256:
        raise DriveError("Choose between 1 and 256 items to delete.")
    selected = [
        policy.require(policy.get_entry(entry_id), "delete")
        for entry_id in dict.fromkeys(map(parse_id, values))
    ]
    removed = delete_entries(selected, authorize=lambda rows: authorize_transfer(request.user, rows, None, "delete"))
    return JsonResponse({"deleted": removed})


@drive_api("GET", "PATCH", "DELETE")
def item(request, policy, entry_id):
    entry = policy.require(policy.get_entry(entry_id))
    if request.method == "GET":
        return JsonResponse(serialize(entry, policy))
    if entry.system_folder:
        raise DriveError("Drive's managed folders cannot be renamed, moved, or deleted.", 403)
    if request.method == "DELETE":
        policy.require(entry, "delete")
        delete_entry(entry, authorize=lambda rows: authorize_transfer(request.user, rows, None, "delete"))
        return JsonResponse({"deleted": True})
    policy.require(entry, "edit")
    data = json_body(request)
    expected = data.get("expected_updated_at")
    if expected is not None and (not isinstance(expected, str) or not expected or len(expected) > 40):
        raise DriveError("Send a valid file version.")
    parent = None
    if "parent" in data:
        policy.require(entry, "move")
        if data["parent"]:
            parent = policy.require(policy.get_entry(parse_id(data["parent"])), "edit")
            if parent.owner_id != entry.owner_id or parent.kind != Kind.FOLDER:
                raise DriveError("Move items to a folder owned by the same account.")
    content = None
    validator = None
    if "content" in data:
        if not is_editable_text(entry):
            raise DriveError("This file type cannot be edited as text.")
        if entry.kind == Kind.FILE and expected is None:
            raise DriveError("Send the file version before saving. Reopen this file and try again.")
        limit = text_limit(entry)
        content = document_bytes(entry.kind, data["content"], limit=limit)
        if entry.kind == Kind.FILE and (content or extension(entry.name) == ".json"):
            def validator(path, size):
                validate_upload(path, entry.name, size, upload_scanner(), limit)
    dialect = None
    if "dialect" in data:
        if entry.kind != Kind.SQL:
            raise DriveError("Only a SQL query has a dialect.")
        dialect = dialect_value(data["dialect"])
    edited = update_entry(
        entry, name=renamed_file(validate_name(data["name"]), entry.name, entry.kind) if "name" in data else None,
        parent_change="parent" in data, parent=parent, content=content, dialect=dialect, validate=validator,
        expected_updated_at=expected, authorize=lambda current, _: DrivePolicy(request.user).require(current, "edit"),
        authorize_move=lambda rows, destination: authorize_transfer(request.user, rows, destination, "move"),
        actor=request.user,
    )
    return JsonResponse(serialize(edited, policy))


def read_text_bytes(document, limit):
    with open_blob(document) as stream:
        raw = stream.read(limit + 1)
    if len(raw) != min(document.size, limit + 1):
        raise DriveError("The stored file size differs from the saved size. Check the file before editing.",
                         409, code="blob_missing")
    return raw


def read_text_content(document, limit):
    if document.size > limit:
        raise DriveError("This file is too large to open in the editor.", 413)
    raw = read_text_bytes(document, limit)
    try:
        return raw.decode("utf-8-sig"), raw.startswith(codecs.BOM_UTF8)
    except UnicodeError as exc:
        raise DriveError("This file is not valid UTF-8 text.") from exc


@drive_api("GET")
def item_text(request, policy, entry_id):
    entry = policy.require(policy.get_entry(entry_id))
    if not is_editable_text(entry):
        raise DriveError("Text preview is unavailable for this file type.")
    limit = text_limit(entry)
    content, utf8_bom = read_text_content(entry, limit)
    return JsonResponse({
        **serialize(entry, policy), "content": content, "max_bytes": limit,
        "utf8_bom": utf8_bom,
        "editor_preferences": get_editor_preferences(request.user),
    })


def editable_history(policy, entry_id):
    entry = policy.require(policy.get_entry(entry_id), "edit")
    if not is_editable_text(entry):
        raise DriveError("Version history is available for text files.")
    return entry


def serialize_version(version):
    try:
        with open_blob(version):
            available = True
    except (OSError, DriveError):
        available = False
    return {
        "id": str(version.pk), "number": version.number, "author": version.author or None,
        "available": available,
        "author_id": version.edited_by_id,
        "created_at": version.created_at.isoformat(), "size": version.size,
    }


def get_version(entry, version_id):
    version = entry.versions.filter(pk=version_id).first()
    if version is None:
        raise DriveError("That file version was not found.", 404)
    return version


@drive_api("GET")
def item_versions(request, policy, entry_id):
    entry = editable_history(policy, entry_id)
    paginator = Paginator(entry.versions.order_by("-number"), 15)
    page = paginator.get_page(request.GET.get("page", 1))
    return JsonResponse({
        "versions": [serialize_version(version) for version in page],
        "page": page.number, "pages": paginator.num_pages,
        "max_versions": history_version_limit(), "history_limit_bytes": history_byte_limit(),
    })


@drive_api("GET")
def item_version(request, policy, entry_id, version_id):
    entry = editable_history(policy, entry_id)
    version = get_version(entry, version_id)
    content, utf8_bom = read_text_content(version, text_limit(entry))
    return JsonResponse({**serialize_version(version), "content": content, "utf8_bom": utf8_bom})


@drive_api("GET")
def item_version_diff(request, policy, entry_id, version_id):
    entry = editable_history(policy, entry_id)
    version = get_version(entry, version_id)
    previous = entry.versions.filter(number=version.number - 1).first()
    result = {"version": serialize_version(version), "previous": None,
              "hunks": [], "truncated": False, "identical": True}
    if previous is not None:
        limit = text_limit(entry)
        result["previous"] = serialize_version(previous)
        try:
            previous_text, _ = read_text_content(previous, limit)
            current_text, _ = read_text_content(version, limit)
        except DriveError as exc:
            result.update({"identical": False, "unavailable_reason": str(exc)})
        else:
            result.update(build_line_diff(previous_text, current_text))
    return JsonResponse(result)


def preview_mime(entry):
    if entry.kind != Kind.FILE or not entry.blob_id:
        return None
    suffix = extension(entry.name)
    if suffix in IMAGE_TYPES and entry.size <= FILE_PREVIEW_MAX_BYTES:
        return IMAGE_TYPES[suffix]
    if suffix == ".pdf" and entry.size <= PDF_PREVIEW_MAX_BYTES:
        return "application/pdf"
    return None


def tabular_text_preview(text, suffix, truncated):
    if truncated:
        end = max(text.rfind("\n"), text.rfind("\r"))
        text = text[:end + 1]
    rows = []
    width = 0
    try:
        source = io.StringIO(text, newline="")
        reader = csv.reader(source, delimiter="\t" if suffix == ".tsv" else ",", strict=True)
        for row in reader:
            if len(rows) == 100:
                truncated = True
                break
            width = max(width, min(len(row), 24))
            truncated |= len(row) > 24 or any(len(cell) > 500 for cell in row[:24])
            rows.append([cell[:500] for cell in row[:24]])
    except csv.Error as exc:
        if not truncated or str(exc) != "unexpected end of data":
            return None
    if not width:
        return None
    return {
        "kind": "document",
        "sections": [{
            "title": "Table preview",
            "columns": [str(column + 1) for column in range(width)],
            "rows": rows,
        }],
        "truncated": truncated,
    }


@drive_api("GET")
def item_preview(request, policy, entry_id):
    entry = policy.require(policy.get_entry(entry_id))
    suffix = extension(entry.name)
    if entry.kind in (Kind.SQL, Kind.DIAGRAM) or (entry.kind == Kind.FILE and suffix in TEXT_EXTENSIONS):
        content = read_text_bytes(entry, TEXT_PREVIEW_BYTES)
        truncated = len(content) > TEXT_PREVIEW_BYTES
        try:
            decoder = codecs.getincrementaldecoder("utf-8-sig")()
            value = decoder.decode(content[:TEXT_PREVIEW_BYTES], final=not truncated)
        except UnicodeError:
            value = None
        if value is not None and not INVALID_TEXT.search(value):
            if suffix in {".csv", ".tsv"}:
                table = tabular_text_preview(value, suffix, truncated)
                if table is not None:
                    return JsonResponse(table)
            return JsonResponse({"kind": "text", "text": value, "truncated": truncated})
        return JsonResponse({"kind": "unsupported", "message": "This file does not contain valid UTF-8 text."})
    if entry.kind == Kind.FILE and suffix == ".zip":
        with open_blob(entry) as stream:
            return JsonResponse(browse_zip(
                stream, entry.size, directory=request.GET.get("path", ""),
                page=request.GET.get("page", "1"), query=request.GET.get("q", ""),
            ))
    if entry.kind == Kind.FILE and suffix in DOCUMENT_PREVIEW_EXTENSIONS:
        with open_blob(entry) as stream:
            return JsonResponse(document_preview(stream, entry.name, entry.size))
    mime = preview_mime(entry)
    if mime:
        if "download" not in policy.permissions(entry):
            return JsonResponse({"kind": "unsupported", "message": "Download access is required for this preview."})
        preview = {"kind": "pdf" if mime == "application/pdf" else "image",
                   "mime_type": "image/png" if mime == "application/pdf" else mime,
                   "url": reverse("drive:preview_file", args=[entry.pk])}
        if mime == "application/pdf":
            preview["text_url"] = reverse("drive:preview_pdf_text", args=[entry.pk])
        return JsonResponse(preview)
    if suffix == ".pdf" or suffix in IMAGE_TYPES:
        return JsonResponse({"kind": "unsupported", "message": "This file is too large to preview. You can download it to open it."})
    return JsonResponse({"kind": "unsupported", "message": "A preview is unavailable for this file type."})


@drive_api("GET")
def item_preview_file(request, policy, entry_id):
    entry = policy.require(policy.get_entry(entry_id), "download")
    mime = preview_mime(entry)
    if not mime:
        raise DriveError("A preview is unavailable for this file.", 415)
    if mime == "application/pdf":
        page = request.GET.get("page", "1")
        if len(page) > 8 or not page.isascii() or not page.isdecimal() or int(page) < 1:
            raise DriveError("Choose a valid PDF page.")
        with open_blob(entry) as stream:
            data, count = render_page(stream.name, int(page))
        response = HttpResponse(data, content_type="image/png")
        response["X-Drive-Page-Count"] = str(count)
    else:
        stream = open_blob(entry)
        try:
            if not binary_type_matches(stream, extension(entry.name), entry.size):
                raise DriveError("The file contents do not match the preview type.", 415)
            stream.seek(0)
            response = FileResponse(stream, content_type=mime)
        except Exception:
            stream.close()
            raise
    response["Content-Security-Policy"] = "sandbox; default-src 'none'"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@drive_api("POST")
def item_preview_pdf_text(request, policy, entry_id):
    entry = policy.require(policy.get_entry(entry_id), "download")
    if preview_mime(entry) != "application/pdf":
        raise DriveError("PDF text preview is not available for this file.", 415)
    data = json_body(request)
    if "query" in data:
        query = data["query"]
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            raise DriveError("Enter up to 200 characters to find in the PDF.")
        operation, value = "search", query
    else:
        page = data.get("page")
        if type(page) is not int or not 1 <= page <= 99_999_999:
            raise DriveError("Choose a valid PDF page.")
        operation, value = "text", page
    with open_blob(entry) as stream:
        return JsonResponse(pdf_text(stream.name, operation, value))


@drive_api("GET")
def item_download(request, policy, entry_id):
    entry = policy.require(policy.get_entry(entry_id), "download")
    return FileResponse(open_blob(entry), as_attachment=True, filename=entry.name, content_type="application/octet-stream")


def distinct_archive_name(name, used, *, is_folder):
    candidate = name
    number = 2
    suffix = "" if is_folder else PurePath(name).suffix
    stem = name[:-len(suffix)] if suffix else name
    while candidate.casefold() in used:
        candidate = f"{stem} ({number}){suffix}"
        number += 1
    used.add(candidate.casefold())
    return candidate


@drive_api("POST")
def archive(request, policy):
    values = json_body(request).get("ids") if request.content_type == "application/json" else request.POST.getlist("ids")
    if not isinstance(values, list) or not 1 <= len(values) <= 256:
        raise DriveError("Choose between 1 and 256 items to archive.")
    selected = [policy.require(policy.get_entry(entry_id), "download") for entry_id in dict.fromkeys(map(parse_id, values))]
    selected_ids = {entry.pk for entry in selected}
    roots = [
        entry for entry in selected
        if not any(parent.pk in selected_ids for parent in policy.lineage(entry)[1:])
    ]
    max_bytes = getattr(settings, "DRIVE_ARCHIVE_MAX_BYTES", default_quota())
    used = set()
    members = []
    bytes_to_copy = 0
    for root in roots:
        paths = {}
        root_name = distinct_archive_name(validate_name(root.name), used, is_folder=root.kind == Kind.FOLDER)
        for entry, depth in walk_subtree(root):
            policy.remember([entry])
            policy.require(entry, "download")
            path = root_name if depth == 1 else f"{paths[entry.parent_id]}/{validate_name(entry.name)}"
            paths[entry.pk] = path
            members.append((entry, path))
            bytes_to_copy += entry.size
            if bytes_to_copy > max_bytes or len(members) > 5000:
                raise DriveError("The selected archive exceeds the workspace archive limit.", 413)
    output = TemporaryFile(dir=storage_root())
    try:
        with ZipFile(output, mode="w", compression=ZIP_DEFLATED, compresslevel=3, allowZip64=True) as zip_file:
            for entry, path in members:
                if entry.kind == Kind.FOLDER:
                    zip_file.writestr(f"{path}/", b"")
                else:
                    with open_blob(entry) as source, zip_file.open(path, mode="w", force_zip64=entry.size >= 2 * 1024 ** 3) as destination:
                        shutil.copyfileobj(source, destination, length=1024 ** 2)
        output.seek(0)
        return FileResponse(output, as_attachment=True, filename="workspace-files.zip", content_type="application/zip")
    except Exception:
        output.close()
        raise


def share_data(share, policy):
    return {
        "id": str(share.pk), "username": share.user.get_username() if share.user_id else None,
        "group": share.group.name if share.group_id else None, "permissions": share.permissions,
        "expires_at": share.expires_at.isoformat() if share.expires_at else None,
        "granted_by": share.granted_by.get_username(), "active": policy.active(share),
        "can_revoke": policy.can_revoke(share),
    }


@drive_api("GET", "POST")
def shares(request, policy, entry_id):
    entry = policy.require(policy.get_entry(entry_id), "delegate")
    if request.method == "POST":
        granted = issue_share(policy, entry, json_body(request))
        return JsonResponse(share_data(granted, policy), status=201)
    queryset = Share.objects.filter(entry=entry).select_related("entry", "granted_by", "user", "group")
    if not policy.is_manager(entry):
        queryset = queryset.filter(granted_by=request.user)
    return JsonResponse({"shares": [share_data(share, policy) for share in queryset.order_by("-created_at")]})


@drive_api("DELETE")
def revoke_share(request, policy, entry_id, share_id):
    entry = policy.require(policy.get_entry(entry_id))
    share = Share.objects.filter(entry=entry, pk=share_id).select_related("entry").first()
    if share is None or not policy.can_revoke(share):
        raise DriveError("That share was not found.", 404)
    share.delete()
    return JsonResponse({"deleted": True})
