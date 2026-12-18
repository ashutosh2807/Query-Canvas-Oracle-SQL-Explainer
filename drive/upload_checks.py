"""Validate multipart uploads and prepare inert, bounded file previews."""

import codecs
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import zlib
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from django.conf import settings

from .file_types import SQL_EXTENSIONS, TEXT_EXTENSIONS, extension
from .models import Kind
from .services import DriveError


IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
OFFICE_PARTS = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
ZIP_EXTENSIONS = {".zip", *OFFICE_PARTS}
SQLITE_EXTENSIONS = {".sqlite", ".sqlite3"}
UPLOAD_EXTENSIONS = TEXT_EXTENSIONS | IMAGE_TYPES.keys() | ZIP_EXTENSIONS | SQLITE_EXTENSIONS | {".pdf"}
FILE_ACCEPT = ",".join(sorted(UPLOAD_EXTENSIONS))
INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")
PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"
ZIP_END_RECORD = struct.Struct("<4s4H2IH")
ZIP64_LOCATOR_BYTES = 20
ZIP_UNSUPPORTED_FLAGS = 0x61  # Encryption, compressed patch data, and strong encryption
ZIP_MAX_MEMBERS = 10_000
ZIP_MAX_EXPANDED_BYTES = 300 * 1024 ** 2
ZIP_MAX_PATH = 1024
ZIP_MAX_DEPTH = 32
ZIP_MAX_RATIO = 200
ZIP_RATIO_MIN_BYTES = 1024 ** 2
ZIP_LOCAL_HEADER = struct.Struct("<4s5H3I2H")
ZIP_CHUNK_BYTES = 64 * 1024
NESTED_ARCHIVE_EXTENSIONS = ZIP_EXTENSIONS | {
    ".7z", ".apk", ".bz", ".bz2", ".cab", ".ear", ".gz", ".jar", ".lz", ".lz4", ".odg",
    ".odp", ".ods", ".odt", ".rar", ".tar", ".tbz", ".tgz", ".txz", ".war", ".whl", ".xz", ".zst",
}
NESTED_ARCHIVE_HEADERS = (
    b"PK\x03\x04", b"PK\x05\x06", b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07",
    b"\x1f\x8b", b"BZh", b"MSCF", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd", b"\x04\x22\x4d\x18",
)
PDF_PREVIEW_MAX_BYTES = 32 * 1024 ** 2
FILE_PREVIEW_MAX_BYTES = 20 * 1024 ** 2
TEXT_PREVIEW_BYTES = 64 * 1024


class ArchiveExpansionBudget:
    def __init__(self):
        self.remaining = ZIP_MAX_EXPANDED_BYTES

    def reserve(self, expanded_bytes):
        if expanded_bytes > self.remaining:
            raise DriveError("The combined expanded size of the archives in this upload exceeds the limit.", 413)
        self.remaining -= expanded_bytes


def checked_type(name):
    suffix = extension(name)
    if suffix not in UPLOAD_EXTENSIONS:
        raise DriveError(f"“{name}” has an unsupported file type. Use source code, text, SQLite, PDF, images, ZIP, or Office documents.", 415)
    return suffix


def document_name(name, kind):
    suffix = ".sql" if kind == Kind.SQL else ".json"
    allowed = SQL_EXTENSIONS if kind == Kind.SQL else {suffix}
    current = extension(name)
    if current and current not in allowed:
        label = ", ".join(sorted(allowed))
        raise DriveError(f"Use a supported extension for this document: {label}.", 415)
    return name if current else name + suffix


def renamed_file(name, old_name, kind):
    if kind == Kind.FOLDER or name == old_name:
        return name
    if kind in (Kind.SQL, Kind.DIAGRAM):
        return document_name(name, kind)
    current = extension(old_name)
    if extension(name) != current or current not in UPLOAD_EXTENSIONS:
        raise DriveError("Keep this file's original supported extension when renaming it.", 415)
    return name


