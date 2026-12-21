"""Plan report files, fetch Oracle rows with binds, and publish a complete batch."""

import base64
import calendar
import csv
import io
import json
import math
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import chain
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, is_zipfile

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from etl.definition import coerce_value

from .report_sql_policy import check_report_source


_SQL_TOKEN = re.compile(
    r"(?P<comment>--[^\r\n]*|/\*.*?\*/)|"
    r"(?P<quoted>(?<![\w$#])n?q'(?:\[.*?\]'|\{.*?\}'|\(.*?\)'|<.*?>'|"
    r"(?P<delimiter>[^\s\[\{\(<]).*?(?P=delimiter)')|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")|"
    r"(?P<bind>:[a-z_][a-z0-9_$#]*|:[0-9]+)|(?P<word>[a-z_][\w$#]*)|(?P<symbol>\S)",
    re.DOTALL | re.IGNORECASE,
)
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_$#]{0,127}", re.I | re.ASCII)
_BIND = re.compile(r"(?:[a-z_][a-z0-9_$#]{0,127}|[0-9]{1,16})", re.I | re.ASCII)
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]", re.I)
_FORMATS = {"csv", "txt", "json", "xlsx"}
_EXCEL_OPTIONS = {"constant_memory": True, "strings_to_formulas": False, "strings_to_urls": False}
_EXCEL_ROWS = 1_048_576
_EXCEL_COLUMNS = 16_384
_MAX_BYTES = 512 * 1024 ** 2
_FETCH_SIZE = 1000
_ORACLE_ARGUMENT_TOKENS = frozenset({"$sql", "$date", "$from_date", "$to_date", "$headers", "$delimiter", "$enclosure", "$quote"})
_PACKAGE_STYLE = re.compile(r"TableStyle(?:Light(?:[1-9]|1[0-9]|2[01])|Medium(?:[1-9]|[12][0-9])|Dark(?:[1-9]|1[01]))")
_PACKAGE_PART = re.compile(
    r"(?:\[Content_Types\]\.xml|_rels/\.rels|docProps/(?:app|core)\.xml|"
    r"xl/(?:workbook|styles|sharedStrings)\.xml|xl/_rels/workbook\.xml\.rels|"
    r"xl/theme/theme\d+\.xml|xl/worksheets/(?:sheet\d+\.xml|_rels/sheet\d+\.xml\.rels)|xl/tables/table\d+\.xml)"
)
_PACKAGE_SHEET = re.compile(r"xl/worksheets/sheet\d+\.xml")
_FILTER_RANGE = re.compile(r"(?:'(?:[^'\[\]]|'')+'|[\w.]+)!\$[A-Z]{1,3}\$\d+(?::\$[A-Z]{1,3}\$\d+)?")


@dataclass(frozen=True)
class _Output:
    query: dict
    path: PurePosixPath
    runs: tuple
    start: date | None
    end: date | None


def _sql_tokens(sql):
    return [match for match in _SQL_TOKEN.finditer(sql) if match.lastgroup != "comment"]


def _without_report_terminators(sql, tokens):
    end = len(tokens)
    last = tokens[-1]
    if last.group() == "/":
        start_of_line = max(sql.rfind("\n", 0, last.start()), sql.rfind("\r", 0, last.start())) + 1
        rest_of_line = sql[last.end():].partition("\n")[0].partition("\r")[0]
        if not sql[start_of_line:last.start()].strip() and not rest_of_line.strip():
            end -= 1
    while end and tokens[end - 1].group() == ";":
        end -= 1
    statement = tokens[:end]
    if any(token.group() == ";" for token in statement):
        raise ValueError("Each report must contain a single SELECT statement.")
    if end == len(tokens):
        return sql, statement

    parts = []
    position = 0
    for token in tokens[end:]:
        parts.extend((sql[position:token.start()], " "))
        position = token.end()
    parts.append(sql[position:])
    return "".join(parts).rstrip(), statement


def _report_sql(sql):
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 512_000:
        raise ValueError("Enter one SELECT query of up to 512,000 characters.")
    sql = sql.removeprefix("\ufeff").strip()
    tokens = _sql_tokens(sql)
    if not tokens or tokens[0].group().upper() not in {"SELECT", "WITH"}:
        raise ValueError("Each report must be a SELECT query.")
    sql, tokens = _without_report_terminators(sql, tokens)
    words = tuple(token.group().upper() if token.lastgroup == "word" else "" for token in tokens)
    if any(left == "FOR" and right == "UPDATE" for left, right in zip(words, words[1:])) or (
        words[0] == "WITH" and words[1:2] in {("FUNCTION",), ("PROCEDURE",)}
    ):
        raise ValueError("Report SQL cannot use FOR UPDATE or declare a PL/SQL routine.")
    # SQLGlot does not support Oracle q quoting. Replace those literals only
    # for structural validation, retaining the user's exact Oracle SQL.
    parse_sql = _SQL_TOKEN.sub(lambda match: "'x'".ljust(len(match.group())) if match.lastgroup == "quoted"
                               and re.match(r"n?q'", match.group(), re.I) else match.group(), sql)
    try:
        statements = parse(parse_sql, read="oracle")
    except (SqlglotError, RecursionError):
        raise ValueError("The report SQL could not be parsed as a single Oracle SELECT.") from None
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        raise ValueError("Each report must be a SELECT query.")
    if next(statements[0].find_all(exp.Into, exp.Lock, exp.DDL, exp.DML, exp.Command), None) is not None:
        raise ValueError("Report queries must be read-only.")
    check_report_source(statements[0], tokens)
    return sql, {token.group()[1:].lower() for token in tokens if token.lastgroup == "bind"}


