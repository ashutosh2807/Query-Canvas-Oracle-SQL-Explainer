"""Validate, preview, and import delimited and Excel files for Data Desk."""

from __future__ import annotations

import codecs
import csv
import math
import pickle
import re
import struct
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import islice
from pathlib import Path
from tempfile import SpooledTemporaryFile
from zipfile import BadZipFile

from etl.oracle import _identifier, _quote_identifier


EXCEL_SUFFIXES = {".xls", ".xlsx", ".xlsm"}
SOURCE_SUFFIXES = EXCEL_SUFFIXES | {".csv", ".txt", ".tsv"}
PREVIEW_ROWS = 20
BATCH_SIZE = 1000
MAX_COLUMNS = 1000
MAX_SOURCE_BYTES = 64 * 1024 ** 2
MAX_STAGED_BYTES = 256 * 1024 ** 2
MAX_EXCEL_ROWS = 1_048_576
SourceRow = tuple[int, tuple[object, ...]]


@dataclass(frozen=True)
class SourceSpec:
    path: Path
    suffix: str
    sheet: str
    header: bool
    delimiter: str
    encoding: str
    enclosure: str | None
    header_row: int | None
    combine_sections: bool


class ExcelCellError(str):
    """A cached spreadsheet error instead of a regular text cell."""


@dataclass(frozen=True)
class OracleColumn:
    name: str
    data_type: str
    precision: int | None = None
    scale: int | None = None
    char_limit: int | None = None
    byte_limit: int | None = None
    encoding: str | None = None
    accepts_null: bool = True
    required: bool = False


@dataclass
class SourceReader:
    rows: Iterator[SourceRow]
    fraction: Callable[[int], float]
    sheets: tuple[str, ...] = ()
    sheet: str = ""
    width: int | None = None
    reopen_rows: Callable[[], Iterator[SourceRow]] | None = None


@dataclass
class TableData:
    columns: tuple[str, ...]
    rows: Iterator[SourceRow]
    header_row: int | None
    total_rows: int | None = None


def _select_sheet(sheets: tuple[str, ...], requested: str) -> str:
    if not sheets:
        raise ValueError("The workbook has no worksheets.")
    if requested and requested not in sheets:
        raise ValueError(f"Worksheet {requested!r} was not found in the workbook.")
    return requested or sheets[0]


def _excel_cell_value(value: object, display_format: str | None) -> object:
    if (type(value) in (int, float) and value % 1 == 0 and display_format
            and re.fullmatch(r"0{2,}", display_format)):
        integer = int(value)
        return ("-" if integer < 0 else "") + str(abs(integer)).zfill(len(display_format))
    return value


def _xls_rows(workbook, sheet) -> Iterator[SourceRow]:
    from xlrd import (
        XL_CELL_BLANK, XL_CELL_BOOLEAN, XL_CELL_DATE, XL_CELL_EMPTY, XL_CELL_ERROR,
        error_text_from_code, xldate_as_datetime,
    )

    for index in range(sheet.nrows):
        values = []
        for column, cell in enumerate(sheet.row(index)):
            value = cell.value
            if cell.ctype == XL_CELL_DATE:
                value = xldate_as_datetime(value, workbook.datemode)
            elif cell.ctype == XL_CELL_BOOLEAN:
                value = bool(value)
            elif cell.ctype in {XL_CELL_EMPTY, XL_CELL_BLANK}:
                value = None
            elif cell.ctype == XL_CELL_ERROR:
                value = ExcelCellError(error_text_from_code.get(value, "#ERROR!"))
            elif type(value) in (int, float):
                xf = workbook.xf_list[sheet.cell_xf_index(index, column)]
                display_format = workbook.format_map.get(xf.format_key)
                value = _excel_cell_value(value, display_format.format_str if display_format else None)
            values.append(value)
        yield index + 1, tuple(values)


