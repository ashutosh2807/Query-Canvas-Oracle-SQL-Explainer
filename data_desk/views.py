"""Authenticated Data Desk API and downloads."""

import json
import logging
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, RequestDataTooBig
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from drive.models import Kind
from drive.policy import DrivePolicy
from drive.services import DriveError, create_entries, parse_id, validate_name
from drive.upload_checks import scan_upload, upload_scanner
from drive.views import authorize_destination, create_destination, open_blob, read_text_content, serialize
from drive.workspaces import workspace_folders
from etl.oracle import (
    OracleConfigurationError,
    OracleOperationError,
    open_oracle,
    oracle_profiles,
    oracle_target_fingerprint,
)
from organization.access import can_manage
from organization.models import Section

from .jobs import (
    MAX_INPUT_BYTES,
    TransferError,
    allowed_report_profiles,
    cancel_job,
    create_job,
    delete_job,
    job_directory,
    output_path,
    require_report_profile,
    write_input,
)
from .models import JobStatus, SavedWorkflow, TransferJob, TransferKind


log = logging.getLogger(__name__)
MAX_CONFIG_BYTES = 1024 ** 2


def api(*methods):
    def decorator(view):
        @never_cache
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return JsonResponse({"error": "Sign in to open Data Desk."}, status=401)
            if not can_manage(request.user, Section.FLOW):
                return JsonResponse({"error": "Data Desk requires Flow Manager administrator access."}, status=403)
            if request.method not in methods:
                response = JsonResponse({"error": "This operation is unavailable."}, status=405)
                response["Allow"] = ", ".join(methods)
                return response
            try:
                response = view(request, *args, **kwargs)
            except (DriveError, TransferError) as error:
                response = JsonResponse({"error": str(error)}, status=error.status)
            except RequestDataTooBig:
                response = JsonResponse({"error": "The request is too large."}, status=413)
            except OracleOperationError as error:
                response = JsonResponse({"error": str(error)}, status=502)
            except ValueError as error:
                response = JsonResponse({"error": str(error)}, status=400)
            except IntegrityError:
                response = JsonResponse({"error": "The destination or transfer changed. Refresh and try again."}, status=409)
            except OperationalError as error:
                if "locked" not in str(error).lower():
                    raise
                response = JsonResponse({"error": "Another transfer update is in progress. Try again."}, status=409)
            except OSError:
                log.exception("Data Desk storage request failed")
                response = JsonResponse({"error": "Data Desk could not read or write the file."}, status=503)
            response["X-Content-Type-Options"] = "nosniff"
            return response
        return wrapped
    return decorator


@never_cache
@login_required
@require_GET
def index(request):
    if not can_manage(request.user, Section.FLOW):
        raise PermissionDenied
    profiles, profile_error = {}, ""
    try:
        profiles = oracle_profiles(include_status=True)
    except OracleConfigurationError as error:
        profile_error = str(error)
    allowed = allowed_report_profiles()
    for name, state in profiles.items():
        state["report_allowed"] = allowed is None or name in allowed
    _, homes = workspace_folders(request.user)
    return render(request, "data_desk/index.html", {
        "profiles": profiles,
        "profile_error": profile_error,
        "query_folder_url": reverse("drive:index", query={"folder": homes["queries"].pk}),
    })


def _json_object(value):
    if isinstance(value, (str, bytes)):
        if len(value) > MAX_CONFIG_BYTES:
            raise TransferError("The transfer settings are too large.", 413)
        try:
            value = json.loads(value)
        except (ValueError, RecursionError) as error:
            raise TransferError("Send valid JSON transfer settings.") from error
    if not isinstance(value, dict):
        raise TransferError("Send the transfer settings as a JSON object.")
    return value


def _data(request, *, multipart=False):
    if request.content_type == "application/json":
        return _json_object(request.body)
    if multipart and request.content_type == "multipart/form-data":
        return request.POST
    raise TransferError("Send JSON or use a multipart form for attachments." if multipart else "Send a JSON request.", 415)