def report_bind_names(sql):
    """Return the unique binds in a read-only report in a stable order."""
    _, bind_names = _report_sql(sql)
    return sorted(bind_names)


def _component(value, default=None):
    if not isinstance(value, str):
        raise ValueError("Report and folder names must be text.")
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value.strip()).rstrip(". ")
    if not name and not default:
        raise ValueError("Report and folder names cannot be blank.")
    name = (name or default)[:96].rstrip(". ")
    return "_" + name if _DEVICE.fullmatch(name.split(".")[0].rstrip()) else name


def _folder(value):
    if not isinstance(value, str):
        raise ValueError("Choose a relative output folder.")
    value = value.replace("\\", "/").strip()
    parts = [part.strip() for part in value.split("/") if part.strip()]
    if value.startswith("/") or re.match(r"^[a-z]:", value, re.I) or any(part in {".", ".."} for part in parts):
        raise ValueError("Choose a relative output folder without parent-directory segments.")
    if len(parts) > 8:
        raise ValueError("Use at most eight levels of output folders.")
    return tuple(_component(part) for part in parts)


def _parse_day(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError("Enter dates in YYYY-MM-DD format.") from None


def _bind_name(value):
    if not isinstance(value, str) or not _BIND.fullmatch(name := value.strip().removeprefix(":")):
        raise ValueError("Enter a valid Oracle bind name.")
    return name.lower()


def _scalar_values(values):
    for value in values:
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError("Bind values and Oracle arguments must be JSON scalars.")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Bind values and Oracle arguments must be finite.")
        if isinstance(value, str) and len(value) > 65535:
            raise ValueError("Bind values and Oracle arguments must be at most 65,535 characters.")


def _fixed_bind_value(name, value):
    if isinstance(value, dict):
        if (value.keys() != {"type", "value"} or value["type"] not in ("date", "number")
                or not isinstance(value["value"], str)):
            raise ValueError(f"Enter a valid date or number for :{name}.")
        return coerce_value(value["value"], value["type"], f":{name}")
    _scalar_values((value,))
    return value


def _plan_runs(query, bind_names):
    mode = query.get("date_mode", "none")
    if mode not in ("none", "single", "range", "daily"):
        raise ValueError("Choose a supported date mode.")
    extras = query.get("binds", {})
    if not isinstance(extras, dict):
        raise ValueError("Extra binds must be a JSON object.")
    parameters = {}
    for key, value in extras.items():
        name = _bind_name(key)
        if name in parameters:
            raise ValueError("Use each bind name once.")
        parameters[name] = _fixed_bind_value(name, value)
    start = end = None
    date_names = ()
    if mode != "none":
        start = _parse_day(query.get("start"))
        end = start
        if mode != "single":
            month_end = query.get("month_end", False)
            if query.get("end") or not month_end:
                end = _parse_day(query.get("end"))
            if month_end:
                end = end.replace(day=calendar.monthrange(end.year, end.month)[1])
            if end < start:
                raise ValueError("The end date must fall on or after the start date.")
        if mode == "range":
            date_names = (_bind_name(query.get("from_bind", "p_from_date")), _bind_name(query.get("to_bind", "p_to_date")))
            if date_names[0] == date_names[1]:
                raise ValueError("Start and end dates must use different bind names.")
        else:
            date_names = (_bind_name(query.get("date_bind", "p_repdt")),)
    if parameters.keys() & set(date_names):
        raise ValueError("Date bind names cannot also appear in extra binds.")
    expected = parameters.keys() | set(date_names)
    if missing := bind_names - expected:
        raise ValueError("Supply values for " + ", ".join(f":{key}" for key in sorted(missing)) + ".")
    if unused := expected - bind_names:
        raise ValueError("SQL does not use " + ", ".join(f":{key}" for key in sorted(unused)) + ".")
    if mode == "daily":
        duration = (end - start).days + 1
        if duration > 366:
            raise ValueError("Daily mode supports up to 366 dates per report.")
        days = (start + timedelta(days=index) for index in range(duration))
        return tuple((day, parameters | {date_names[0]: day}) for day in days), start, end
    if mode != "none":
        parameters.update(zip(date_names, (start, end)))
    return ((start if mode == "single" else None, parameters),), start, end


def _validate_wrapper_arguments(arguments, *, allow_constants=False):
    if isinstance(arguments, dict) and all(isinstance(key, str) and _IDENTIFIER.fullmatch(key) for key in arguments):
        values = list(arguments.values())
    elif isinstance(arguments, list):
        values = arguments
    else:
        raise ValueError("Oracle arguments must be a JSON array or named argument object.")
    _scalar_values(values)
    if values.count("$sql") != 1 or len(values) > 30:
        raise ValueError("Include the $sql token once and use up to 30 Oracle arguments.")
    if not allow_constants and any(value not in _ORACLE_ARGUMENT_TOKENS for value in values):
        raise ValueError("Use only Oracle export tokens in report arguments. Configure fixed wrapper arguments on the server.")


def _object_identifier(value):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value.strip()):
        raise ValueError("Enter the Oracle owner and object name as separate unquoted identifiers.")
    return value.strip().upper()


