"""Bounded workbook data, report history, and projections for dashboard-only readers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from copy import deepcopy
import json
import logging
from pathlib import Path
import subprocess
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.utils.crypto import salted_hmac
from django.utils.dateparse import parse_datetime

from . import node_runtime, workbook
from .models import ReportVersion


class SnapshotChanged(Exception):
    pass


def validated_book(book, base):
    if not book:
        return {}
    workbook.check_size(book, 4 * 1024**2)
    if (not isinstance(book, dict) or not isinstance(book.get("sheets"), list)
            or not 1 <= len(book["sheets"]) <= 12):
        raise ValidationError("Use between 1 and 12 worksheets.")
    from .bindings import identifier, independent
    result, seen, count, ids = [], set(), 0, {"primary"}
    named = 0
    for index, sheet in enumerate(book["sheets"]):
        if not isinstance(sheet, dict):
            raise ValidationError("Invalid worksheet.")
        name = workbook.sheet_name(sheet.get("name"), seen)
        blocks = sheet.get("blocks", [])
        if not isinstance(blocks, list) or count + len(blocks) > 12:
            raise ValidationError("Use up to 12 data blocks in a workbook.")
        count += len(blocks)
        tab = {"name": name, "blocks": []}
        if "bindings" in sheet:
            tab["bindings"] = independent(sheet["bindings"], ids)
            named += len(tab["bindings"])
            if named > 100:
                raise ValidationError("Use up to 100 named workbook items.")
        if index:
            workbook.validate_sheet(sheet.get("sheet", {}), [[""]])
            tab["sheet"] = sheet.get("sheet", {})
        for block in blocks:
            if not isinstance(block, dict):
                raise ValidationError("Invalid data block.")
            spec = {k: block[k] for k in (
                "id", "anchor", "title", "limit", "offset", "filters", "group", "columns",
                "aggregation", "value", "pivot", "distinct", "paged",
            ) if k in block}
            if type(spec.get("paged", False)) is not bool:
                raise ValidationError("Choose whether readers may browse later batches.")
            if not isinstance(spec.get("title"), str) or not 1 <= len(spec["title"]) <= 120:
                raise ValidationError("Enter a data block title.")
            spec["id"] = str(UUID(str(spec.get("id"))))
            spec["bindingId"] = identifier(block.get("bindingId", f"linked-{count-len(blocks)+len(tab['blocks'])}"), ids)
            row, col = workbook.cell_position(str(spec.get("anchor")))
            workbook.check_shape(row, col)
            tab["blocks"].append(spec)
        result.append(tab)
    if not count and not named and base == [[""]]:
        raise ValidationError("Insert a reusable dataset in the workbook before saving.")
    page_index = book.get("dashboardSheet", 0)
    if type(page_index) is not int or not 0 <= page_index < len(result):
        raise ValidationError("Select a worksheet for the dashboard.")
    return {"sheets": result, "dashboardSheet": page_index}


def blocks(book):
    for sheet in book.get("sheets", []):
        yield from sheet["blocks"]


def check_placement(item, book, saving, first_sheet=None):
    """Check combined sheet extents, including growing blocks, before rendering."""
    for i, tab in enumerate(book.get("sheets", [])):
        base = [[""]] if i else item.data
        edits = tab.get("sheet", {}) if i else (first_sheet if first_sheet is not None else item.sheet)
        height, width = len(base), len(base[0])
        areas = [] if base == [[""]] else [(1, 1, height, width)]
        from .bindings import rect
        for entry in tab.get("bindings", []):
            t, l, b, r = rect(entry)
            areas.append((t+1, l+1, b, r))
        for key in edits.get("cells", {}).keys() | edits.get("styles", {}).keys():
            r, c = workbook.cell_position(key)
            height, width = max(height, r), max(width, c)
        for block in tab["blocks"]:
            if "error" in block:
                continue
            top, left = workbook.cell_position(block["anchor"])
            bottom, right = top + len(block["data"]), left + len(block["data"][0]) - 1
            try:
                if any(top <= b and bottom >= t and left <= r and right >= l for t, l, b, r in areas):
                    raise ValidationError("Dataset tables overlap. Move one table or reduce its row limit.")
                workbook.check_shape(max(height, bottom), max(width, right))
            except ValidationError as exc:
                if saving:
                    raise
                block["error"] = exc.messages[0]
                block.pop("data")
            else:
                height, width = max(height, bottom), max(width, right)
                areas.append((top, left, bottom, right))


def resolve_book(item, book, viewer, scope=None, *, saving=False, personal=False, windows=None, first_sheet=None,
                 parameter_values=None, hidden=()):
    """Resolve only published blocks using the report owner's permissions.

    A private edit may ask for a new aggregation, filter, or data source. In that
    case the reader must have an independent reuse grant for the requested data.
    """
    from . import parameters
    specs = item.source.get("parameters", [])
    if specs and parameter_values is None:
        parameter_values = parameters.resolve(specs)
    result = deepcopy(book)
    if windows is None:
        windows = {}
    if not isinstance(windows, dict) or not windows.keys() <= {str(i) for i, _ in enumerate(blocks(result))}:
        raise ValidationError("Choose a saved data table.")
    size = 0
    versions = {}
    for index, block in enumerate(blocks(result)):
        from .datasets import read_dataset

        stored = not personal or block in blocks(item.book)
        if block.get("bindingId", f"linked-{index}") in hidden:
            if str(index) in windows:
                raise PermissionDenied
            block["error"] = "Hidden"
            block["_hidden"] = True
            continue
        principal = item.owner if stored else viewer
        query = {k: v for k, v in block.items() if k not in ("anchor", "title", "paged", "bindingId")}
        if specs:
            query = parameters.bind_block(query, index, specs, parameter_values)
        # Always derive the source, projection, filters, limit and base offset
        # from the authorized report. Navigation never changes the saved book.
        batch = 1
        target = windows.get(str(index))
        if str(index) in windows:
            if viewer.pk != item.owner_id and not block.get("paged"):
                raise PermissionDenied
            if (not isinstance(target, dict) or set(target) != {"batch", "version"}
                    or any(type(n) is not int or not 1 <= n <= 2**53-1 for n in target.values())):
                raise ValidationError("Enter a valid data batch.")
            batch = target["batch"]
        try:
            page = read_dataset(principal, query, reuse=True, viewer=viewer, scope=scope or None,
                                window=(block["anchor"], batch))
            if target and page["version"] != target["version"]:
                raise SnapshotChanged
            # A refresh can finish between requests for two tables bound to
            # the same dataset. Never publish a mixture of their snapshots.
            if not query.get("version") and versions.setdefault(query["id"], page["version"]) != page["version"]:
                raise SnapshotChanged
            if batch > 1 and page["offset"] >= page["total"]:
                raise ValidationError("This batch is outside the available data.")
            matrix = page["data"]
            start, left = workbook.cell_position(block["anchor"])
            workbook.check_shape(start + len(matrix), left + len(matrix[0]) - 1)
            size += len(json.dumps(matrix, ensure_ascii=False).encode())
            if size > 8 * 1024**2:
                raise ValidationError("Reduce the number of rows in the workbook blocks.")
            block.update(data=matrix, total=page["total"], version=page["version"])
            if "limit" in page and page["limit"] != block.get("limit", 100):
                block["limit"] = page["limit"]
            if viewer.pk == item.owner_id and "datasetName" in page:
                block["datasetName"] = page["datasetName"]
            if batch > 1:
                block["batch"] = batch
            if page.get("restricted"):
                block["restricted"] = True
        except (PermissionDenied, ValidationError, ValueError, ObjectDoesNotExist):
            if saving:
                raise ValidationError("A data block is unavailable. Check access, column names and filters.")
            if target:
                raise ValidationError("This batch is unavailable. Reopen the report to check the current data.")
            block["error"] = "Dataset unavailable. Check the version, columns and permissions."
    check_placement(item, result, saving, first_sheet)
    return result


def snapshot_tag(item, book, scope):
    """Compare every linked table, including summaries without a batch selector.

    Preview-only readers must not learn identifiers or versions for hidden tables.
    This tag never selects a version. Only compare it after resolving permissions,
    including the server-side pins for historical publications.
    """
    versions = [(block["id"], None if "error" in block else block["version"]) for block in blocks(book)]
    payload = json.dumps([str(item.pk), scope, versions], sort_keys=True)
    return salted_hmac("bi.report.snapshot", payload, algorithm="sha256").hexdigest()


def batch_info(result, owner, preview_only):
    """Describe navigable windows without giving preview-only readers worksheet data."""
    pages = []
    index = 0
    for sheet, tab in enumerate(result["book"].get("sheets", [])):
        for block in tab["blocks"]:
            key = str(index)
            index += 1
            if "error" in block or not (owner or block.get("paged")):
                continue
            size, start = block.get("limit", 100), block.get("offset", 0)
            total, batch = block["total"], block.get("batch", 1)
            if total <= start + size:
                continue
            entry = dict(key=key, title=block["title"], total=total, start=start, limit=size,
                         batch=batch, version=block["version"])
            if not preview_only:
                entry["sheet"] = sheet
            pages.append(entry)
            # Keep formulas and the heading, but don't apply first-batch edits
            # (e.g. a corrected name) to a different record at that position.
            if batch > 1:
                top, left = workbook.cell_position(block["anchor"])
                state = tab.get("sheet", {}) if sheet else result["sheet"]
                cells = state.get("cells", {})
                for addr, value in list(cells.items()):
                    r, c = workbook.cell_position(addr)
                    if (top+2 <= r < top+2+size and left <= c < left+len(block["data"][0])
                            and not (isinstance(value, str) and value.startswith("="))):
                        del cells[addr]
    return pages


def record_version(item, resolved):
    book = deepcopy(item.book)
    for config, block in zip(blocks(book), blocks(resolved)):
        config["version"] = block["version"]
    snapshot = {field: getattr(item, field) for field in ("data", "sheet", "page", "rules", "source")}
    snapshot.update(book=book, refreshed=item.refreshed_at.isoformat())
    ReportVersion.objects.create(report=item, revision=item.revision, name=item.name, snapshot=snapshot)


def load_version(item, revision, grant):
    if grant and not grant.history:
        raise PermissionDenied
    version = item.history.get(revision=revision)
    for field in ("data", "sheet", "book", "page", "rules", "source"):
        setattr(item, field, version.snapshot[field])
    item.name = version.name
    item.refreshed_at = parse_datetime(version.snapshot["refreshed"])


def restrict_rows(item, scope):
    if not scope or item.source.get("kind") == "dataset":
        return
    try:
        column = item.data[0].index(scope["column"])
    except ValueError:
        raise PermissionDenied
    rows = [item.data[0]]
    for row in item.data[1:]:
        if row[column] is not None and str(row[column]) == scope["value"]:
            rows.append(row)
    item.data = rows


def restrict_edits(result):
    # Filtered records move. A literal edit attached to yesterday's row number
    # could expose a different record, including on a linked worksheet.
    for sheet in [result["sheet"], *(tab.get("sheet", {}) for tab in result["book"].get("sheets", [])[1:])]:
        sheet["cells"] = {
            key: value for key, value in sheet.get("cells", {}).items()
            if workbook.cell_position(key)[0] == 1 or isinstance(value, str) and value.startswith("=")
        }


def _linked_values(data, blocks, cells=None):
    """Lay out literal tables exactly as on the sheet without starting a formula engine."""
    if not blocks and not cells:
        return data
    grid = [list(row) for row in data]
    for block in blocks:
        row, col = workbook.cell_position(block["anchor"])
        matrix = block["data"]
        end = col - 1 + len(matrix[0])
        while len(grid) < row + len(matrix):
            grid.append([])
        for i, values in enumerate(([block["title"]], *matrix)):
            line = grid[row - 1 + i]
            if len(line) < end:
                line.extend([None] * (end - len(line)))
            line[col - 1:col - 1 + len(values)] = values
    for address, value in (cells or {}).items():
        row, col = workbook.cell_position(address)
        while len(grid) < row:
            grid.append([])
        line = grid[row-1]
        if len(line) < col:
            line.extend([None] * (col - len(line)))
        line[col-1] = value
    return grid


def _plain_value(value):
    # Leave dates, numbers typed as text, quoted strings, booleans typed as
    # text, parameter substitutions and formulas to the spreadsheet parser.
    if not isinstance(value, str):
        return value is not None
    return (bool(value) and value[0].isalpha() and value.casefold().strip() not in ("true", "false")
            and all(ch.isalpha() or ch in " _" for ch in value))


logger = logging.getLogger(__name__)
_NODE = [node_runtime.executable(), "--max-old-space-size=256", str(Path(__file__).with_name("present.cjs"))]
_RENDER_TIMEOUT = 30
_RENDER_ERRORS = {
    "assets": "The server could not load the BI formula engine. Run manage.py check_bi_runtime.",
    "range": "A formula expands beyond the worksheet limit. Reduce the result to 100,000 data cells per sheet.",
    "parameters": "Report parameters expand to too much text. Shorten the values or use fewer parameter cells.",
    "workbook": "The spreadsheet engine could not calculate this workbook. Check sheet names and formula ranges.",
    "output": "The calculated workbook is too large. Choose a smaller batch or fewer columns.",
}


@contextmanager
def period_renderer():
    """One lazy, bounded Node process per run. Never share a workbook between days."""
    child = None

    def exchange(data):
        child.stdin.write(data + b"\n")
        child.stdin.flush()
        line = child.stdout.readline(64 * 1024**2)
        if not line.endswith(b"\n"):
            raise ValueError("Invalid or oversized workbook response.")
        return line

    # A stalled formula or an oversized reply must not block the worker.
    # The timeout covers both pipe writes and reads, including on Windows.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="bi-formula") as io:
        def render(data):
            nonlocal child
            if child is None:
                child = subprocess.Popen([*_NODE, "--stream"], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return io.submit(exchange, data).result(timeout=_RENDER_TIMEOUT)

        try:
            yield render
        finally:
            if child is not None:
                # Killing the process unblocks any pending reads before closing its pipes.
                child.kill()
                child.wait()
                with suppress(BrokenPipeError):
                    child.stdin.close()
                child.stdout.close()


def matrices(result, *, renderer=None):
    """Only render on the server for saved reports and restricted viewers."""
    inputs = {key: result[key] for key in ("data", "sheet", "book")}
    inputs["parameterLabels"] = result.get("parameterLabels", {})
    if not inputs["book"] and not inputs["sheet"].get("cells"):
        return [inputs["data"]]
    if any("error" in block for block in blocks(inputs["book"])):
        raise ValidationError("A data block is unavailable. Ask the report owner to check its access.")
    tabs = inputs["book"].get("sheets") or [{"blocks": []}]
    edits = [(tab.get("sheet", {}) if i else inputs["sheet"]).get("cells", {})
             for i, tab in enumerate(tabs)]
    if all(_plain_value(v) for cells in edits for v in cells.values()):
        # Even modest result windows can contain 100,000 cells per sheet.
        # Literal values need neither JSON copies nor a formula graph.
        return [_linked_values(inputs["data"] if not i else [], tab["blocks"], edits[i]) for i, tab in enumerate(tabs)]
    try:
        node_runtime.verify_selected(_NODE[0])
    except ValueError as error:
        raise ValidationError(str(error)) from None
    try:
        payload = json.dumps(inputs, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if renderer:
            response = renderer(payload)
        else:
            response = subprocess.run(_NODE, input=payload, capture_output=True,
                                      check=True, timeout=_RENDER_TIMEOUT).stdout
        output = json.loads(response)
        if isinstance(output, dict) and output.get("error") in _RENDER_ERRORS:
            raise ValidationError(_RENDER_ERRORS[output["error"]])
        if not isinstance(output, list) or len(output) != len(tabs):
            raise ValueError("Unexpected engine output")
        return output
    except FileNotFoundError:
        raise ValidationError("Node.js was not found. Prepare the portable BI runtime on Windows x64 "
                              "or set DATACANVAS_NODE on the server.") from None
    except PermissionError:
        raise ValidationError("The service account cannot run Node.js. Check the executable permissions.") from None
    except (TimeoutError, subprocess.TimeoutExpired):
        raise ValidationError("Workbook calculation timed out. Reduce the batch size or simplify the formulas.") from None
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        # Never put cell values, the original workbook or raw engine output in logs.
        logger.warning("BI calculation failure %s (exit %s)", type(error).__name__, getattr(error, "returncode", "-"))
        if isinstance(error, subprocess.CalledProcessError) and b"heap out of memory" in (error.stderr or b"").lower():
            raise ValidationError(_RENDER_ERRORS["output"]) from None
        raise ValidationError("Workbook calculation stopped unexpectedly. Run manage.py check_bi_runtime on the server.") from None