def text_file(path, suffix, size, text_limit):
    if suffix in SQL_EXTENSIONS | {".json"} and size > text_limit:
        raise DriveError("This SQL or JSON document exceeds the editor limit.", 413)
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(64 * 1024), b""):
            if INVALID_TEXT.search(decoder.decode(chunk)):
                return False
        decoder.decode(b"", final=True)
    return True


def binary_type_matches(stream, suffix, size):
    head = stream.read(32)
    if suffix in SQLITE_EXTENSIONS:
        if not head.startswith(b"SQLite format 3\x00") or head[21:24] != b"\x40\x20\x20":
            return False
        page_size = int.from_bytes(head[16:18], byteorder="big")
        if page_size == 1:
            page_size = 65536
        return (512 <= page_size <= 65536 and page_size & (page_size - 1) == 0
                and page_size - head[20] >= 480 and size >= page_size and size % page_size == 0)
    stream.seek(max(0, size - 1024))
    tail = stream.read(1024)
    if suffix == ".pdf":
        return bool(re.match(rb"%PDF-[12]\.\d(?:\r|\n)", head)) and b"startxref" in tail and tail.rstrip().endswith(b"%%EOF")
    if suffix == ".png":
        return head.startswith(PNG_HEADER) and tail.endswith(PNG_END)
    if suffix in {".jpg", ".jpeg"}:
        return head.startswith(b"\xff\xd8\xff") and tail.endswith(b"\xff\xd9")
    if suffix == ".gif":
        return len(head) >= 13 and head.startswith((b"GIF87a", b"GIF89a")) and tail.endswith(b";")
    if suffix == ".webp":
        return (len(head) >= 20 and head.startswith(b"RIFF") and head[8:16] in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X")
                and int.from_bytes(head[4:8], byteorder="little") + 8 == size)
    return False


def zip_directory_bounded(stream, size):
    if not stream.read(4).startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return False
    tail_bytes = 65535 + ZIP_END_RECORD.size + ZIP64_LOCATOR_BYTES
    stream.seek(max(0, size - tail_bytes))
    tail = stream.read(tail_bytes)
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < ZIP_END_RECORD.size:
        return False
    # zipfile can override the directory size and count from a ZIP64 locator.
    if offset >= ZIP64_LOCATOR_BYTES and tail.startswith(b"PK\x06\x07", offset - ZIP64_LOCATOR_BYTES):
        return False
    _, disk, central_disk, disk_members, members, central_bytes, reported_start, comment = ZIP_END_RECORD.unpack_from(tail, offset)
    start = stream.tell() - len(tail) + offset - central_bytes
    if not (disk == central_disk == 0 and disk_members == members <= ZIP_MAX_MEMBERS
            and central_bytes <= 16 * 1024 ** 2 and reported_start <= start
            and offset + ZIP_END_RECORD.size + comment == len(tail)):
        return False
    # Check the actual number of records before zipfile allocates ZipInfo objects.
    stream.seek(start)
    directory = stream.read(central_bytes)
    if len(directory) != central_bytes:
        return False
    position = 0
    for _ in range(members):
        if position + 46 > len(directory) or not directory.startswith(b"PK\x01\x02", position):
            return False
        name_bytes, extra_bytes, comment_bytes = struct.unpack_from("<3H", directory, position + 28)
        position += 46 + name_bytes + extra_bytes + comment_bytes
    return position == central_bytes


def check_zip_member(member):
    name = member.orig_filename.replace("\\", "/")
    folder = name.endswith("/")
    parts = tuple(name.removesuffix("/").split("/"))
    if len(name) > ZIP_MAX_PATH or len(parts) > ZIP_MAX_DEPTH:
        raise DriveError("The archive contains a path that exceeds the supported length or folder depth.", 413)
    mode = stat.S_IFMT(member.external_attr >> 16)
    if (member.flag_bits & ZIP_UNSUPPORTED_FLAGS or mode not in {0, stat.S_IFDIR, stat.S_IFREG}
            or any(part in {"", ".", ".."} for part in parts) or ":" in name or INVALID_TEXT.search(name)
            or member.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
            or (folder and member.file_size != 0) or (member.file_size > 0 and member.compress_size <= 0)
            or (member.compress_type == ZIP_STORED and member.compress_size != member.file_size)):
        raise DriveError("The archive contains an encrypted, unsafe, or unsupported item.", 422)
    if member.file_size >= ZIP_RATIO_MIN_BYTES and member.file_size > member.compress_size * ZIP_MAX_RATIO:
        raise DriveError("The archive contains an item with an unusually high compression ratio.", 413)
    return parts, folder