def _package_options(query):
    sheet = query.get("sheet_name", "")
    date_format = query.get("excel_date_format", "dd/mm/yyyy")
    auto_filter = query.get("excel_auto_filter", True)
    style = query.get("excel_table_style", "TableStyleLight8")
    if not isinstance(sheet, str):
        raise ValueError("Enter a valid Excel sheet name of up to 31 characters.")
    sheet = sheet.strip()
    if len(sheet) > 31 or sheet.startswith("'") or sheet.endswith("'") or re.search(r"[\x00-\x1f\[\]:*?/\\]", sheet):
        raise ValueError("Enter a valid Excel sheet name of up to 31 characters.")
    if not isinstance(date_format, str) or not re.fullmatch(r"[a-zA-Z0-9 /.,:\-]{1,64}", date_format.strip()):
        raise ValueError("Enter an Excel date format such as dd/mm/yyyy.")
    if type(auto_filter) is not bool:
        raise ValueError("Choose whether to enable the Excel auto filter.")
    if not isinstance(style, str) or not _PACKAGE_STYLE.fullmatch(style):
        raise ValueError("Choose a built-in Excel table style such as TableStyleLight8.")
    options = {"p_date_format": date_format.strip(), "p_auto_filter": "TRUE" if auto_filter else "FALSE",
               "p_table_style": style}
    if sheet:
        options["p_sheet_name"] = sheet
    return options


def _normalize_query(query):
    source_kind = query.get("source_kind", "query")
    if source_kind not in ("query", "object"):
        raise ValueError("Choose SQL query or Oracle object as the report source.")
    if source_kind == "object":
        if query.get("sql") or query.get("binds") or query.get("date_mode", "none") != "none":
            raise ValueError("Oracle object exports use an owner and object name without SQL, binds or dates.")
        query = query | {"object_owner": _object_identifier(query.get("object_owner")),
                         "object_name": _object_identifier(query.get("object_name"))}
        sql, bind_names = "", set()
    else:
        sql, bind_names = _report_sql(query.get("sql"))
    if "include_report_date" in query and (
        query.get("date_mode") not in ("daily", "range") or type(query["include_report_date"]) is not bool
    ):
        raise ValueError("Choose whether to include the report date column for a From / To date export.")
    output_format = query.get("format", "csv")
    if not isinstance(output_format, str) or output_format not in _FORMATS:
        raise ValueError("Choose CSV, TXT, JSON or Excel.")
    extension = query.get("extension", "")
    if not isinstance(extension, str):
        raise ValueError("Enter a file extension as text.")
    extension = extension.strip().lstrip(".").lower()
    if extension and (output_format not in {"csv", "txt"} or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,14}", extension)):
        raise ValueError("Custom text extensions can contain up to 15 letters, digits, underscores or hyphens.")
    layout = query.get("layout", "separate")
    if layout not in ("separate", "combined", "sheets"):
        raise ValueError("Choose one file per date, a combined file or separate Excel sheets.")
    if layout == "sheets" and output_format != "xlsx":
        raise ValueError("Separate sheets require Excel output.")
    delimiter = query.get("delimiter", ",")
    if delimiter == r"\t":
        delimiter = "\t"
    if not isinstance(delimiter, str) or len(delimiter) != 1 or delimiter in '\r\n\x00"':
        raise ValueError("Choose one separator character, such as a comma, pipe or tab.")
    enclosure = query.get("enclosure", "minimal")
    enclosure = ("all" if enclosure else "none") if isinstance(enclosure, bool) else enclosure
    if enclosure not in ("none", "minimal", "all"):
        raise ValueError("Choose a field enclosure option.")
    excel = query.get("excel_method", "auto")
    if excel not in ("auto", "local", "pandas", "oracle", "package"):
        raise ValueError("Choose a supported Excel export method.")
    if (source_kind == "object" or excel == "package") and (excel != "package" or output_format != "xlsx"):
        raise ValueError("Oracle package exports require XLSX output and the PKG_EXCEL method.")
    headers = query.get("headers", True)
    if type(headers) is not bool:
        raise ValueError("Choose whether to include file headings.")
    arguments = query.get("oracle_arguments")
    if excel == "package":
        if arguments is not None:
            raise ValueError("PKG_EXCEL uses its own named arguments.")
        query = query | {"package_options": _package_options(query)}
    elif arguments is not None:
        _validate_wrapper_arguments(arguments)
    return query | {"source_kind": source_kind, "sql": sql, "format": output_format, "extension": extension or output_format,
                    "delimiter": delimiter, "enclosure": enclosure, "excel_method": excel,
                    "headers": headers, "layout": layout}, bind_names