def _text_rows(reader) -> Iterator[SourceRow]:
    try:
        for values in reader:
            if len(values) > MAX_COLUMNS:
                raise ValueError(f"Source row {reader.line_num} exceeds the {MAX_COLUMNS:,}-column limit.")
            yield reader.line_num, tuple(values)
    except csv.Error as error:
        raise ValueError(f"Invalid delimited data at line {reader.line_num}. {error}") from error
    except UnicodeError as error:
        raise ValueError(f"The chosen encoding could not read the file near line {reader.line_num + 1}.") from error


def _source_spec(path: Path, filename: str, config: dict) -> SourceSpec:
    suffix = Path(filename).suffix.lower()
    if suffix not in SOURCE_SUFFIXES:
        raise ValueError("Choose an Excel, CSV, TSV, or TXT file.")
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_SOURCE_BYTES:
        raise ValueError(f"Choose a nonempty source file of at most {MAX_SOURCE_BYTES // 1024 ** 2} MiB.")
    sheet = config.get("sheet") or ""
    if not isinstance(sheet, str) or len(sheet) > 31:
        raise ValueError("Choose a valid worksheet name.")
    header = config.get("headers", True)
    combine = config.get("combine_sections", False)
    if type(header) is not bool or type(combine) is not bool:
        raise ValueError("Use true or false for the header and combine options.")
    header_row = config.get("header_row")
    if header_row == "":
        header_row = None
    if header_row is not None and (type(header_row) is not int or not 1 <= header_row <= MAX_EXCEL_ROWS):
        raise ValueError("Choose a valid Excel header row number.")
    delimiter = config.get("delimiter") or ""
    enclosure = config.get("enclosure", True)
    if type(enclosure) is bool:
        enclosure = '"' if enclosure else None
    if (not isinstance(delimiter, str) or len(delimiter) > 1 or any(c in delimiter for c in '\r\n\x00')
            or (enclosure is not None and (
                not isinstance(enclosure, str) or len(enclosure) != 1 or enclosure in '\r\n\x00'
                or enclosure == delimiter))):
        raise ValueError("Choose distinct single-character delimiter and quote options.")
    encoding = config.get("encoding") or "utf-8-sig"
    try:
        encoding = codecs.lookup(encoding).name
    except (TypeError, LookupError) as error:
        raise ValueError("Choose a supported text encoding.") from error
    if encoding not in {"utf-8-sig", "utf-8", "utf-16", "utf-16-le", "utf-16-be", "iso8859-1", "cp1252", "ascii"}:
        raise ValueError("Choose UTF-8, UTF-16, Windows-1252, Latin-1, or ASCII.")
    return SourceSpec(path, suffix, sheet, header, delimiter, encoding, enclosure, header_row, combine)


@contextmanager
def _open_xlsx(path: Path):
    try:
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
    except ImportError as error:
        raise ValueError("Install the Data Desk Excel dependencies to open this workbook.") from error

    from drive.services import DriveError
    from drive.upload_checks import zip_type_matches

    try:
        # The storage blob has no original extension. XLSX and XLSM share this
        # container layout, and macro parts are rejected by the archive checker.
        if not zip_type_matches(path, ".xlsx", path.stat().st_size):
            raise ValueError("The source is not a valid Excel workbook.")
        with path.open("rb") as stream:
            with closing(load_workbook(stream, read_only=True, data_only=True, keep_links=False)) as book:
                yield book
    except DriveError as error:
        raise ValueError(str(error)) from error
    except (BadZipFile, InvalidFileException, KeyError, SyntaxError) as error:
        raise ValueError("The source is not a valid Excel workbook.") from error


