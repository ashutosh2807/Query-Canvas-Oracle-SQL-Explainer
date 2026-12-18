"""Render and inspect PDF pages in short-lived processes."""

import json
import math
import re
import subprocess
import sys
from contextlib import closing
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore


MAX_PAGE_PIXELS = 1440
MAX_PNG_BYTES = 8 * 1024 ** 2
MAX_PAGE_TEXT = 32_768
MAX_SEARCH_PAGES = 200
MAX_SEARCH_TEXT = 1024 ** 2
MAX_SEARCH_RECTS = 2_000
MAX_HIT_RECTS = 32
MAX_TEXT_BYTES = 256 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_END = b"IEND\xaeB`\x82"
RENDER_SLOTS = BoundedSemaphore(2)


def run_worker(path, operation, value, limit):
    from .services import DriveError

    with TemporaryDirectory(prefix="drive-preview-") as directory:
        output = Path(directory) / "preview"
        command = [
            sys.executable, "-I", str(Path(__file__).resolve()),
            str(path), operation, str(output),
        ]
        if not RENDER_SLOTS.acquire(blocking=False):
            raise DriveError("The PDF renderer is busy. Try again in a moment.", 503)
        try:
            result = subprocess.run(
                command, cwd=directory, input=json.dumps(value).encode("ascii"), stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=8, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DriveError("The PDF preview could not finish. Try again or download the file.", 503) from exc
        finally:
            RENDER_SLOTS.release()
        if result.returncode == 2:
            raise DriveError("That PDF page does not exist.", 404)
        if result.returncode == 3:
            raise DriveError("The PDF could not be opened. It may be password-protected or damaged.", 422)
        if result.returncode == 4:
            raise DriveError("The PDF renderer is unavailable. Install the project’s preview dependencies.", 503)
        try:
            result.check_returncode()
            with output.open("rb") as preview:
                data = preview.read(limit + 1)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise DriveError("The PDF preview could not be completed.", 422) from exc
        if len(data) > limit:
            raise DriveError("The PDF preview exceeds the output size limit.", 422)
    return data, result.stdout


def render_page(path, page_number):
    from .services import DriveError

    data, stdout = run_worker(path, "render", page_number, MAX_PNG_BYTES)
    try:
        page_count = int(stdout)
    except ValueError as exc:
        raise DriveError("This PDF page could not be rendered.", 422) from exc
    if page_count < page_number or not (data.startswith(PNG_SIGNATURE) and data.endswith(PNG_END)):
        raise DriveError("This PDF page could not be rendered.", 422)
    return data, page_count


def pdf_text(path, operation, value):
    from .services import DriveError

    data, _ = run_worker(path, operation, value, MAX_TEXT_BYTES)
    try:
        return json.loads(data)
    except (UnicodeError, ValueError) as exc:
        raise DriveError("The PDF text could not be read.", 422) from exc


def page_text(pdf, index, limit=MAX_PAGE_TEXT):
    with closing(pdf[index]) as page, closing(page.get_textpage()) as text_page:
        length = text_page.count_chars()
        sample = text_page.get_text_range(0, min(length, limit)) if length > 0 else ""
        return sample.replace("\r\n", "\n"), length > limit


def bitmap_metrics(page):
    width, height = page.get_size()
    if not all(math.isfinite(size) and size > 0 for size in (width, height)):
        raise ValueError("Invalid PDF page size")
    scale = min(2.0, MAX_PAGE_PIXELS / max(width, height))
    return scale, math.ceil(width * scale), math.ceil(height * scale)


def folded_offsets(sample):
    """Map case-folded text characters to PDFium's UTF-16 text offsets."""
    if sample.isascii():
        return range(len(sample))
    offsets = []
    offset = 0
    for char in sample:
        offsets.extend([offset] * len(char.casefold()))
        offset += 2 if ord(char) > 0xFFFF else 1
    return offsets


def bitmap_rectangle(converter, bounds, width, height):
    if not all(map(math.isfinite, bounds)):
        return None
    x1, y1 = converter.to_bitmap(bounds[0], bounds[1])
    x2, y2 = converter.to_bitmap(bounds[2], bounds[3])
    left, right = max(0, min(x1, x2)), min(width, max(x1, x2))
    top, bottom = max(0, min(y1, y2)), min(height, max(y1, y2))
    if left < right and top < bottom:
        return [round(value, 6) for value in (left / width, top / height, (right - left) / width, (bottom - top) / height)]
    return None


def highlight_hits(page, text_page, sample, matches, budget):
    import pypdfium2 as pdfium

    _, width, height = bitmap_metrics(page)
    # Match PdfPage.render's default canvas, including the page's own rotation and crop box.
    converter = pdfium.PdfPosConv(page, (0, 0, width, height, 0))
    offsets = folded_offsets(sample)
    char_index = pdfium.raw.FPDFText_GetCharIndexFromTextIndex
    hits = []
    limited = False
    previous = None
    for match in matches:
        if budget == 0:
            return hits, budget, True
        start = char_index(text_page, offsets[match.start()])
        end = char_index(text_page, offsets[match.end() - 1])
        if start < 0 or end < start or (start, end) == previous:
            continue
        previous = (start, end)
        count = text_page.count_rects(start, end - start + 1)
        limit = min(count, budget, MAX_HIT_RECTS)
        limited |= limit < count
        rectangles = []
        for index in range(limit):
            rectangle = bitmap_rectangle(converter, text_page.get_rect(index), width, height)
            if rectangle is not None:
                rectangles.append(rectangle)
        if rectangles:
            hits.append(rectangles)
            budget -= len(rectangles)
    return hits, budget, limited


def search_text(pdf, query):
    matches = []
    highlights = {}
    has_text = False
    remaining = MAX_SEARCH_TEXT
    budget = MAX_SEARCH_RECTS
    pages = min(len(pdf), MAX_SEARCH_PAGES)
    truncated = pages < len(pdf)
    pattern = re.compile(r"\s+".join(re.escape(part) for part in query.casefold().split()))
    for index in range(pages):
        if remaining == 0:
            truncated = True
            break
        with closing(pdf[index]) as page, closing(page.get_textpage()) as text_page:
            length = text_page.count_chars()
            limit = min(length, remaining, MAX_PAGE_TEXT)
            if not limit:
                continue
            sample = text_page.get_text_range(0, limit, errors="surrogatepass")
            remaining -= limit
            truncated |= limit < length
            has_text |= bool(sample.strip())
            occurrences = pattern.finditer(sample.casefold())
            first = next(occurrences, None)
            if first is None:
                continue
            matches.append(index + 1)
            if not budget:
                truncated = True
                continue
            hits, budget, limited = highlight_hits(page, text_page, sample, chain((first,), occurrences), budget)
            truncated |= limited
            if hits:
                highlights[index + 1] = hits
    result = {"matches": matches, "has_text": has_text, "truncated": truncated}
    if highlights:
        result["highlights"] = highlights
    return result


def render_bitmap(pdf, index, output):
    with closing(pdf[index]) as page:
        scale, _, _ = bitmap_metrics(page)
        with closing(page.render(scale=scale)) as bitmap, bitmap.to_pil() as image:
            image.save(output, format="PNG")


def run_in_worker(path, operation, output):
    try:
        import pypdfium2 as pdfium
        import PIL.Image  # Ensure the bitmap encoder is installed.
    except (ImportError, OSError):
        return 4

    try:
        value = json.load(sys.stdin)
        with pdfium.PdfDocument(path) as pdf:
            if operation == "search":
                result = search_text(pdf, value)
            else:
                if not 1 <= value <= len(pdf):
                    return 2
                if operation == "render":
                    render_bitmap(pdf, value - 1, output)
                    print(len(pdf))
                    return 0
                sample, truncated = page_text(pdf, value - 1)
                result = {"text": sample, "truncated": truncated}
            Path(output).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8", errors="replace")
    except (pdfium.PdfiumError, OSError, ValueError, OverflowError):
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(run_in_worker(*sys.argv[1:4]))