def _build_plan(config):
    queries = config.get("queries") if isinstance(config, dict) else None
    if not isinstance(queries, list) or not 1 <= len(queries) <= 50 or not all(isinstance(query, dict) for query in queries):
        raise ValueError("Add between one and 50 queries to the export.")
    total = 0
    outputs = []
    directories = {}
    for query in queries:
        name = _component(query.get("name", ""), "report")
        try:
            query, bind_names = _normalize_query(query)
            runs, start, end = _plan_runs(query, bind_names)
            total += len(runs)
            if total > 1000:
                raise ValueError("An export batch can run at most 1,000 queries across all dates.")
            folder = PurePosixPath()
            for component in _folder(query.get("folder", "")):
                canonical = folder / component
                folder = directories.setdefault(canonical.as_posix().casefold(), canonical)
            extension = query["extension"]
            if query.get("date_mode") == "daily" and query["layout"] == "separate":
                outputs.extend(_Output(query, folder / f"{name}_{day}.{extension}", ((day, binds),), day, day) for day, binds in runs)
            else:
                stamped = name if start is None else f"{name}_{start}" if start == end else f"{name}_{start}_to_{end}"
                outputs.append(_Output(query, folder / f"{stamped}.{extension}", runs, start, end))
        except ValueError as error:
            raise ValueError(f"{name}: {error}") from error

    used = set(directories)
    archive = PurePosixPath(_component(config.get("name", ""), "reports") + ".zip") if config.get("zip") else None
    if archive and archive.as_posix().casefold() in used:
        raise ValueError("The ZIP name conflicts with an output folder.")
    if archive:
        used.add(archive.as_posix().casefold())
    for index, output in enumerate(outputs):
        path = output.path
        counter = 2
        while path.as_posix().casefold() in used:
            path = output.path.with_stem(f"{output.path.stem}_{counter}")
            counter += 1
        if len(path.as_posix()) > 240:
            raise ValueError("Shorten the output folder or report name to keep its path under 240 characters.")
        used.add(path.as_posix().casefold())
        outputs[index] = replace(output, path=path)
    return outputs, archive, total


def plan_export(config):
    """Return the file tree for a batch without opening Oracle."""
    outputs, archive, _ = _build_plan(config)
    paths = [output.path.as_posix() for output in outputs]
    if archive:
        paths.append(archive.as_posix())
    return paths


def _distinct_headers(names):
    names = list(names)
    reserved = {name.casefold() for name in names}
    seen = set()
    next_suffix = {}
    headers = []
    for name in names:
        folded = name.casefold()
        unique = name
        if folded in seen:
            suffix = next_suffix.get(folded, 1)
            while f"{folded}_{suffix}" in reserved or f"{folded}_{suffix}" in seen:
                suffix += 1
            unique = f"{name}_{suffix}"
            next_suffix[folded] = suffix + 1
        seen.add(unique.casefold())
        headers.append(unique)
    return headers


def _report_columns(output, headers, batches, day):
    """Apply the optional report date projection to a stream of report rows."""
    include = output.query.get("include_report_date")
    if include is None:
        return _distinct_headers(headers) if headers is not None else None, batches

    names = headers or []
    date_columns = [index for index, name in enumerate(names) if name.casefold() == "report_date"]
    if include and (day is not None or not date_columns):
        report_date = day if day is not None else output.start
        dated_batches = (((report_date, *row) for row in batch) for batch in batches)
        return _distinct_headers(["report_date", *names]), dated_batches
    if not date_columns:
        return _distinct_headers(names), batches

    first_date = date_columns[0]
    omitted = {first_date} if include else set(date_columns)
    result = [name for index, name in enumerate(names) if index not in omitted]
    if include:
        result.insert(0, "report_date")
    elif not result:
        raise ValueError("Hiding report_date would leave no columns. Keep report_date or select more columns.")

    def projected_batches():
        for batch in batches:
            projected = []
            for row in batch:
                remaining = tuple(value for index, value in enumerate(row) if index not in omitted)
                if include:
                    report_date = row[first_date] if first_date < len(row) else None
                    remaining = (report_date, *remaining)
                projected.append(remaining)
            yield projected

    return _distinct_headers(result), projected_batches()


