"""Prepare bounded, text-only previews of Office documents and ZIP archives."""

import posixpath
import re
import zlib
from functools import lru_cache
from itertools import chain
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from .services import DriveError
from .upload_checks import OFFICE_PARTS, checked_zip_members, extension, zip_directory_bounded


DOCUMENT_PREVIEW_EXTENSIONS = frozenset({".zip", *OFFICE_PARTS})
MAX_ARCHIVE_BYTES = 100 * 1024 ** 2
MAX_XML_PART_BYTES = 4 * 1024 ** 2
MAX_XML_TOTAL_BYTES = 16 * 1024 ** 2
MAX_PREVIEW_TEXT = 65_536
MAX_ARCHIVE_ROWS = 150
MAX_PARAGRAPHS = 180
MAX_SLIDES = 12
MAX_SHEETS = 6
MAX_SHEET_ROWS = 40
MAX_SHEET_COLUMNS = 20
MAX_CELL_TEXT = 240
CELL_REFERENCE = re.compile(r"([A-Z]{1,3})[1-9][0-9]{0,6}\Z")
XML_DECLARATION = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
RELATIONSHIP_IDS = (
    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id",
    "{http://purl.oclc.org/ooxml/officeDocument/relationships}id",
)
TRUE_FLAGS = {"1", "true"}
FALSE_FLAGS = {"0", "false", "off"}


class PreviewLimit(ValueError):
    """A document part exceeds the preview budget."""