def _profile(value, *, optional=False):
    if optional and not value:
        return ""
    if not isinstance(value, str) or value not in oracle_profiles():
        raise TransferError("Choose a configured Oracle connection.")
    return value


def _kind(value):
    if value not in TransferKind.values:
        raise TransferError("Choose either Import or Export.")
    return value


def _name(value, fallback=None):
    name = value.strip() if isinstance(value, str) else ""
    name = name or fallback
    if not name or len(name) > 100 or not name.isprintable():
        raise TransferError("Enter a name up to 100 characters.")
    return name


def _export_config(config, user):
    queries = config.get("queries", [])
    if not isinstance(queries, list) or not 1 <= len(queries) <= 50 or any(not isinstance(query, dict) for query in queries):
        raise TransferError("Add one or more valid report queries.")
    policy = DrivePolicy(user)
    snapshot = []
    for query in queries:
        query = query.copy()
        if not query.get("sql") and query.get("drive_id"):
            entry = policy.require(policy.get_entry(parse_id(query["drive_id"])))
            if entry.kind != Kind.SQL:
                raise TransferError("Choose a SQL document from Drive.")
            query["sql"], _ = read_text_content(entry, MAX_CONFIG_BYTES)
        snapshot.append(query)
    result = {**config, "queries": snapshot}
    _check_config_size(result)
    return result