def _file_cell(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


@contextmanager
def _select(session, sql, binds):
    with session.operation("report query"), session.connection.cursor() as cursor:
        cursor.arraysize = _FETCH_SIZE
        cursor.execute(sql, binds, fetch_decimals=True, fetch_lobs=True)
        if cursor.description is None:
            raise ValueError("The report must return a result set.")
        headers = [str(column[0]) for column in cursor.description]

        def batches():
            while rows := cursor.fetchmany():
                # Fetch lightweight LOB locators in bulk, but let the writer
                # check size and cancellation between materialized LOB rows.
                start = 0
                for index, row in enumerate(rows):
                    if any(hasattr(value, "read") for value in row):
                        if start < index:
                            yield rows[start:index]
                        yield (tuple(session._result(value) if hasattr(value, "read") else value for value in row),)
                        start = index + 1
                if start < len(rows):
                    yield rows[start:] if start else rows

        yield headers, batches()


def _new_headers(previous, actual):
    if previous is not None and previous != actual:
        raise ValueError("Columns changed between executions of a combined report.")
    return actual


def _write_text(session, output, target, tick):
    query = output.query
    json_output = query["format"] == "json"
    quoting = {"all": csv.QUOTE_ALL, "minimal": csv.QUOTE_MINIMAL, "none": csv.QUOTE_NONE}[query["enclosure"]]
    quote = '"' if quoting != csv.QUOTE_NONE else None
    escape = ("~" if query["delimiter"] == "\\" else "\\") if quoting == csv.QUOTE_NONE else None
    with target.open("w", encoding="utf-8" if json_output else "utf-8-sig", newline="") as stream:
        writer = None if json_output else csv.writer(stream, delimiter=query["delimiter"], quoting=quoting,
                                                     quotechar=quote, escapechar=escape)
        if json_output:
            stream.write("[")
        first = True
        previous = None
        for index, (day, binds) in enumerate(output.runs):
            tick(index, day)
            with _select(session, query["sql"], binds) as (headers, batches):
                headers, batches = _report_columns(output, headers, batches, day)
                if writer and previous is None and query["headers"]:
                    writer.writerow(headers)
                previous = _new_headers(previous, headers)
                for batch in batches:
                    for row in batch:
                        cells = [_file_cell(value) for value in row]
                        if writer:
                            if quoting == csv.QUOTE_NONE and len(cells) == 1 and cells[0] in (None, ""):
                                stream.write("\r\n")
                            else:
                                writer.writerow(cells)
                        else:
                            record = dict(zip(headers, cells)) if query["headers"] else cells
                            stream.write("\n" if first else ",\n")
                            json.dump(record, stream, ensure_ascii=False, default=str, allow_nan=False)
                            first = False
                    if stream.tell() > _MAX_BYTES:
                        raise ValueError("The report exceeded the 512 MiB export limit.")
                    tick(index, day)
            tick(index + 1, day)
        if json_output:
            stream.write("\n]\n")


class _ExcelWriterError(ValueError):
    """Failure that can use the configured Oracle Excel fallback."""


@contextmanager
def _workbook(target):
    try:
        import xlsxwriter
        from xlsxwriter.exceptions import XlsxWriterException
    except ImportError:
        raise _ExcelWriterError("Install XlsxWriter in the export worker to produce Excel workbooks.") from None
    try:
        with xlsxwriter.Workbook(target, _EXCEL_OPTIONS | {"tmpdir": str(target.parent)}) as workbook:
            yield workbook
    except XlsxWriterException:
        raise _ExcelWriterError("The local Excel writer could not produce this workbook.") from None


def _excel_cell(value):
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.isoformat()
    if isinstance(value, (date, datetime, time)):
        return value
    if isinstance(value, int) and not isinstance(value, bool) and len(str(abs(value))) > 15:
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite() or len(value.as_tuple().digits) > 15:
            return str(value)
        number = float(value)
        return number if math.isfinite(number) and (number != 0 or value == 0) else str(value)
    return _file_cell(value)


def _write_workbook(target, output, rowsets):
    query = output.query
    package_options = query["package_options"] if query["excel_method"] == "package" else {}
    date_pattern = package_options.get("p_date_format", "yyyy-mm-dd")
    datetime_pattern = date_pattern if "h" in date_pattern.lower() else date_pattern + " hh:mm:ss"
    auto_filter = package_options.get("p_auto_filter") == "TRUE" and query["headers"]
    previous = None
    row_index = 0
    with _workbook(target) as workbook:
        date_formats = {
            kind: workbook.add_format({"num_format": pattern})
            for kind, pattern in ((date, date_pattern), (datetime, datetime_pattern), (time, "hh:mm:ss"))
        }
        used_titles = set()
        sheet = None
        if not output.runs:
            workbook.add_worksheet("Report")
        for title, headers, batches in rowsets:
            if sheet is None or title:
                if auto_filter and previous and row_index > 1:
                    sheet.autofilter(0, 0, row_index - 1, len(previous) - 1)
                base = re.sub(r"[\[\]:*?/\\\x00-\x1f]", "_", title or "Report").strip("'")[:31] or "Report"
                title = base
                counter = 2
                while title.casefold() in used_titles or title.casefold() == "history":
                    suffix = f"_{counter}"
                    title = base[:31 - len(suffix)] + suffix
                    counter += 1
                used_titles.add(title.casefold())
                sheet = workbook.add_worksheet(title)
                row_index = 0
                previous = None

            def append(values):
                nonlocal row_index
                if row_index >= _EXCEL_ROWS or len(values) > _EXCEL_COLUMNS:
                    raise _ExcelWriterError("The output exceeds Excel's worksheet limits. Split the report or use CSV.")
                for column, value in enumerate(values):
                    normalized = _excel_cell(value)
                    if sheet.write(row_index, column, normalized, date_formats.get(type(normalized))) == -2:
                        raise _ExcelWriterError("A value exceeds Excel's cell length. Export to CSV to keep the complete value.")
                row_index += 1

            if headers is not None:
                if previous is None and query["headers"]:
                    append(headers)
                previous = _new_headers(previous, headers)
            for batch in batches:
                for row in batch:
                    append(row)
        if auto_filter and previous and row_index > 1:
            sheet.autofilter(0, 0, row_index - 1, len(previous) - 1)


def _write_local_excel(session, output, target, tick):
    query = output.query
    separate = query.get("date_mode") == "daily" and query["layout"] == "sheets"

    def rowsets():
        for index, (day, binds) in enumerate(output.runs):
            tick(index, day)
            with _select(session, query["sql"], binds) as (headers, batches):
                headers, batches = _report_columns(output, headers, batches, day)

                def with_progress():
                    for batch in batches:
                        yield batch
                        tick(index, day)

                yield day.isoformat() if separate else None, headers, with_progress()
            tick(index + 1, day)

    _write_workbook(target, output, rowsets())


def _literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, date):
        return f"DATE '{value.isoformat()}'"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    number = str(value)
    return f"({number})" if number.startswith("-") else number


def _inline_binds(sql, values):
    parts = []
    position = 0
    for token in _sql_tokens(sql):
        if token.lastgroup == "bind" and (name := token.group()[1:].lower()) in values:
            parts.extend((sql[position:token.start()], _literal(values[name])))
            position = token.end()
    return "".join(parts) + sql[position:]