def xml_text(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        source = raw.decode("utf-16")
    elif raw.startswith(b"<\0"):
        source = raw.decode("utf-16-le")
    elif raw.startswith(b"\0<"):
        source = raw.decode("utf-16-be")
    else:
        source = raw.decode("utf-8-sig")
    if XML_DECLARATION.search(source):
        raise ValueError("Unsupported XML declaration")
    return source


class DocumentParts:
    def __init__(self, archive):
        self.archive = archive
        self.xml_budget = MAX_XML_TOTAL_BYTES
        self.text_budget = MAX_PREVIEW_TEXT
        self.truncated = False

    def take(self, entries, size):
        self.truncated |= len(entries) > size
        return entries[:size]

    def text(self, value, cap=MAX_PREVIEW_TEXT):
        kept = value[:min(cap, self.text_budget)]
        self.text_budget -= len(kept)
        self.truncated |= len(value) > len(kept)
        return kept

    def xml(self, name):
        member = self.archive.getinfo(name)
        available = min(MAX_XML_PART_BYTES, self.xml_budget)
        if member.file_size > available:
            raise PreviewLimit
        with self.archive.open(member) as stream:
            raw = stream.read(available + 1)
        if len(raw) > available:
            raise PreviewLimit
        self.xml_budget -= len(raw)
        return ElementTree.fromstring(xml_text(raw))

    def related_xml(self, name):
        if name is None:
            self.truncated = True
            return None
        try:
            return self.xml(name)
        except (PreviewLimit, KeyError):
            self.truncated = True
            return None

    def relationships(self, name):
        directory, filename = posixpath.split(name)
        path = posixpath.join(directory, "_rels", f"{filename}.rels")
        try:
            root = self.xml(path)
        except KeyError:
            return {}
        parts = {}
        for relationship in root.findall("{*}Relationship"):
            if relationship.get("TargetMode", "").lower() == "external":
                continue
            target = urlsplit(unquote(relationship.get("Target", "")))
            if not target.path or target.scheme or target.netloc or "\\" in target.path:
                continue
            path = (target.path.lstrip("/") if target.path.startswith("/")
                    else posixpath.join(directory, target.path))
            path = posixpath.normpath(path)
            if path.startswith(directory + "/") and path.endswith(".xml"):
                key = relationship.get("Id")
                kind = relationship.get("Type", "").rsplit("/", 1)[-1]
                parts[key] = (kind, path)
        return parts


def relation_target(element, relationships, kind):
    key = next((element.get(name) for name in RELATIONSHIP_IDS if name in element.attrib), None)
    target_kind, path = relationships.get(key, (None, None))
    return path if key is not None and kind == target_kind else None


def visible_word_elements(body):
    namespace = body.tag.removesuffix("body")
    stack = [iter(body)]
    while stack:
        element = next(stack[-1], None)
        if element is None:
            stack.pop()
            continue
        if element.tag == f"{namespace}r":
            hidden = element.find(f"{namespace}rPr/{namespace}vanish")
            if hidden is not None and hidden.get(f"{namespace}val", "true") not in FALSE_FLAGS:
                continue
        yield element
        if len(element):
            stack.append(iter(element))


def paragraphs(parts, elements, separator):
    blocks = []
    fragments = []
    paragraph_count = 0
    for element in elements:
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "p":
            if fragments:
                blocks.append("".join(fragments).strip())
                fragments = []
            paragraph_count += 1
            if paragraph_count > MAX_PARAGRAPHS:
                parts.truncated = True
                break
        elif paragraph_count:
            if tag == "t":
                fragments.append(element.text or "")
            elif tag in {"br", "tab"}:
                fragments.append("\n" if tag == "br" else "\t")
    if fragments:
        blocks.append("".join(fragments).strip())
    return parts.text(separator.join(block for block in blocks if block))


def word_preview(parts):
    body = parts.xml(OFFICE_PARTS[".docx"]).find("{*}body")
    text = paragraphs(parts, visible_word_elements(body), "\n\n") if body is not None else ""
    return [{"title": "Document text", "text": text or "No visible text."}]


def presentation_preview(parts):
    name = OFFICE_PARTS[".pptx"]
    slides = parts.xml(name).findall("{*}sldIdLst/{*}sldId")
    relationships = parts.relationships(name)
    sections = []
    for number, slide in enumerate(parts.take(slides, MAX_SLIDES), start=1):
        root = parts.related_xml(relation_target(slide, relationships, "slide"))
        if root is not None and root.get("show") not in FALSE_FLAGS:
            title = f"Slide {number}"
            text = paragraphs(parts, root.iter(), "\n")
            sections.append({"title": title, "text": text or "No visible text."})
    return sections


def rich_text(element):
    if element is None:
        return ""
    fragments = []
    remaining = MAX_CELL_TEXT + 1
    for node in chain(element.iterfind("{*}t"), element.iterfind("{*}r/{*}t")):
        fragment = (node.text or "")[:remaining]
        fragments.append(fragment)
        remaining -= len(fragment)
        if not remaining:
            break
    return "".join(fragments)


def cell_value(cell, shared_strings):
    kind = cell.get("t")
    value = cell.findtext("{*}v", default="")
    if kind == "inlineStr":
        return rich_text(cell.find("{*}is"))
    if kind == "s" and len(value) <= 8 and value.isascii() and value.isdecimal():
        index = int(value)
        return shared_strings(index)
    if kind == "b":
        return {"0": "FALSE", "1": "TRUE"}.get(value, value)
    return value


def cell_column(cell, next_column):
    match = CELL_REFERENCE.fullmatch(cell.get("r", ""))
    if not match:
        return next_column
    column = 0
    for char in match[1]:
        column = column * 26 + ord(char) - ord("A") + 1
    return column - 1


def hidden_worksheet_columns(root):
    hidden = set()
    for column in root.iterfind("{*}cols/{*}col"):
        if column.get("hidden") not in TRUE_FLAGS:
            continue
        try:
            start = max(0, int(column.get("min", "")) - 1)
            stop = min(MAX_SHEET_COLUMNS, int(column.get("max", "")))
        except ValueError:
            continue
        hidden.update(range(start, stop))
    return hidden


def worksheet(parts, root, shared_strings, title):
    width = 0
    rows = []
    hidden_columns = hidden_worksheet_columns(root)
    sheet_rows = [row for row in root.findall("{*}sheetData/{*}row") if row.get("hidden") not in TRUE_FLAGS]
    for number, row in enumerate(parts.take(sheet_rows, MAX_SHEET_ROWS), start=1):
        values = {}
        column = 0
        for cell in row.iterfind("{*}c"):
            column = cell_column(cell, column)
            if column >= MAX_SHEET_COLUMNS:
                parts.truncated = True
            elif column not in values and column not in hidden_columns:
                values[column] = parts.text(cell_value(cell, shared_strings), MAX_CELL_TEXT)
            column += 1
        width = max(width, max(values, default=-1) + 1)
        rows.append((parts.text(row.get("r", str(number)), 12), values))
    if not width:
        return {"title": title, "text": "No visible cells."}
    visible = [i for i in range(width) if i not in hidden_columns]
    return {
        "title": title,
        "columns": ["Row", *(chr(ord("A") + i) for i in visible)],
        "rows": [[number, *(values.get(i, "") for i in visible)] for number, values in rows],
    }


def spreadsheet_preview(parts):
    name = OFFICE_PARTS[".xlsx"]
    sheets = parts.xml(name).findall("{*}sheets/{*}sheet")
    relationships = parts.relationships(name)
    visible = [sheet for sheet in sheets if sheet.get("state", "visible") == "visible"]
    strings_path = next((path for kind, path in relationships.values() if kind == "sharedStrings"), None)
    strings = parts.related_xml(strings_path) if strings_path else None
    string_elements = strings.findall("{*}si") if strings is not None else []

    @lru_cache(maxsize=MAX_SHEETS * MAX_SHEET_ROWS * MAX_SHEET_COLUMNS)
    def shared_strings(index):
        return rich_text(string_elements[index]) if index < len(string_elements) else ""

    sections = []
    for sheet in parts.take(visible, MAX_SHEETS):
        root = parts.related_xml(relation_target(sheet, relationships, "worksheet"))
        if root is not None:
            title = parts.text(sheet.get("name") or "Worksheet", 128)
            sections.append(worksheet(parts, root, shared_strings, title))
    return sections


def zip_preview(parts):
    rows = []
    for member in parts.take(parts.archive.infolist(), MAX_ARCHIVE_ROWS):
        folder = member.is_dir()
        rows.append([parts.text(member.filename, 360), "Folder" if folder else "File",
                     "" if folder else str(member.file_size)])
    return [{"title": "Archive contents", "columns": ["Path", "Type", "Size (bytes)"], "rows": rows}]


PREVIEW_FORMATS = {
    ".docx": word_preview,
    ".xlsx": spreadsheet_preview,
    ".pptx": presentation_preview,
    ".zip": zip_preview,
}


def document_preview(stream, name, size):
    suffix = extension(name)
    make_preview = PREVIEW_FORMATS.get(suffix)
    backup = {"kind": "unsupported", "message": "This document could not be previewed. You can download it to open it."}
    if not make_preview:
        return backup
    if size > MAX_ARCHIVE_BYTES:
        return {"kind": "unsupported", "message": "This document exceeds the preview size limit."}
    try:
        stream.seek(0)
        if not zip_directory_bounded(stream, size):
            return backup
        with ZipFile(stream) as archive:
            members = checked_zip_members(archive)
            if suffix in OFFICE_PARTS and any(
                path[-1].lower() == "vbaproject.bin" for _, path, _ in members
            ):
                return backup
            parts = DocumentParts(archive)
            sections = make_preview(parts)
    except (BadZipFile, DriveError, ElementTree.ParseError, EOFError, KeyError,
            NotImplementedError, OSError, ValueError, zlib.error):
        return backup
    if not sections:
        return backup
    return {"kind": "document", "sections": sections, "truncated": parts.truncated}