def _check_config_size(config):
    try:
        size = len(json.dumps(config, ensure_ascii=True, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as error:
        raise TransferError("Use valid JSON values in transfer settings.") from error
    if size > MAX_CONFIG_BYTES:
        raise TransferError("The transfer settings are too large.", 413)


def _validate_import_config(config):
    from .importing import _target_name, validate_import_mapping

    _target_name(config.get("table"))
    validate_import_mapping(config.get("mapping"))


@contextmanager
def _source(request, data):
    uploads = request.FILES.getlist("file")
    drive_id = data.get("drive_id")
    if len(uploads) > 1 or bool(uploads) == bool(drive_id):
        raise TransferError("Choose one source file from your computer or Drive.")
    if uploads:
        upload = uploads[0]
        name = validate_name(upload.name)
        if upload.size > MAX_INPUT_BYTES:
            raise TransferError("An import file can be up to 64 MiB.", 413)
        yield name, upload.chunks(), True
    else:
        policy = DrivePolicy(request.user)
        entry = policy.require(policy.get_entry(parse_id(drive_id)), "download")
        if entry.kind != Kind.FILE:
            raise TransferError("Choose a tabular file from Drive.")
        if entry.size > MAX_INPUT_BYTES:
            raise TransferError("An import file can be up to 64 MiB.", 413)
        with open_blob(entry) as stream:
            yield entry.name, iter(lambda: stream.read(64 * 1024), b""), False


def _write_source(directory, filename, chunks, scan):
    path = write_input(chunks, directory, filename)
    if scan:
        scan_upload(path, upload_scanner())
    return path


def _owned(model, user, object_id):
    instance = model.objects.filter(pk=object_id, owner=user).first()
    if instance is None:
        raise TransferError("That item was not found.", 404)
    return instance


def _serialize_job(item, *, detail=False):
    payload = {
        "id": str(item.pk), "kind": item.kind, "name": item.name, "profile": item.profile,
        "status": item.status, "done": item.done, "total": item.total, "message": item.message,
        "source_filename": item.source_filename,
        "created_at": item.created_at.isoformat(),
        "finished_at": item.finished_at.isoformat() if item.finished_at else None,
        "url": reverse("data_desk:job", args=[item.pk]),
        "delete_url": reverse("data_desk:job", args=[item.pk]) if item.status not in (JobStatus.QUEUED, JobStatus.RUNNING) else None,
        "cancel_url": reverse("data_desk:cancel", args=[item.pk]) if item.status in (JobStatus.QUEUED, JobStatus.RUNNING)
        and not item.committing and not item.cancel_requested else None,
        "retry_url": reverse("data_desk:retry", args=[item.pk]) if item.kind == TransferKind.EXPORT and item.target_fingerprint
        and item.status in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED) else None,
        "files": [
            {
                **file, "filename": Path(file["name"]).name,
                "url": reverse("data_desk:download", args=[item.pk, index]),
                "save_url": reverse("data_desk:save_file", args=[item.pk, index]),
            }
            for index, file in enumerate(item.files)
        ],
    }
    if detail:
        payload["config"] = item.config
    return payload


@api("POST")
def plan(request):
    from .exporting import plan_export

    config = _export_config(_json_object(_data(request).get("config")), request.user)
    return JsonResponse({"files": plan_export(config)})


@api("POST")
def bind_names(request):
    from .exporting import report_bind_names

    return JsonResponse({"names": report_bind_names(_data(request).get("sql"))})


@api("POST")
def preview(request):
    from .importing import preview_source

    data = _data(request, multipart=True)
    config = _json_object(data.get("config", "{}"))
    with TemporaryDirectory(prefix="querycanvas-import-preview-") as temporary, _source(request, data) as source:
        filename, chunks, scan = source
        path = _write_source(Path(temporary), filename, chunks, scan)
        result = preview_source(path, filename, config)
    return JsonResponse(result)


@api("POST")
def target(request):
    from .importing import inspect_target

    data = _data(request)
    profile = _profile(data.get("profile"))
    if not isinstance(data.get("table"), str):
        raise TransferError("Enter the Oracle table to import into.")
    with open_oracle(profile) as session:
        session.connection.call_timeout = min(session.profile.call_timeout_ms, 5000)
        columns = inspect_target(session, data["table"])
    return JsonResponse({"columns": columns})


@api("GET", "POST")
def jobs(request):
    from .exporting import plan_export

    if request.method == "GET":
        jobs = TransferJob.objects.filter(owner=request.user).defer("config").order_by("-created_at", "-id")
        page = Paginator(jobs, 25).get_page(request.GET.get("page"))
        return JsonResponse({"jobs": [_serialize_job(item) for item in page], "page": page.number, "pages": page.paginator.num_pages})
    data = _data(request, multipart=True)
    kind = _kind(data.get("kind"))
    profile = data.get("profile")
    target_fingerprint = oracle_target_fingerprint(profile)
    config = _json_object(data.get("config"))
    _check_config_size(config)
    name = _name(config.get("name"), "Report export" if kind == TransferKind.EXPORT else "Data import")
    item = TransferJob(owner=request.user, kind=kind, profile=profile, target_fingerprint=target_fingerprint,
                       config=config, name=name, message="Waiting for a worker.")
    if kind == TransferKind.EXPORT:
        require_report_profile(profile)
        item.config = _export_config(config, request.user)
        plan_export(item.config)
        create_job(item)
    else:
        _validate_import_config(config)
        directory = job_directory(item.id)
        try:
            with _source(request, data) as source:
                filename, chunks, scan = source
                directory.mkdir(parents=True, exist_ok=False)
                _write_source(directory, filename, chunks, scan)
                item.source_filename = filename
                if not config.get("name"):
                    item.name = filename[:100]
            create_job(item)
        except Exception:
            rmtree(directory, ignore_errors=True)
            raise
    return JsonResponse(_serialize_job(item, detail=True), status=201)


@api("GET", "DELETE")
def job(request, job_id):
    item = _owned(TransferJob, request.user, job_id)
    if request.method == "DELETE":
        delete_job(item)
        return HttpResponse(status=204)
    return JsonResponse(_serialize_job(item, detail=True))


@api("POST")
def cancel(request, job_id):
    return JsonResponse(_serialize_job(cancel_job(_owned(TransferJob, request.user, job_id)), detail=True))


@api("POST")
def retry(request, job_id):
    from .exporting import plan_export

    original = _owned(TransferJob, request.user, job_id)
    if original.kind != TransferKind.EXPORT or original.status not in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
        raise TransferError("Submit a new import from a source file, or wait for the current export to finish.", 409)
    require_report_profile(original.profile)
    if not original.target_fingerprint or original.target_fingerprint != oracle_target_fingerprint(original.profile):
        raise TransferError("The Oracle connection target could not be verified. Prepare a new export.", 409)
    plan_export(original.config)
    item = create_job(TransferJob(owner=request.user, kind=original.kind, name=original.name, profile=original.profile,
                                  target_fingerprint=original.target_fingerprint, config=original.config,
                                  message="Waiting for a worker."))
    return JsonResponse(_serialize_job(item, detail=True), status=201)


def _serialize_workflow(item):
    return {"id": str(item.id), "name": item.name, "kind": item.kind, "profile": item.profile, "config": item.config,
            "updated_at": item.updated_at.isoformat(), "url": reverse("data_desk:workflow", args=[item.id])}


@api("GET", "POST")
def workflows(request):
    from .exporting import plan_export

    saved = SavedWorkflow.objects.filter(owner=request.user).order_by("name", "id")
    if request.method == "GET":
        # Configuration bodies can be large. Load one when the user chooses it.
        return JsonResponse({"workflows": [
            {"id": str(item.id), "name": item.name, "kind": item.kind, "profile": item.profile,
             "updated_at": item.updated_at.isoformat(), "url": reverse("data_desk:workflow", args=[item.id])}
            for item in saved.defer("config")[:100]
        ]})
    data = _data(request)
    config = _json_object(data.get("config"))
    _check_config_size(config)
    kind = _kind(data.get("kind"))
    profile = _profile(data.get("profile"), optional=True)
    if kind == TransferKind.EXPORT:
        config = _export_config(config, request.user)
        plan_export(config)
    if data.get("id"):
        item = _owned(SavedWorkflow, request.user, parse_id(data["id"]))
    else:
        if saved.count() >= 100:
            raise TransferError("You can keep up to 100 saved workflows.", 409)
        item = SavedWorkflow(owner=request.user)
    item.kind, item.profile, item.config = kind, profile, config
    item.name = _name(data.get("name"))
    item.save()
    return JsonResponse(_serialize_workflow(item), status=201)


@api("GET", "DELETE")
def workflow(request, workflow_id):
    item = _owned(SavedWorkflow, request.user, workflow_id)
    if request.method == "GET":
        return JsonResponse(_serialize_workflow(item))
    item.delete()
    return JsonResponse({"deleted": True})


def _artifact(user, job_id, file_index):
    item = _owned(TransferJob, user, job_id)
    if item.status != JobStatus.SUCCEEDED or file_index >= len(item.files):
        raise TransferError("That report file was not found.", 404)
    name = item.files[file_index]["name"]
    path = output_path(item, name)
    if not path.is_file():
        raise TransferError("The report file has expired.", 404)
    return path, Path(name).name


@api("GET")
def download(request, job_id, file_index):
    path, filename = _artifact(request.user, job_id, file_index)
    return FileResponse(path.open("rb"), as_attachment=True, filename=filename, content_type="application/octet-stream")


@api("POST")
def save_file(request, job_id, file_index):
    path, filename = _artifact(request.user, job_id, file_index)
    data = _data(request)
    policy = DrivePolicy(request.user)
    if data.get("parent"):
        owner_id, section, parent = create_destination(policy, data)
    else:
        _, homes = workspace_folders(request.user)
        parent = homes["user_data"]
        owner_id, section = parent.owner_id, parent.section
    name = validate_name(data.get("name") or filename)
    if Path(name).suffix.lower() != Path(filename).suffix.lower():
        raise TransferError("Keep the report's original file extension.")
    with path.open("rb") as stream:
        [entry] = create_entries(owner_id, section, parent, [
            {"name": name, "kind": Kind.FILE, "chunks": iter(lambda: stream.read(64 * 1024), b"")},
        ], authorize=lambda folder: authorize_destination(request.user, section, folder), actor=request.user)
    return JsonResponse({"entry": serialize(entry, DrivePolicy(request.user))}, status=201)