def _wrapper_arguments(query, *, range_call):
    setting = "ORACLE_RANGE_EXCEL_ARGUMENTS" if range_call else "ORACLE_EXCEL_ARGUMENTS"
    configured = os.environ.get(setting, "").strip()
    if configured:
        try:
            args = json.loads(configured)
            _validate_wrapper_arguments(args, allow_constants=True)
        except (ValueError, RecursionError) as error:
            raise ValueError(f"Check the configured Oracle wrapper arguments in {setting}.") from error
        return args
    args = query.get("oracle_arguments")
    if args is not None:
        return args
    return ["$sql", "$from_date", "$to_date"] if range_call else ["$sql"]


def _wrapper(session, routine, output, day, binds, args, *, options=None):
    query = output.query
    placeholders = {"$date": day, "$from_date": output.start, "$to_date": output.end, "$headers": query["headers"],
                    "$delimiter": query["delimiter"], "$enclosure": query["enclosure"],
                    "$quote": '"' if query["enclosure"] != "none" else None}

    with session.operation("Excel function"), session.connection.cursor() as cursor:
        clob = session.connection.createlob(session.driver.DB_TYPE_CLOB)
        try:
            clob.write(_inline_binds(query["sql"], binds))
            placeholders["$sql"] = clob

            def resolve(value):
                if isinstance(value, str):
                    return value[1:] if value.startswith("$$") else placeholders.get(value, value)
                return value

            positional = [resolve(value) for value in args] if isinstance(args, list) else []
            named = {key: resolve(value) for key, value in args.items()} if isinstance(args, dict) else {}
            if options:
                named.update(options)
            blob = session._result(cursor.callfunc(routine, session.driver.DB_TYPE_BLOB, positional, named))
        finally:
            # Temporary LOBs are released with the job session; avoid calling
            # close() without an explicit LOB open on thin Oracle connections.
            del clob
    if not isinstance(blob, (bytes, str)) or not blob:
        raise ValueError("The Oracle Excel function did not return a populated workbook or delimited file.")
    return blob.encode("utf-8") if isinstance(blob, str) else blob


@contextmanager
def _oracle_workbook_archive(payload, *, verify=False):
    from drive.services import DriveError
    from drive.upload_checks import checked_zip_members, verify_zip_contents, zip_directory_bounded

    stream = io.BytesIO(payload)
    if not zip_directory_bounded(stream, len(payload)):
        raise ValueError("The Oracle Excel function did not return a valid XLSX workbook.")
    try:
        with ZipFile(stream) as archive:
            items = checked_zip_members(archive)
            if not {"[Content_Types].xml", "xl/workbook.xml"} <= set(archive.namelist()):
                raise ValueError("The Oracle Excel function returned a ZIP without an Excel workbook.")
            if verify:
                verify_zip_contents(archive, stream, items)
            yield archive
    except (BadZipFile, DriveError) as error:
        raise ValueError(f"The Oracle workbook could not be opened. {error}") from None


class _PackageXml:
    """Reject executable or linked content when publishing a workbook unchanged."""

    safe = True
    filter_reference = None
    root_tag = None
    blocked_tags = {
        "f", "formula", "formula1", "formula2", "calculatedColumnFormula", "totalsRowFormula",
        "hyperlink", "externalReference", "oleObject", "control",
    }

    def start(self, tag, attrs):
        local_tag = tag.rsplit("}", 1)[-1]
        if self.root_tag is None:
            self.root_tag = local_tag
        self.safe = self.safe and local_tag not in self.blocked_tags and self.filter_reference is None
        self.safe = self.safe and attrs.get("TargetMode", "").casefold() != "external"
        self.safe = self.safe and not attrs.get("ContentType", "").casefold().endswith(
            ("macroenabled.main+xml", "vbaproject")
        )
        if local_tag == "definedName":
            self.safe = self.safe and attrs.get("name") == "_xlnm._FilterDatabase"
            self.filter_reference = ""

    def end(self, tag):
        if self.filter_reference is not None and tag.rsplit("}", 1)[-1] == "definedName":
            self.safe = self.safe and bool(_FILTER_RANGE.fullmatch(self.filter_reference))
            self.filter_reference = None

    def data(self, value):
        if self.filter_reference is not None and self.safe:
            if len(self.filter_reference) + len(value) > 128:
                self.safe = False
            else:
                self.filter_reference += value

    def close(self):
        return None


def _can_keep_package_workbook(payload):
    from defusedxml.ElementTree import DefusedXMLParser
    from defusedxml.common import DefusedXmlException
    from xml.etree.ElementTree import ParseError

    worksheet_seen = False
    with _oracle_workbook_archive(payload, verify=True) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            if not _PACKAGE_PART.fullmatch(info.filename):
                return False
            inspection = _PackageXml()
            parser = DefusedXMLParser(target=inspection, forbid_dtd=True)
            try:
                with archive.open(info) as part:
                    while inspection.safe and (chunk := part.read(64 * 1024)):
                        parser.feed(chunk)
                    if not inspection.safe:
                        return False
                parser.close()
            except (ParseError, DefusedXmlException):
                return False
            if info.filename == "xl/workbook.xml" and inspection.root_tag != "workbook":
                return False
            if _PACKAGE_SHEET.fullmatch(info.filename) and inspection.root_tag == "worksheet":
                worksheet_seen = True
    return worksheet_seen


