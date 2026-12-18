"""Browse a ZIP directory without opening compressed member data."""

from zipfile import BadZipFile, ZipFile

from .services import DriveError
from .upload_checks import ZIP_MAX_DEPTH, ZIP_MAX_PATH, checked_zip_members, zip_directory_bounded


MAX_ARCHIVE_BYTES = 100 * 1024 ** 2
PAGE_SIZE = 100


def browse_zip(stream, size, *, directory="", page="1", query=""):
    if size > MAX_ARCHIVE_BYTES:
        raise DriveError("This archive is too large to browse.", 413)
    prefix = tuple(directory.split("/")) if directory else ()
    if len(directory) > ZIP_MAX_PATH or len(prefix) > ZIP_MAX_DEPTH or any(part in {"", ".", ".."} for part in prefix):
        raise DriveError("Choose a valid archive folder.", 400)
    try:
        page = int(page)
        if page < 1:
            raise ValueError
    except (TypeError, ValueError):
        raise DriveError("Choose a valid archive page.", 400) from None
    if len(query) > 160:
        raise DriveError("Enter a search of up to 160 characters.", 400)
    query = query.casefold().strip()

    stream.seek(0)
    if not zip_directory_bounded(stream, size):
        raise DriveError("This archive’s directory could not be verified.", 422)
    exists = not prefix
    children = {}
    depth = len(prefix)
    try:
        with ZipFile(stream) as archive:
            for member, parts, folder in checked_zip_members(archive):
                if parts[:depth] != prefix:
                    continue
                exists |= folder or len(parts) > depth
                if len(parts) <= depth:
                    continue
                name = parts[depth]
                if query not in name.casefold() or name in children:
                    continue
                is_folder = folder or len(parts) > depth + 1
                children[name] = {
                    "name": name, "path": "/".join(parts[:depth + 1]),
                    "kind": "folder" if is_folder else "file", "size": None if is_folder else member.file_size,
                }
    except (BadZipFile, UnicodeError, NotImplementedError) as exc:
        raise DriveError("The archive contains an invalid directory.", 422) from exc
    if not exists:
        raise DriveError("This folder was not found in the archive.", 404)

    entries = sorted(children.values(), key=lambda item: (
        item["kind"] != "folder", item["name"].casefold(), item["name"],
    ))
    pages = max(1, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    start = (page - 1) * PAGE_SIZE
    return {
        "kind": "archive", "path": directory,
        "breadcrumbs": [{"label": name, "path": "/".join(prefix[:index + 1])} for index, name in enumerate(prefix)],
        "entries": entries[start:start + PAGE_SIZE], "page": page, "pages": pages, "total": len(entries),
    }