def checked_zip_members(archive):
    members = archive.infolist()
    if len(members) > ZIP_MAX_MEMBERS or sum(member.file_size for member in members) > ZIP_MAX_EXPANDED_BYTES:
        raise DriveError("The archive exceeds the security scan’s expanded size or file count limit.", 413)
    items = []
    paths = {}
    for member in members:
        parts, folder = check_zip_member(member)
        if parts in paths and not (folder and paths[parts]):
            raise DriveError("The archive contains conflicting file or folder paths.", 422)
        paths[parts] = folder
        items.append((member, parts, folder))
    ordered = sorted(paths)
    for parts, next_parts in zip(ordered, ordered[1:]):
        if not paths[parts] and next_parts[:len(parts)] == parts:
            raise DriveError("The archive contains conflicting file or folder paths.", 422)
    return items


def zip_member_chunks(archive, stream, member):
    # zipfile validates the local header and that the compressed ranges do not overlap.
    with archive.open(member):
        pass
    stream.seek(member.header_offset)
    header = stream.read(ZIP_LOCAL_HEADER.size)
    if len(header) != ZIP_LOCAL_HEADER.size:
        raise BadZipFile("Incomplete member header")
    _, _, flags, method, *_, name_bytes, extra_bytes = ZIP_LOCAL_HEADER.unpack(header)
    if flags & ZIP_UNSUPPORTED_FLAGS or method != member.compress_type:
        raise BadZipFile("Inconsistent member compression")
    stream.seek(name_bytes + extra_bytes, os.SEEK_CUR)
    remaining = member.compress_size
    decoder = zlib.decompressobj(-zlib.MAX_WBITS) if method == ZIP_DEFLATED else None
    while remaining:
        block = stream.read(min(remaining, ZIP_CHUNK_BYTES))
        if not block:
            raise BadZipFile("Incomplete member data")
        remaining -= len(block)
        if decoder is None:
            yield block
            continue
        while block:
            decoded = decoder.decompress(block, ZIP_CHUNK_BYTES)
            if decoder.unused_data:
                raise BadZipFile("Unexpected data at the end of a compressed member")
            yield decoded
            block = decoder.unconsumed_tail
    if decoder is not None:
        while not decoder.eof:
            decoded = decoder.decompress(b"", ZIP_CHUNK_BYTES)
            if not decoded and not decoder.eof:
                raise BadZipFile("Incomplete compressed member")
            yield decoded


def verify_zip_contents(archive, stream, items):
    for member, parts, folder in items:
        if not folder and extension(parts[-1]) in NESTED_ARCHIVE_EXTENSIONS:
            raise DriveError("Upload nested archives separately so each archive can be checked.", 422)
        expanded = 0
        checksum = 0
        header = b""
        for chunk in zip_member_chunks(archive, stream, member):
            expanded += len(chunk)
            if expanded > member.file_size:
                raise DriveError("An archive item expands beyond the size declared by its directory.", 413)
            checksum = zlib.crc32(chunk, checksum)
            if len(header) < 512:
                header += chunk[:512 - len(header)]
                if header.startswith(NESTED_ARCHIVE_HEADERS) or header[257:262] == b"ustar":
                    raise DriveError("Upload nested archives separately so each archive can be checked.", 422)
        if expanded != member.file_size or checksum != member.CRC:
            raise BadZipFile("Member data does not match directory")