@contextmanager
def _oracle_rows(payload, query):
    stream = io.BytesIO(payload)
    if payload.startswith(b"PK"):
        with _oracle_workbook_archive(payload, verify=query["excel_method"] == "package"):
            pass
        from openpyxl import load_workbook

        workbook = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
        try:
            yield ((sheet.title, sheet.values) for sheet in workbook.worksheets)
        finally:
            workbook.close()
    else:
        encoding = "utf-16" if payload.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        try:
            value = payload.decode(encoding)
        except UnicodeDecodeError:
            raise ValueError("The Oracle Excel function returned neither XLSX nor supported delimited text.") from None
        if "\0" in value:
            raise ValueError("The Oracle Excel function returned invalid delimited text.")
        delimiter = query["delimiter"]
        try:
            delimiter = csv.Sniffer().sniff(value[:8192], delimiters=",\t;|" + delimiter).delimiter
        except csv.Error:
            pass
        yield [("Report", csv.reader(io.StringIO(value, newline=""), delimiter=delimiter))]


def _oracle_range_sheets(query):
    return query.get("date_mode") == "daily" and query["layout"] == "sheets" and "include_report_date" not in query


def _wrapper_rows(output, payload, index, day, tick, *, includes_headers, dated_sheets, combined):
    with _oracle_rows(payload, output.query) as sheets:
        for title, rows in sheets:
            first_row = next(rows, None) if includes_headers else None
            headers = [str(value) if value is not None else f"Column_{column}"
                       for column, value in enumerate(first_row, 1)] if first_row is not None else None
            if dated_sheets and day:
                title = day.isoformat()
            elif combined:
                title = None

            def batches():
                for row_number, row in enumerate(rows):
                    if row_number % _FETCH_SIZE == 0:
                        tick(index, day)
                    yield (row,)

            headers, projected = _report_columns(output, headers, batches(), day)
            yield title, headers, projected


def _export_object(session, routine, query):
    owner, name = query["object_owner"], query["object_name"]
    seen = set()
    with session.operation("Oracle object lookup"), session.connection.cursor() as cursor:
        while (owner, name) not in seen and len(seen) < 16:
            seen.add((owner, name))
            binds = {"owner": owner, "object_name": name}
            cursor.execute(
                "SELECT OBJECT_TYPE FROM SYS.ALL_OBJECTS WHERE OWNER = :owner AND OBJECT_NAME = :object_name "
                "AND OBJECT_TYPE IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW')", binds
            )
            if cursor.fetchone():
                break
            cursor.execute(
                "SELECT TABLE_OWNER, TABLE_NAME, DB_LINK FROM SYS.ALL_SYNONYMS "
                "WHERE OWNER = :owner AND SYNONYM_NAME = :object_name", binds
            )
            synonym = cursor.fetchone()
            if not synonym:
                raise ValueError("The Oracle connection cannot see a table, view, materialized view or synonym with that name.")
            owner, name, link = synonym
            if link:
                raise ValueError("Oracle object exports require a local table or view. This synonym uses a database link.")
        else:
            raise ValueError("The Oracle synonym chain contains a cycle or exceeds 16 objects.")
        # Visibility in ALL_OBJECTS alone does not grant SELECT. Check the
        # connection's own read privileges before a definer-rights exporter runs.
        qualified = ".".join('"' + item.replace('"', '""') + '"' for item in (owner, name))
        cursor.execute(f"SELECT 1 FROM {qualified} WHERE 1 = 0")

    with session.operation("Excel function"), session.connection.cursor() as cursor:
        blob = session._result(cursor.callfunc(routine, session.driver.DB_TYPE_BLOB, [], {
            "p_owner": owner, "p_object_name": name, **query["package_options"],
        }))
    if not isinstance(blob, bytes) or not blob:
        raise ValueError("The Oracle Excel function did not return a populated workbook.")
    return blob


def _write_package_excel(session, output, target, tick):
    query = output.query
    prefix = os.environ.get("ORACLE_EXCEL_PACKAGE", "").strip()
    if len(parts := prefix.split(".")) != 2 or not all(_IDENTIFIER.fullmatch(part) for part in parts):
        raise ValueError("Configure ORACLE_EXCEL_PACKAGE with the Oracle owner and package name, such as REPORTS.PKG_EXCEL.")
    object_source = query["source_kind"] == "object"
    range_call = query.get("date_mode") in {"daily", "range"}
    routine_name = "OBJECT_TO_BLOB" if object_source else "QUERY_TO_EXCEL" if range_call else "QUERY_TO_BLOB"
    routine = session._allowed_routine(f"{prefix.upper()}.{routine_name}")
    arguments = {"p_sql": "$sql"}
    if range_call:
        arguments.update({"p_from_date": "$from_date", "p_to_date": "$to_date"})
    dated_sheets = query.get("date_mode") == "daily" and query["layout"] == "sheets"
    combined = len(output.runs) > 1 and not dated_sheets

    def executions():
        for index, (day, binds) in enumerate(output.runs):
            tick(index, day)
            if object_source:
                payload = _export_object(session, routine, query)
            else:
                # The app owns the per-day loop and applies that day's report bind.
                # Give the package the same start/end date for that execution.
                package_output = replace(output, start=day, end=day) if query.get("date_mode") == "daily" else output
                payload = _wrapper(session, routine, package_output, day, binds, arguments,
                                   options=query["package_options"])
            if not payload.startswith(b"PK"):
                raise ValueError("PKG_EXCEL must return an XLSX workbook.")
            yield index, day, payload

    runs = executions()
    first = next(runs)
    if query["headers"] and "include_report_date" not in query and not (dated_sheets or combined):
        if _can_keep_package_workbook(first[2]):
            target.write_bytes(first[2])
            tick(1, first[1])
            return

    def rowsets():
        for index, day, payload in chain((first,), runs):
            yield from _wrapper_rows(output, payload, index, day, tick, includes_headers=True,
                                     dated_sheets=dated_sheets, combined=combined)
            tick(index + 1, day)

    _write_workbook(target, output, rowsets())