@contextmanager
def _open_source(spec: SourceSpec) -> Iterator[SourceReader]:
    path = spec.path
    if spec.suffix == ".xls":
        try:
            from xlrd import XLRDError, open_workbook
        except ImportError as error:
            raise ValueError("Install the Data Desk Excel dependencies to open this workbook.") from error

        try:
            workbook = open_workbook(str(path), on_demand=True, formatting_info=True)
            with closing_workbook(workbook):
                sheets = tuple(workbook.sheet_names())
                name = _select_sheet(sheets, spec.sheet)
                sheet = workbook.sheet_by_name(name)
                if sheet.ncols > MAX_COLUMNS or sheet.nrows > MAX_EXCEL_ROWS:
                    raise ValueError("The selected worksheet exceeds the import size limits.")

                def rows():
                    return _xls_rows(workbook, sheet)

                yield SourceReader(rows(), lambda row: row / max(1, sheet.nrows), sheets, name, sheet.ncols, rows)
        except XLRDError as error:
            raise ValueError("The source is not a valid Excel .xls workbook.") from error
    elif spec.suffix in EXCEL_SUFFIXES:
        with _open_xlsx(path) as workbook:
            sheets = tuple(sheet.title for sheet in workbook.worksheets)
            name = _select_sheet(sheets, spec.sheet)
            sheet = workbook[name]
            max_row = sheet.max_row or MAX_EXCEL_ROWS
            if (sheet.max_column or 0) > MAX_COLUMNS or max_row > MAX_EXCEL_ROWS:
                raise ValueError("The selected worksheet exceeds the import size limits.")
            # Re-read dimensions from actual cells. This handles files whose
            # metadata says A1:A1 despite containing other rows or columns.
            sheet.reset_dimensions()

            def rows():
                for number, cells in enumerate(sheet.iter_rows(), 1):
                    if number > MAX_EXCEL_ROWS or len(cells) > MAX_COLUMNS:
                        raise ValueError("The selected worksheet exceeds the import size limits.")
                    yield number, tuple(
                        ExcelCellError(str(cell.value)) if getattr(cell, "data_type", None) == "e"
                        else _excel_cell_value(cell.value, getattr(cell, "number_format", None))
                        for cell in cells
                    )

            yield SourceReader(rows(), lambda row: min(1, row / max_row), sheets, name, None, rows)
    else:
        size = path.stat().st_size
        with path.open("r", encoding=spec.encoding, newline="") as stream:
            delimiter = spec.delimiter or ("\t" if spec.suffix == ".tsv" else "")
            if not delimiter:
                try:
                    sample = stream.read(16384)
                    stream.seek(0)
                except UnicodeError as error:
                    raise ValueError("The chosen encoding could not read the source file.") from error
                try:
                    delimiters = ",\t|;".replace(spec.enclosure or '"', "")
                    delimiter = csv.Sniffer().sniff(sample, delimiters=delimiters).delimiter
                except csv.Error:
                    delimiter = "," if spec.enclosure != "," else "\t"
            if spec.enclosure:
                reader = csv.reader(stream, delimiter=delimiter, quotechar=spec.enclosure, strict=True)
            else:
                escape = "~" if delimiter == "\\" else "\\"
                reader = csv.reader(stream, delimiter=delimiter, quoting=csv.QUOTE_NONE, escapechar=escape, strict=True)
            yield SourceReader(_text_rows(reader), lambda _: stream.buffer.tell() / size)


@contextmanager
def closing_workbook(workbook):
    try:
        yield
    finally:
        workbook.release_resources()


def _column_labels(values: tuple[object, ...]) -> tuple[str, ...]:
    labels = [_heading(value) for value in values]
    labels = [value or f"Column {index}" for index, value in enumerate(labels, 1)]
    reserved = {label.casefold() for label in labels}
    used = set()
    result = []
    for label in labels:
        candidate = label
        suffix = 1
        while candidate.casefold() in used or (candidate != label and candidate.casefold() in reserved):
            candidate = f"{label}_{suffix}"
            suffix += 1
        used.add(candidate.casefold())
        result.append(candidate)
    return tuple(result)


def _heading(value: object) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _heading_key(label: str) -> str:
    key = label.casefold()
    if re.fullmatch(r"[a-z](?:\.[a-z])+\.?", key):
        return key.replace(".", "")
    return key


def _numbered_row(values: tuple[object, ...]) -> bool:
    if len(values) < 2 or not _heading(values[1]):
        return False
    serial = values[0]
    if isinstance(serial, str):
        serial = serial.strip()
        return serial.isascii() and serial.isdecimal() and bool(serial.lstrip("0"))
    return type(serial) in (int, float) and serial > 0 and serial % 1 == 0