def zip_type_matches(path, suffix, size, archive_budget=None):
    with path.open("rb") as stream:
        if not zip_directory_bounded(stream, size):
            return False
        with ZipFile(stream) as archive:
            items = checked_zip_members(archive)
            office_part = OFFICE_PARTS.get(suffix)
            if office_part:
                names = set(archive.namelist())
                if any(name.lower().endswith("vbaproject.bin") for name in names):
                    raise DriveError("Macro-enabled documents are unavailable for upload.", 422)
                if not {"[Content_Types].xml", office_part}.issubset(names):
                    return False
            if archive_budget is not None:
                archive_budget.reserve(sum(member.file_size for member, _, _ in items))
            verify_zip_contents(archive, stream, items)
    return True


def defender_executable():
    program_data = Path(os.environ.get("ProgramData", "C:/ProgramData"))
    platform = program_data / "Microsoft" / "Windows Defender" / "Platform"
    current = platform / "CurrentVersion" / "MpCmdRun.exe"
    if current.is_file():
        return str(current)
    versions = []
    for candidate in platform.glob("*/MpCmdRun.exe"):
        version = re.fullmatch(r"\d+(?:[.-]\d+)*", candidate.parent.name)
        if version:
            versions.append((tuple(int(part) for part in re.split(r"[.-]", version[0])), candidate))
    if versions:
        return str(max(versions)[1])
    fallback = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Windows Defender" / "MpCmdRun.exe"
    return str(fallback) if fallback.is_file() else None


def upload_scanner():
    engine = getattr(settings, "DRIVE_AV_ENGINE", "auto").strip().lower()
    configured = getattr(settings, "DRIVE_AV_EXECUTABLE", "").strip()
    if engine == "auto":
        engine = "defender" if os.name == "nt" and defender_executable() else "clamav"
    if engine == "defender":
        executable = shutil.which(configured) if configured else defender_executable()
    elif engine == "clamav":
        executable = shutil.which(configured or "clamscan")
    else:
        executable = None
    if not executable:
        raise DriveError("File checking is temporarily unavailable. A workspace administrator can check the antivirus configuration.", 503)
    return engine, executable


def scan_upload(path, scanner):
    engine, executable = scanner
    if engine == "defender":
        command = [executable, "-Scan", "-ScanType", "3", "-DisableRemediation", "-File", str(path)]
    else:
        command = [executable, "--stdout", "--no-summary", "--alert-exceeds-max=yes", "--alert-encrypted=yes",
                   "--alert-macros=yes", str(path)]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=False,
                                timeout=getattr(settings, "DRIVE_AV_TIMEOUT", 120),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DriveError("File checking did not complete. Try uploading again later.", 503) from exc
    if result.returncode == 0 and (engine == "defender" or any(line.endswith(b": OK") for line in result.stdout.splitlines())):
        return
    if (engine == "defender" and result.returncode == 2) or (engine == "clamav" and result.returncode == 1):
        raise DriveError("The security scanner could not approve this file.", 422)
    raise DriveError("File checking did not complete. Try uploading again later.", 503)


def validate_upload(path, name, size, scanner, text_limit, *, archive_budget=None):
    suffix = checked_type(name)
    if size == 0:
        if suffix in TEXT_EXTENSIONS and suffix != ".json":
            return {}
        raise DriveError(f"“{name}” is empty.")
    diagram = False
    try:
        if suffix in TEXT_EXTENSIONS:
            matches = text_file(path, suffix, size, text_limit)
            if matches and suffix == ".json":
                with path.open(encoding="utf-8-sig") as stream:
                    value = json.load(stream)
                diagram = isinstance(value, dict) and all(isinstance(value.get(key), list) for key in ("nodes", "edges"))
        elif suffix in ZIP_EXTENSIONS:
            matches = zip_type_matches(path, suffix, size, archive_budget)
        else:
            with path.open("rb") as stream:
                matches = binary_type_matches(stream, suffix, size)
    except (BadZipFile, NotImplementedError, ValueError, RecursionError, zlib.error) as exc:
        raise DriveError(f"“{name}” does not contain valid {suffix[1:].upper()} data.", 415) from exc
    if not matches:
        raise DriveError(f"“{name}” does not contain valid {suffix[1:].upper()} data.", 415)
    scan_upload(path, scanner)
    return {"kind": Kind.DIAGRAM} if diagram else {}


