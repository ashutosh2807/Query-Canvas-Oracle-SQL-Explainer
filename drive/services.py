"""Private blob storage, directory invariants, and quota accounting."""

import logging
import os
import re
import unicodedata
import uuid
from itertools import batched
from pathlib import Path, PurePath

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import F

from .file_types import is_editable_text
from .models import DRIVE_SECTION, ROOT_FOLDERS, Entry, FileVersion, Kind, StorageQuota, default_quota
from . import recovery


logger = logging.getLogger(__name__)
MAX_DEPTH = 32
MAX_UPLOAD_FOLDERS = 512
HISTORY_MAX_VERSIONS = 25
HISTORY_MAX_BYTES = 128 * 1024 ** 2
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
RESERVED_NAMES = {"con", "prn", "aux", "nul", "clock$"} | {
    f"{prefix}{index}" for prefix in ("com", "lpt") for index in range(1, 10)
}


class DriveError(Exception):
    def __init__(self, message, status=400, *, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def validate_name(value):
    name = unicodedata.normalize("NFC", value.strip()) if isinstance(value, str) else ""
    if not name or len(name) > 160 or name.endswith(".") or INVALID_NAME.search(name):
        raise DriveError("Enter a name up to 160 characters without path separators or reserved characters.")
    if name.split(".", 1)[0].strip().casefold() in RESERVED_NAMES:
        raise DriveError("That name is reserved. Choose a different name.")
    return name


def parse_id(value):
    if not value:
        raise DriveError("Choose a valid item.", 404)
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise DriveError("That item was not found.", 404) from exc


def storage_root():
    root = Path(settings.DRIVE_STORAGE_ROOT)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def blob_path(blob_id):
    return Path(settings.DRIVE_STORAGE_ROOT) / blob_id.hex


def open_blob(entry):
    """Open an authorized file or revision. Repair a missing primary before serving any bytes."""
    if not entry.blob_id:
        raise DriveError("Open a file to use this action.")
    path = blob_path(entry.blob_id)
    try:
        stream = path.open("rb")
    except FileNotFoundError:
        try:
            recovery.restore_missing(entry.blob_id, path, entry.size)
            stream = path.open("rb")
        except (FileNotFoundError, recovery.InvalidCopy) as exc:
            logger.error("Drive blob %s unavailable (%s)", entry.blob_id, type(exc).__name__)
            raise DriveError("The file contents are unavailable.", 404, code="blob_missing") from exc
    if os.fstat(stream.fileno()).st_size != entry.size:
        stream.close()
        raise DriveError("The stored file size differs from the saved size. Check the file before editing.",
                         409, code="blob_missing")
    return stream


def remove_blob(blob_id):
    if blob_id is None:
        return
    remove_unreferenced([blob_id])


def remove_unreferenced(blob_ids):
    # A post-commit callback can raise even though the entries were committed.
    # Keep both copies if a reference survives or the database cannot confirm deletion.
    pending = set(blob_ids) - {None}
    try:
        for batch in batched(tuple(pending), 500):
            for model in (Entry, FileVersion):
                pending.difference_update(model.objects.filter(blob_id__in=batch).values_list("blob_id", flat=True))
    except DatabaseError:
        logger.exception("Could not verify Drive references. Keeping staged files.")
        return
    for blob_id in pending:
        for path in (blob_path(blob_id), recovery.recovery_path(blob_id)):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not remove unreferenced Drive file %s", path)
        logger.info("Retired unreferenced Drive blob %s", blob_id)


def stage_blob(chunks, max_bytes, *, validate=None, checkpoint=None):
    """Write to a private temporary name until the full upload is present."""
    blob_id = uuid.uuid4()
    path = storage_root() / blob_id.hex
    temporary = path.with_suffix(".pending")
    size = 0
    try:
        with temporary.open("xb") as stream:
            for chunk in chunks:
                if checkpoint:
                    checkpoint()
                size += len(chunk)
                if size > max_bytes:
                    raise DriveError("This upload exceeds its size or workspace quota limit.", 413)
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        if validate is not None:
            validate(temporary, size)
        try:
            recovery.protect(blob_id, temporary, size, checkpoint=checkpoint)
        except recovery.InvalidCopy as exc:
            raise DriveError("The file changed during upload. Please retry.", 409) from exc
        try:
            os.replace(temporary, path)
        except Exception:
            recovery.recovery_path(blob_id).unlink(missing_ok=True)
            raise
    finally:
        temporary.unlink(missing_ok=True)
    return blob_id, size


def quota_values(owner_id):
    quota = StorageQuota.objects.filter(owner_id=owner_id).first()
    return {
        "used": quota.used_bytes if quota else 0,
        "limit": quota.limit_bytes if quota else default_quota(),
        "history_used": quota.history_used_bytes if quota else 0,
        "history_limit": history_byte_limit(),
    }


def lock_directory(owner_id):
    """Serialize writes to one owner's tree, including quota-free moves."""
    quota, _ = StorageQuota.objects.get_or_create(owner_id=owner_id)
    if connection.vendor == "sqlite":
        # SELECT FOR UPDATE is a no-op on SQLite. A harmless write acquires
        # the database writer lock before walking parent links.
        StorageQuota.objects.filter(pk=quota.pk).update(used_bytes=F("used_bytes"))
    return StorageQuota.objects.select_for_update().get(pk=quota.pk)


def adjust_usage(quota, delta):
    total = quota.used_bytes + delta
    if delta > 0 and total > quota.limit_bytes:
        raise DriveError("The workspace owner has reached their storage quota.", 413)
    quota.used_bytes = max(0, total)
    if delta:
        quota.save(update_fields=["used_bytes"])


def locked_parent(parent, owner_id, section=None):
    if parent is None:
        return None
    folders = Entry.objects.filter(pk=parent.pk, owner_id=owner_id, kind=Kind.FOLDER)
    current = (folders.filter(section=section) if section else folders).first()
    if current is None:
        raise DriveError("That destination folder no longer exists.", 404)
    return current


def destination_entries(owner_id, parent):
    if parent:
        return Entry.objects.filter(parent=parent)
    return Entry.objects.filter(owner_id=owner_id, parent__isnull=True)


def ensure_available_names(owner_id, parent, names, *, exclude=()):
    keys = list(names)
    if len(set(keys)) != len(keys) or destination_entries(owner_id, parent).exclude(pk__in=exclude).filter(
        name_key__in=keys,
    ).exists():
        raise DriveError("An item with that name already exists in the destination.", 409)


def ancestor_ids(entry):
    ids = []
    seen = set()
    while entry is not None:
        if entry.pk in seen or len(ids) >= MAX_DEPTH:
            raise DriveError("This folder path is too deeply nested.")
        ids.append(entry.pk)
        seen.add(entry.pk)
        entry = entry.parent
    return ids


def walk_subtree(entry):
    """Breadth-first traversal without Python recursion or per-child queries."""
    seen = {entry.pk}
    level = [entry]
    depth = 1
    while level:
        if depth > MAX_DEPTH:
            raise DriveError("This folder path is too deeply nested.")
        for row in level:
            yield row, depth
        parents = [row.pk for row in level if row.kind == Kind.FOLDER]
        next_level = []
        for start in range(0, len(parents), 400):
            for child in Entry.objects.filter(parent_id__in=parents[start:start + 400]).select_related("owner"):
                if child.pk in seen:
                    raise DriveError("This directory has a circular folder reference.")
                seen.add(child.pk)
                next_level.append(child)
        level = next_level
        depth += 1


def validate_transfer_path(path, entry_id, depth, operation):
    if entry_id in path:
        raise DriveError(f"A folder cannot be {operation} into itself or one of its subfolders.")
    if len(path) + depth > MAX_DEPTH:
        raise DriveError("The destination path would be too deeply nested.")


def available_copy_name(entry, used):
    name = entry.name
    if entry.name_key in used:
        extension = PurePath(name).suffix if entry.kind != Kind.FOLDER else ""
        stem = name[:-len(extension)] if extension else name
        number = 1
        while name.casefold() in used:
            suffix = " - copy" if number == 1 else f" - copy ({number})"
            if len(extension) + len(suffix) >= 160:
                stem, extension = entry.name, ""
            name = f"{stem[:160 - len(suffix) - len(extension)]}{suffix}{extension}"
            number += 1
    used.add(name.casefold())
    return name


def copy_blob(entry, *, checkpoint=None):
    def check_size(path, size):
        if size != entry.size:
            raise DriveError("A source file changed while copying. Please retry.", 409)

    with open_blob(entry) as stream:
        return stage_blob(iter(lambda: stream.read(recovery.CHUNK), b""), entry.size,
                          validate=check_size, checkpoint=checkpoint)[0]


def transfer_subtrees(selected_ids, parent, authorize, operation):
    fresh_entries = Entry.objects.select_related("owner").in_bulk(selected_ids)
    if len(fresh_entries) != len(selected_ids):
        raise Entry.DoesNotExist
    selected = [fresh_entries[key] for key in selected_ids]
    roots = [entry for entry in selected if not fresh_entries.keys() & set(ancestor_ids(entry.parent))]
    subtrees = [(root, list(walk_subtree(root))) for root in roots]
    rows = [row for _, subtree in subtrees for row, _ in subtree]
    authorize(rows, parent)
    path = ancestor_ids(parent)
    for root, subtree in subtrees:
        validate_transfer_path(path, root.pk, max(depth for _, depth in subtree), operation)
    return subtrees, rows


def transfer_snapshot(rows):
    return {
        row.pk: (row.parent_id, row.owner_id, row.kind, row.name, row.name_key,
                 row.dialect, row.blob_id, row.size, row.updated_at)
        for row in rows
    }


def save_copies(subtrees, parent, owner_id, blobs):
    section = parent.section if parent else DRIVE_SECTION
    used = set(destination_entries(owner_id, parent).values_list("name_key", flat=True))
    returned = []
    pending_entries = []
    for root, subtree in subtrees:
        copies = {}
        for entry, depth in subtree:
            name = available_copy_name(entry, used) if depth == 1 else entry.name
            parent_id = (parent.pk if parent else None) if depth == 1 else copies[entry.parent_id].pk
            copy = Entry(
                owner_id=owner_id, parent_id=parent_id,
                section=section, kind=entry.kind, name=name, name_key=name.casefold(),
                dialect=entry.dialect, blob_id=blobs.get(entry.pk), size=entry.size,
            )
            pending_entries.append(copy)
            copies[entry.pk] = copy
        returned.append(copies[root.pk])
    Entry.objects.bulk_create(pending_entries)
    initial_versions(pending_entries, None)
    return returned


def transfer_entries(selected, parent, owner_id, *, copying, authorize, receipt=None):
    """Transfer whole subtrees, or leave the directory and its quota unchanged."""
    if any(entry.system_folder in ROOT_FOLDERS or (entry.system_folder and not copying) for entry in selected):
        raise DriveError("Drive's managed folders cannot be moved or copied here.", 403)
    blobs = {}
    selected_ids = [entry.pk for entry in selected]
    owner_ids = {entry.owner_id for entry in selected} | {owner_id}
    operation = "copied" if copying else "moved"
    try:
        if copying:
            if receipt:
                receipt.check()
            parent = locked_parent(parent, owner_id)
            subtrees, rows = transfer_subtrees(selected_ids, parent, authorize, operation)
            original_roots = [root.pk for root, _ in subtrees]
            snapshot = transfer_snapshot(rows)
            size = sum(row.size for row in rows)
            limits = quota_values(owner_id)
            if size and limits["used"] + size > limits["limit"]:
                raise DriveError("The workspace owner has reached their storage quota.", 413)
            checkpoint = receipt.check if receipt else None
            for row in rows:
                if checkpoint:
                    checkpoint()
                if row.blob_id:
                    blobs[row.pk] = copy_blob(row, checkpoint=checkpoint)

        with transaction.atomic():
            if receipt:
                receipt.lock()
            quotas = {key: lock_directory(key) for key in sorted(owner_ids)}
            parent = locked_parent(parent, owner_id)
            subtrees, rows = transfer_subtrees(selected_ids, parent, authorize, operation)
            roots = [root for root, _ in subtrees]

            if copying:
                if [root.pk for root in roots] != original_roots or transfer_snapshot(rows) != snapshot:
                    raise DriveError("The selected items changed while they were being copied. Try again.", 409)
                adjust_usage(quotas[owner_id], size)
                copies = save_copies(subtrees, parent, owner_id, blobs)
                if receipt:
                    receipt.complete(copies, parent)
                return copies

            if parent and any(row.owner_id != owner_id for row in rows):
                raise DriveError("Move items to a folder owned by the same account.")
            changes = [root for root in roots if root.parent_id != (parent.pk if parent else None)]
            for key in {root.owner_id for root in changes}:
                ensure_available_names(key, parent, (root.name_key for root in changes if root.owner_id == key))
            for root in changes:
                root.parent = parent
                root.save(update_fields=("parent", "updated_at"))
            if receipt:
                receipt.complete(roots, parent)
            return roots
    except Exception:
        remove_unreferenced(blobs.values())
        raise


def relative_upload_path(value):
    if not isinstance(value, str) or len(value) > MAX_DEPTH * 161:
        raise DriveError("Choose a valid relative folder upload path.")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise DriveError("Folder upload paths must contain valid text.") from exc
    parts = value.split("/")
    if len(parts) > MAX_DEPTH:
        raise DriveError("This folder path is too deeply nested.")
    return tuple(validate_name(part) for part in parts)


def folder_upload_entries(specs, file_paths, folder_paths):
    """Validate the manifest and prepare folders before their children."""
    if len(specs) != len(file_paths) or (not specs and not folder_paths):
        raise DriveError("Choose a folder and send one relative path per file.")
    if len(folder_paths) > MAX_UPLOAD_FOLDERS:
        raise DriveError(f"Choose at most {MAX_UPLOAD_FOLDERS} folders per upload.", 413)
    folders = {}
    files = {}

    def add_folders(parts):
        key = ()
        for name in parts:
            parent_key, key = key, (*key, name.casefold())
            if key in folders:
                if folders[key]["name"] != name:
                    raise DriveError("This upload contains conflicting folder names.", 409)
                continue
            if len(folders) >= MAX_UPLOAD_FOLDERS:
                raise DriveError(f"Choose at most {MAX_UPLOAD_FOLDERS} folders per upload.", 413)
            folders[key] = {"name": name, "kind": Kind.FOLDER, "relative_parent": parent_key}
        return key

    for path in folder_paths:
        add_folders(relative_upload_path(path))
    for spec, path in zip(specs, file_paths, strict=True):
        parts = relative_upload_path(path)
        if len(parts) < 2 or parts[-1] != validate_name(spec["name"]):
            raise DriveError("Each file path must start with a folder and match the uploaded filename.")
        parent_key = add_folders(parts[:-1])
        key = (*parent_key, parts[-1].casefold())
        if key in files:
            raise DriveError("This upload contains duplicate file names in the same folder.", 409)
        files[key] = {**spec, "relative_parent": parent_key}
    if folders.keys() & files.keys():
        raise DriveError("A file and folder in this upload have the same name.", 409)
    return [*folders.values(), *files.values()]


def initial_versions(entries, actor):
    author = actor.get_username() if actor is not None else ""
    FileVersion.objects.bulk_create([
        FileVersion(
            entry=entry, number=1, author=author, edited_by=actor, created_at=entry.created_at,
            blob_id=entry.blob_id, size=entry.size,
        )
        for entry in entries if is_editable_text(entry)
    ])


def create_entries(owner_id, section, parent, specs, *, authorize=None, actor=None, receipt=None):
    """Stage files, commit the batch with quota, and return entries parent first."""
    staged = []
    try:
        limits = quota_values(owner_id)
        remaining = max(0, limits["limit"] - limits["used"])
        for spec in specs:
            if receipt:
                receipt.check()
            record = dict(spec)
            relative_parent = record.pop("relative_parent", ())
            chunks = record.pop("chunks", None)
            validate = record.pop("validate", None)
            name = validate_name(record.pop("name"))
            if chunks is None:
                blob_id, size = None, 0
            else:
                max_upload = getattr(settings, "DRIVE_MAX_UPLOAD_BYTES", default_quota())
                def check_file(path, size):
                    if receipt:
                        receipt.check()
                    record.update(validate(path, name, size))

                blob_id, size = stage_blob(chunks, min(remaining, max_upload), validate=check_file if validate else None)
                remaining -= size
            staged.append((relative_parent, {
                "name": name, "name_key": name.casefold(), "blob_id": blob_id, "size": size, **record,
            }))

        with transaction.atomic():
            if receipt:
                receipt.lock()
            quota = lock_directory(owner_id)
            parent = locked_parent(parent, owner_id, section)
            if authorize:
                authorize(parent)
            upload_depth = max(len(relative) for relative, _ in staged) + 1
            if len(ancestor_ids(parent)) + upload_depth > MAX_DEPTH:
                raise DriveError("This folder path cannot contain additional subfolders or files.")
            ensure_available_names(owner_id, parent, (record["name_key"] for relative, record in staged if not relative))
            adjust_usage(quota, sum(record["size"] for _, record in staged))
            locations = {(): parent}
            entries = []
            for relative, record in staged:
                entry = Entry(owner_id=owner_id, parent=locations[relative], section=section, **record)
                locations[(*relative, entry.name_key)] = entry
                entries.append(entry)
            Entry.objects.bulk_create(entries)
            initial_versions(entries, actor)
            if receipt:
                receipt.complete(entries, parent)
            return entries
    except Exception:
        remove_unreferenced(record["blob_id"] for _, record in staged)
        raise


def check_entry_version(entry, expected):
    if expected is not None and entry.updated_at.isoformat() != expected:
        raise DriveError("This file changed after you opened it. Reopen it or save a copy.",
                         409, code="version_conflict")


def history_version_limit():
    return max(1, getattr(settings, "DRIVE_HISTORY_MAX_VERSIONS", HISTORY_MAX_VERSIONS))


def history_byte_limit():
    return max(0, getattr(settings, "DRIVE_HISTORY_MAX_BYTES", HISTORY_MAX_BYTES))


def remove_blobs_on_commit(blob_ids):
    transaction.on_commit(lambda: remove_unreferenced(blob_ids))


def prune_versions(versions):
    if not versions:
        return 0
    FileVersion.objects.filter(pk__in=[row.pk for row in versions]).delete()
    remove_blobs_on_commit([row.blob_id for row in versions])
    return sum(row.size for row in versions)


def record_version(quota, current, previous_state, actor):
    previous_blob, previous_size, previous_updated_at = previous_state
    previous = current.versions.filter(archived_at__isnull=True).first()
    if previous is None:
        # Older files do not have reliable editor attribution.
        previous = FileVersion.objects.create(
            entry=current, number=1, created_at=previous_updated_at,
            blob_id=previous_blob, size=previous_size, archived_at=current.updated_at,
        )
    else:
        previous.archived_at = current.updated_at
        previous.save(update_fields=["archived_at"])
    FileVersion.objects.create(
        entry=current, number=previous.number + 1, created_at=current.updated_at,
        author=actor.get_username() if actor is not None else "", edited_by=actor,
        blob_id=current.blob_id, size=current.size,
    )
    archived = FileVersion.objects.filter(entry__owner_id=quota.owner_id, archived_at__isnull=False)
    budget = history_byte_limit()
    # Retire this file's history if its newest archived revision cannot fit.
    # This keeps older revisions of other files from being displaced needlessly.
    retained = history_version_limit() - 1 if previous.size <= budget else 0
    quota.history_used_bytes += previous.size
    quota.history_used_bytes -= prune_versions(list(
        archived.filter(entry=current).order_by("-number")[retained:]
    ))
    while quota.history_used_bytes > budget:
        oldest = list(archived.order_by("archived_at", "entry_id", "number")[:100])
        if not oldest:
            quota.history_used_bytes = 0
            break
        to_remove = []
        remaining = quota.history_used_bytes
        for version in oldest:
            to_remove.append(version)
            remaining -= version.size
            if remaining <= budget:
                break
        quota.history_used_bytes -= prune_versions(to_remove)
    quota.save(update_fields=["history_used_bytes"])


def matches_blob(entry, content):
    if len(content) != entry.size:
        return False
    try:
        with open_blob(entry) as stream:
            return stream.read(entry.size + 1) == content
    except DriveError as exc:
        if exc.code != "blob_missing":
            raise
        return False


def update_entry(entry, *, name=None, parent_change=False, parent=None, content=None, dialect=None, validate=None,
                 expected_updated_at=None, authorize=None, authorize_move=None, actor=None):
    if entry.system_folder:
        raise DriveError("Drive's managed folders cannot be changed.", 403)
    staged_blob = None
    size = 0
    if content is not None and expected_updated_at is None:
        expected_updated_at = entry.updated_at.isoformat()
    check_entry_version(entry, expected_updated_at)
    try:
        if content is not None and not matches_blob(entry, content):
            staged_blob, size = stage_blob((content,), quota_values(entry.owner_id)["limit"], validate=validate)
        with transaction.atomic():
            quota = lock_directory(entry.owner_id)
            current = Entry.objects.get(pk=entry.pk)
            destination = locked_parent(parent, current.owner_id) if parent_change else None
            if authorize:
                authorize(current, destination)
            check_entry_version(current, expected_updated_at)
            original_name = current.name
            original_name_key = current.name_key
            original_parent = current.parent_id
            original_dialect = current.dialect
            if name is not None:
                current.name = validate_name(name)
                current.name_key = current.name.casefold()
            if parent_change:
                subtree = list(walk_subtree(current))
                if authorize_move:
                    authorize_move([row for row, _ in subtree], destination)
                validate_transfer_path(ancestor_ids(destination), current.pk, max(depth for _, depth in subtree), "moved")
                current.parent = destination
            if current.name_key != original_name_key or current.parent_id != original_parent:
                ensure_available_names(current.owner_id, current.parent, [current.name_key], exclude=[current.pk])
            if dialect is not None:
                current.dialect = dialect
            if staged_blob is not None:
                previous_state = (current.blob_id, current.size, current.updated_at)
                adjust_usage(quota, size - current.size)
                current.blob_id, current.size = staged_blob, size
                current.save()
                if is_editable_text(current):
                    record_version(quota, current, previous_state, actor)
                else:
                    remove_blobs_on_commit([previous_state[0]])
            elif (current.name, current.parent_id, current.dialect) != (original_name, original_parent, original_dialect):
                current.save()
            return current
    except Exception:
        remove_blob(staged_blob)
        raise


def delete_entries(selected, *, authorize=None):
    """Delete a selection atomically and release each owner's storage."""
    if any(entry.system_folder for entry in selected):
        raise DriveError("Drive's managed folders cannot be deleted.", 403)
    with transaction.atomic():
        owners = {entry.owner_id for entry in selected}
        quotas = {key: lock_directory(key) for key in sorted(owners)}
        selected_ids = tuple(dict.fromkeys(entry.pk for entry in selected))
        current = Entry.objects.select_related("owner").in_bulk(selected_ids)
        if len(current) != len(selected_ids):
            raise Entry.DoesNotExist
        roots = [
            entry_id for entry_id in selected_ids
            if not current.keys() & set(ancestor_ids(current[entry_id].parent))
        ]
        rows = [row for entry_id in roots for row, _ in walk_subtree(current[entry_id])]
        if authorize:
            authorize(rows)
        usage = dict.fromkeys(owners, 0)
        for row in rows:
            usage[row.owner_id] = usage.get(row.owner_id, 0) + row.size
        released_history = dict.fromkeys(owners, 0)
        blobs_to_remove = {row.blob_id for row in rows if row.blob_id}
        for batch in batched((row.pk for row in rows), 500):
            versions = FileVersion.objects.filter(entry_id__in=batch, archived_at__isnull=False)
            for owner_id, blob_id, size in versions.values_list("entry__owner_id", "blob_id", "size").iterator():
                released_history[owner_id] = released_history.get(owner_id, 0) + size
                blobs_to_remove.add(blob_id)
        for owner_id, size in sorted(usage.items()):
            quota = quotas[owner_id] if owner_id in quotas else lock_directory(owner_id)
            adjust_usage(quota, -size)
            if released := released_history.get(owner_id):
                quota.history_used_bytes -= released
                quota.save(update_fields=["history_used_bytes"])
        Entry.objects.filter(pk__in=roots).delete()
        remove_blobs_on_commit(blobs_to_remove)
        return len(roots)


def delete_entry(entry, *, authorize=None):
    delete_entries([entry], authorize=authorize)