def _numbered_table_data(reopen_rows: Callable[[], Iterator[SourceRow]], first: SourceRow,
                         raw_rows: Iterator[SourceRow]) -> TableData:
    header_row, header_values = first
    anchor = tuple(_heading_key(_heading(value)) for value in header_values[:2])
    if len(anchor) != 2 or not all(anchor):
        raise ValueError("Numbered tables need headings in the first two columns of the selected header row.")

    columns: dict[str, str] = {}
    sections: dict[int, tuple[str | None, ...]] = {}

    def add_section(number: int, values: tuple[object, ...]) -> tuple[str | None, ...]:
        keys = []
        used = set()
        for label in (_heading(value) for value in values):
            if not label:
                keys.append(None)
                continue
            key = _heading_key(label)
            if key in used:
                raise ValueError(f"Worksheet row {number} repeats the heading {label!r}. Use distinct headings when combining tables.")
            used.add(key)
            columns.setdefault(key, label)
            keys.append(key)
        sections[number] = tuple(keys)
        return sections[number]

    keys = add_section(header_row, header_values)
    total_rows = 0
    for number, values in raw_rows:
        if tuple(_heading_key(_heading(value)) for value in values[:2]) == anchor:
            keys = add_section(number, values)
        elif _numbered_row(values):
            for index, value in enumerate(values):
                if value is not None and value != "" and (index >= len(keys) or keys[index] is None):
                    raise ValueError(f"Worksheet row {number}, column {index + 1} has data without a heading in its section.")
            total_rows += 1

    indexes = {key: index for index, key in enumerate(columns)}
    layouts = {number: tuple((source, indexes[key]) for source, key in enumerate(keys) if key is not None)
               for number, keys in sections.items()}

    def data_rows() -> Iterator[SourceRow]:
        layout = layouts[header_row]
        for number, values in reopen_rows():
            if number <= header_row:
                continue
            if number in layouts:
                layout = layouts[number]
            elif _numbered_row(values):
                record = [None] * len(columns)
                for source_index, target_index in layout:
                    if source_index < len(values):
                        record[target_index] = values[source_index]
                yield number, tuple(record)

    return TableData(tuple(columns.values()), data_rows(), header_row, total_rows)


def _table_data(source: SourceReader, spec: SourceSpec) -> TableData:
    excel = bool(source.sheets)
    if spec.combine_sections and (source.reopen_rows is None or not spec.header):
        raise ValueError("Combining numbered tables requires an Excel worksheet with headers.")
    if spec.header_row is not None and (not excel or not spec.header or type(spec.header_row) is not int or spec.header_row < 1):
        raise ValueError("Choose a positive worksheet header row for an Excel file with headers.")

    def populated_rows(rows) -> Iterator[SourceRow]:
        for number, values in rows:
            if values and (not excel or any(value is not None and value != "" for value in values)):
                yield number, values

    raw_rows = populated_rows(source.rows)
    if spec.header_row is None:
        first = next(raw_rows, None)
    else:
        first = next((row for row in raw_rows if row[0] >= spec.header_row), None)
        if first is None or first[0] != spec.header_row:
            raise ValueError(f"Worksheet header row {spec.header_row} is empty or outside the sheet.")
    if first is None:
        raise ValueError("The source contains no rows.")
    if spec.combine_sections:
        return _numbered_table_data(source.reopen_rows, first, raw_rows)
    first_values = first[1]
    total_rows = None
    if excel and source.width is None:
        def used_width(values):
            return next(i for i in range(len(values), 0, -1) if values[i - 1] not in (None, ""))

        width = used_width(first_values)
        if not spec.header:
            # Sparse XLSX rows have no trailing cells. Find the widest populated
            # row without retaining the whole worksheet or trusting its dimension.
            total_rows = 1
            for _, values in raw_rows:
                width = max(width, used_width(values))
                total_rows += 1
            raw_rows = populated_rows(source.reopen_rows())
        else:
            first_values = first_values[:width]
    else:
        width = len(first_values)
    columns = _column_labels(first_values if spec.header else (None,) * width)

    def data_rows() -> Iterator[SourceRow]:
        if not spec.header and total_rows is None:
            yield first[0], first_values
        for number, values in raw_rows:
            if excel:
                if any(value is not None and value != "" for value in values[width:]):
                    raise ValueError(f"Source row {number} has values beyond its {width} declared columns.")
                padding = max(0, width - len(values))
                yield number, values[:width] + (None,) * padding
            else:
                if len(values) != width:
                    raise ValueError(f"Source row {number} has {len(values)} fields. Expected {width}.")
                yield number, values

    return TableData(columns, data_rows(), first[0] if spec.header else None, total_rows)