def _write_oracle_excel(session, output, target, tick):
    query = output.query
    wrapper_output = replace(output, query=query | {"headers": True}) if "include_report_date" in query else output
    routine = os.environ.get("ORACLE_EXCEL_FUNCTION", "").strip()
    range_routine = os.environ.get("ORACLE_RANGE_EXCEL_FUNCTION", "").strip()
    sheets = query.get("date_mode") == "daily" and query["layout"] == "sheets"
    use_range = _oracle_range_sheets(query) and bool(range_routine)
    function = range_routine if use_range else routine
    if not function:
        raise ValueError("Configure and approve an Oracle Excel function for this connection.")
    # Even administrator-configured names must be approved for this connection.
    function = session._allowed_routine(function)
    arguments = _wrapper_arguments(query, range_call=use_range)
    values = arguments.values() if isinstance(arguments, dict) else arguments
    includes_headers = wrapper_output.query["headers"] if "$headers" in values else True

    def report_rowsets():
        if use_range:
            tick(0, None)
            _, first_binds = output.runs[0]
            binds = dict(first_binds)
            binds.pop(_bind_name(query.get("date_bind", "p_repdt")))
            payload = _wrapper(session, function, wrapper_output, None, binds, arguments)
            if not is_zipfile(io.BytesIO(payload)):
                raise ValueError("The range Excel function must return an XLSX workbook.")
            executions = [(None, payload)]
        else:
            def execute():
                for index, (day, binds) in enumerate(output.runs):
                    tick(index, day)
                    yield day, _wrapper(session, function, wrapper_output, day, binds, arguments)

            executions = execute()
        for index, (day, payload) in enumerate(executions):
            yield from _wrapper_rows(output, payload, index, day, tick, includes_headers=includes_headers,
                                     dated_sheets=sheets, combined=not sheets and len(output.runs) > 1)
            tick(len(output.runs) if use_range else index + 1, day)

    _write_workbook(target, output, report_rowsets())


def _write_output(session, output, target, progress):
    query = output.query
    if query["format"] != "xlsx":
        _write_text(session, output, target, progress)
    elif query["excel_method"] == "package":
        _write_package_excel(session, output, target, progress)
    elif query["excel_method"] == "oracle":
        _write_oracle_excel(session, output, target, progress)
    else:
        try:
            _write_local_excel(session, output, target, progress)
        except _ExcelWriterError as error:
            if query["excel_method"] != "auto":
                raise
            if not os.environ.get("ORACLE_EXCEL_FUNCTION", "").strip() and not (
                _oracle_range_sheets(query)
                and os.environ.get("ORACLE_RANGE_EXCEL_FUNCTION", "").strip()
            ):
                raise _ExcelWriterError(f"{error} No Oracle Excel fallback is configured.") from None
            progress(0, None, "Trying the approved Oracle Excel function")
            _write_oracle_excel(session, output, target, progress)


def run_export(session, config, directory: Path, progress):
    """Write a batch under the worker's per-job directory and return its files."""
    outputs, archive, count = _build_plan(config)
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    completed = reported = total_bytes = 0
    total = count + int(bool(archive))
    published = []
    progress(0, total, "Preparing the export")
    with session.operation("report transaction"), session.connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")

    with tempfile.TemporaryDirectory(prefix=".export-", dir=directory) as scratch:
        work = Path(scratch)
        paths = []
        for output in outputs:
            target = work / output.path
            target.parent.mkdir(parents=True, exist_ok=True)

            def tick(done, day, message=""):
                nonlocal reported
                reported = max(reported, completed + done)
                suffix = f" ({day})" if day else ""
                progress(reported, total, message or f"Exporting {output.path.name}{suffix}")

            _write_output(session, output, target, tick)
            total_bytes += target.stat().st_size
            if total_bytes > _MAX_BYTES:
                raise ValueError("This batch exceeds the 512 MiB export limit.")
            paths.append(output.path)
            completed += len(output.runs)

        if archive:
            progress(completed, total, "Creating the ZIP archive")
            with ZipFile(work / archive, "w", ZIP_DEFLATED, allowZip64=False) as bundle:
                for relative in paths:
                    with (work / relative).open("rb") as source, bundle.open(relative.as_posix(), "w") as destination:
                        while block := source.read(1024 * 1024):
                            destination.write(block)
                            progress(completed, total, "Creating the ZIP archive")
            paths.append(archive)
        progress(total, total, "Publishing export files")
        for relative in paths:
            destination = directory / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(work / relative, destination)
            published.append(destination)
    return published