def preview_source(path: Path, filename: str, config: dict) -> dict:
    spec = _source_spec(path, filename, config)
    with _open_source(spec) as source:
        table = _table_data(source, spec)
        rows = list(islice(table.rows, PREVIEW_ROWS + 1))
        total = table.total_rows if table.total_rows is not None else (len(rows) if len(rows) <= PREVIEW_ROWS else None)
        del rows[PREVIEW_ROWS:]
        return {
            "columns": list(table.columns), "rows": [[_preview_value(value) for value in values] for _, values in rows],
            "sheets": list(source.sheets), "sheet": source.sheet, "total_rows": total, "header_row": table.header_row,
            "row_numbers": [number for number, _ in rows],
        }


def _preview_value(value):
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, (Decimal, timedelta)) or isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


_ORACLE_IDENTIFIER = r'(?:[a-zA-Z][a-zA-Z0-9_$#]{0,127}|"(?:[^"\x00-\x1f]|""){1,128}")'
_ORACLE_TABLE = re.compile(rf"({_ORACLE_IDENTIFIER})(?:\s*\.\s*({_ORACLE_IDENTIFIER}))?")
_ORACLE_ENCODINGS = {"AL32UTF8": "utf-8", "AL16UTF16": "utf-16-be", "US7ASCII": "ascii",
                     "WE8MSWIN1252": "cp1252", "WE8ISO8859P1": "latin-1"}
_CHARACTER_TYPES = {"CHAR", "NCHAR", "VARCHAR", "VARCHAR2", "NVARCHAR", "NVARCHAR2", "CLOB", "NCLOB",
                    "LONG", "ROWID", "UROWID"}
_TARGET_COLUMNS = """
    SELECT c.column_name, c.data_type, c.virtual_column, c.data_precision,
           c.data_scale, c.char_length, c.char_used, c.data_length,
           c.nullable, c.default_length, c.default_on_null,
           (SELECT value FROM SYS.NLS_DATABASE_PARAMETERS WHERE parameter =
            CASE WHEN c.data_type IN ('NCHAR','NVARCHAR2','NCLOB') THEN 'NLS_NCHAR_CHARACTERSET'
                 ELSE 'NLS_CHARACTERSET' END)
      FROM SYS.ALL_TAB_COLS c
     WHERE c.owner = COALESCE(:owner, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'))
       AND c.table_name = :table_name AND c.hidden_column = 'NO'
       AND EXISTS (SELECT 1 FROM SYS.ALL_TABLES t WHERE t.owner = c.owner AND t.table_name = c.table_name)
       AND NOT EXISTS (
           SELECT 1 FROM SYS.ALL_TAB_IDENTITY_COLS i
            WHERE i.owner = c.owner AND i.table_name = c.table_name AND i.column_name = c.column_name
              AND i.generation_type = 'ALWAYS'
       )
     ORDER BY c.column_id
"""


def _target_name(table: str) -> tuple[str | None, str, str]:
    match = _ORACLE_TABLE.fullmatch(table.strip()) if isinstance(table, str) else None
    if match is None:
        raise ValueError('Enter an Oracle table such as SALES.REPORT_DATA or "Sales Data"."July Report".')
    parts = [_identifier(part) for part in match.groups() if part]
    qualified = ".".join(_quote_identifier(part) for part in parts)
    return (parts[0] if len(parts) == 2 else None), parts[-1], qualified


def _oracle_columns(session, owner: str | None, table: str) -> dict[str, OracleColumn]:
    with session.operation("import column lookup"), session.connection.cursor() as cursor:
        cursor.execute(_TARGET_COLUMNS, {"owner": owner, "table_name": table})
        columns = {
            name: OracleColumn(
                name, data_type, precision, scale, char_limit if semantics == "C" else None,
                byte_limit if semantics in {"C", "B"} or data_type == "RAW" else None,
                _ORACLE_ENCODINGS.get(charset), nullable != "N" or default_on_null == "YES",
                nullable == "N" and not default_length,
            )
            for name, data_type, virtual, precision, scale, char_limit, semantics, byte_limit,
                nullable, default_length, default_on_null, charset in cursor.fetchall()
            if virtual != "YES"
        }
    if not columns:
        raise ValueError("The connection cannot see an Oracle table with writable columns under that name.")
    return columns


def inspect_target(session, table: str) -> list[dict]:
    owner, name, _ = _target_name(table)
    return [asdict(column) | {"nullable": column.accepts_null} for column in _oracle_columns(session, owner, name).values()]


def _column_kind(data_type: str) -> str:
    base = re.sub(r"\(\d+\)", "", data_type.upper())
    return {"TIMESTAMP_TZ": "TIMESTAMP WITH TIME ZONE", "TIMESTAMP_LTZ": "TIMESTAMP WITH LOCAL TIME ZONE",
            "INTERVAL_DS": "INTERVAL DAY TO SECOND", "LONG_RAW": "LONG RAW"}.get(base, base)


def _number(value: object, column: OracleColumn, kind: str) -> Decimal | float:
    text = str(value).strip()
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
        raise ValueError("expected a finite number using digits and an optional decimal point")
    try:
        number = Decimal(text)
    except ArithmeticError as error:
        raise ValueError("number is outside the supported range") from error
    if kind in {"BINARY_FLOAT", "BINARY_DOUBLE"}:
        floating = float(number)
        if kind == "BINARY_FLOAT":
            try:
                floating = struct.unpack("f", struct.pack("f", floating))[0]
            except OverflowError as error:
                raise ValueError("number is outside the Oracle BINARY_FLOAT range") from error
        if not math.isfinite(floating) or (number and not floating):
            raise ValueError(f"number is outside the Oracle {kind} range")
        return floating

    if not number:
        return Decimal(0)
    if not -130 <= number.adjusted() <= 125:
        raise ValueError("number is outside the Oracle NUMBER range")
    _, digits, exponent = number.as_tuple()
    significant = len(digits)
    while digits[significant - 1] == 0:
        significant -= 1
        exponent += 1
    scale = column.scale if kind == "NUMBER" else None
    precision = (column.precision if kind == "NUMBER" else None) or 38
    if scale is not None and exponent < -scale:
        raise ValueError(f"value would be rounded at Oracle scale {scale}")
    if significant > precision or (scale is not None and number.adjusted() >= precision - scale):
        raise ValueError(f"value exceeds Oracle precision {precision}")
    return number


def _date_time(value: object, column: OracleColumn, kind: str) -> datetime:
    parsed = None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, datetime.min.time())
    elif isinstance(value, str):
        text = value.strip()
        fraction = re.search(r"[T ]\d\d:\d\d:\d\d[.,]([0-9]+)", text)
        if fraction and fraction[1][6:].strip("0"):
            raise ValueError("fractional seconds exceed the six digits supported by the importer")
        with suppress(ValueError):
            parsed = datetime.fromisoformat(text)
        if parsed is None:
            for pattern in ("%d-%b-%Y", "%d-%b-%Y %H:%M:%S", "%d%b%Y"):
                with suppress(ValueError):
                    parsed = datetime.strptime(text, pattern)
                    break
    if parsed is None:
        raise ValueError("expected an Excel date, ISO date or timestamp, or DD-Mon-YYYY")
    has_timezone = "TIME ZONE" in kind
    offset = parsed.utcoffset()
    if (offset is not None) != has_timezone:
        raise ValueError("expected an explicit time zone offset" if has_timezone else "the Oracle column cannot store a time zone")
    if offset is not None and (offset % timedelta(minutes=1) or not timedelta(hours=-12) <= offset <= timedelta(hours=14)):
        raise ValueError("time zone offset must be in whole minutes between −12:00 and +14:00")
    match = re.match(r"TIMESTAMP\((\d+)\)", column.data_type)
    precision = 0 if kind == "DATE" else int(match[1]) if match else (column.scale if column.scale is not None else 6)
    if precision < 6 and parsed.microsecond % 10 ** (6 - precision):
        raise ValueError(f"the Oracle column supports {precision} decimal digits of fractional seconds")
    return parsed


def validate_import_value(value: object, column: OracleColumn, *, excel_text: bool = False) -> object:
    if isinstance(value, ExcelCellError):
        raise ValueError(f"workbook contains an Excel error ({value})")
    kind = _column_kind(column.data_type)
    if value is None or value == "":
        if not column.accepts_null:
            raise ValueError("the Oracle column requires a value and cannot be blank")
        return None
    if kind in {"NUMBER", "FLOAT", "BINARY_FLOAT", "BINARY_DOUBLE"}:
        if excel_text and isinstance(value, str):
            raise ValueError("Excel text stays text. Map it to an Oracle text column or use numeric cells in the workbook.")
        return _number(value, column, kind)
    if kind == "DATE" or kind.startswith("TIMESTAMP"):
        return _date_time(value, column, kind)
    if kind in {"BLOB", "RAW", "LONG RAW"}:
        if not isinstance(value, (str, bytes)):
            raise ValueError("expected hexadecimal text")
        binary = bytes.fromhex(value) if isinstance(value, str) else value
        if column.byte_limit is not None and len(binary) > column.byte_limit:
            raise ValueError(f"binary value exceeds {column.byte_limit} bytes")
        return binary
    if kind in _CHARACTER_TYPES:
        text = value.isoformat() if isinstance(value, date) else str(value)
        if column.char_limit is not None and len(text) > column.char_limit:
            raise ValueError(f"text exceeds {column.char_limit} characters")
        try:
            size = len(text.encode(column.encoding)) if column.encoding else len(text)
        except UnicodeEncodeError as error:
            raise ValueError("text contains characters unavailable in the Oracle character set") from error
        if column.byte_limit is not None and size > column.byte_limit:
            raise ValueError(f"text exceeds {column.byte_limit} bytes")
        return text
    if kind == "BOOLEAN":
        text = str(value).strip().casefold()
        if text in {"true", "false", "1", "0"}:
            return text in {"true", "1"}
        raise ValueError("expected true, false, 1, or 0")
    if kind == "INTERVAL DAY TO SECOND" and isinstance(value, timedelta):
        return value
    raise ValueError(f"file import cannot convert this value to Oracle {column.data_type}. Leave the target column unmapped or choose a staging table.")


def _bind_types(session, cursor, kinds):
    aliases = {"VARCHAR2": "VARCHAR", "NVARCHAR2": "NVARCHAR", "FLOAT": "NUMBER", "LONG RAW": "LONG_RAW",
               "INTERVAL DAY TO SECOND": "INTERVAL_DS", "ROWID": "VARCHAR", "UROWID": "VARCHAR",
               "TIMESTAMP WITH TIME ZONE": "VARCHAR", "TIMESTAMP WITH LOCAL TIME ZONE": "VARCHAR"}
    sizes = [getattr(session.driver, f"DB_TYPE_{aliases.get(kind, kind)}", None) for kind in kinds]
    if any(size is not None for size in sizes):
        cursor.setinputsizes(*sizes)


def _stage_rows(progress, source, table, mapped, kinds, stage):
    total = 0
    while batch := list(islice(table.rows, BATCH_SIZE)):
        converted = []
        for number, values in batch:
            record = []
            for (index, column), kind in zip(mapped, kinds):
                try:
                    value = validate_import_value(values[index], column, excel_text=bool(source.sheets))
                    # Oracle Python drivers do not preserve the offset in a datetime bind.
                    if value is not None and "TIME ZONE" in kind:
                        value = value.isoformat(timespec="microseconds")
                    record.append(value)
                except (TypeError, ValueError, ArithmeticError) as error:
                    raise ValueError(f'Source row {number}, column "{table.columns[index]}", '
                                     f'target "{column.name}" ({column.data_type}). {error}') from error
            converted.append(tuple(record))
        # This private stream contains only records serialized by this import.
        pickle.dump((tuple(number for number, _ in batch), converted), stage, protocol=pickle.HIGHEST_PROTOCOL)
        if stage.tell() > MAX_STAGED_BYTES:
            raise ValueError("The validated source exceeds the supported import size.")
        total += len(converted)
        progress(min(49, 7 + int(42 * source.fraction(batch[-1][0]))), 100, f"Validated {total:,} rows")
    if not total:
        raise ValueError("The source contains no data rows to import.")
    stage.seek(0)
    return total


def validate_import_mapping(mapping: object) -> None:
    if (not isinstance(mapping, dict) or not 1 <= len(mapping) <= MAX_COLUMNS
            or any(not isinstance(key, str) or not key.strip() or not isinstance(value, str) or not value.strip()
                   for key, value in mapping.items())
            or len(set(mapping.values())) != len(mapping)):
        raise ValueError("Map at least one source column and use each source and target column only once.")


def run_import(session, path: Path, filename: str, config: dict, progress) -> int:
    """Validate the complete source and insert it in a single transaction."""
    owner, name, qualified = _target_name(config.get("table"))
    mapping = config.get("mapping")
    validate_import_mapping(mapping)
    spec = _source_spec(path, filename, config)
    progress(1, 100, "Opening source file")
    try:
        with _open_source(spec) as source:
            table = _table_data(source, spec)
            if "source_columns" in config and list(table.columns) != config["source_columns"]:
                raise ValueError("The source headings changed. Preview the file again and check the mappings.")
            indexes = {label: index for index, label in enumerate(table.columns)}
            if missing := sorted(set(mapping.values()) - indexes.keys()):
                raise ValueError(f"The source has no headings named {', '.join(missing)}.")
            progress(5, 100, "Checking Oracle target columns")
            columns = _oracle_columns(session, owner, name)
            if missing := sorted(mapping.keys() - columns.keys()):
                raise ValueError(f"These Oracle columns are unavailable for import. {', '.join(missing)}")
            mapped = [(indexes[label], columns[column]) for column, label in mapping.items()]
            kinds = [_column_kind(column.data_type) for _, column in mapped]
            columns_sql = ", ".join(_quote_identifier(column.name) for _, column in mapped)
            binds_sql = ", ".join(
                f'''TO_TIMESTAMP_TZ(:{index}, 'YYYY-MM-DD"T"HH24:MI:SS.FF6TZH:TZM')'''
                if "TIME ZONE" in kind else f":{index}"
                for index, kind in enumerate(kinds, 1)
            )
            statement = f"INSERT INTO {qualified} ({columns_sql}) VALUES ({binds_sql})"
            with SpooledTemporaryFile(max_size=8 * 1024 ** 2) as stage:
                total = _stage_rows(progress, source, table, mapped, kinds, stage)
                progress(50, 100, f"Inserting {total:,} validated rows")
                with session.operation("import insert"), session.connection.cursor() as cursor:
                    _bind_types(session, cursor, kinds)
                    for offset in range(0, total, BATCH_SIZE):
                        row_numbers, converted = pickle.load(stage)
                        cursor.executemany(statement, converted, batcherrors=True)
                        if errors := cursor.getbatcherrors():
                            error = errors[0]
                            code = getattr(error, "full_code", "") or ""
                            suffix = f" ({code})" if re.fullmatch(r"(?:ORA|DPI|DPY)-[0-9]+", code) else ""
                            raise ValueError(f"Oracle rejected source row {row_numbers[error.offset]}{suffix}.")
                        if cursor.rowcount != len(converted):
                            raise ValueError(f"Oracle reported {cursor.rowcount} of {len(converted)} inserted rows "
                                             f"for the batch starting at source row {row_numbers[0]}.")
                        inserted = offset + len(converted)
                        progress(50 + int(46 * inserted / total), 100, f"Inserted {inserted:,} rows")
        progress(99, 100, f"Committing {total:,} rows")
        session.commit()
    except BaseException:
        with suppress(Exception):
            session.rollback()
        raise
    return total
