import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pypdfium2
from django.test import SimpleTestCase
from PIL import Image

from .pdf_previews import pdf_text, render_page, search_text


def make_pdf(path, content, page_options=b""):
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 240] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R " + page_options + b" >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]
    pdf = io.BytesIO(b"%PDF-1.4\n")
    pdf.seek(0, io.SEEK_END)
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(pdf.tell())
        pdf.write(b"%d 0 obj\n" % number + obj + b"\nendobj\n")
    xref = pdf.tell()
    pdf.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        pdf.write(b"%010d 00000 n \n" % offset)
    pdf.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    path.write_bytes(pdf.getvalue())


class PdfHighlightTests(SimpleTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.pdf = Path(directory) / "preview.pdf"

    def test_repeated_hit_rectangles_align_to_the_bitmap_in_rotated_and_cropped_pages(self):
        for options in (b"", b"/CropBox [29 24 269 214] /Rotate 90", b"/CropBox [29 24 269 214] /Rotate 270"):
            with self.subTest(options=options):
                make_pdf(self.pdf, b"BT /F1 18 Tf 53 173 Td (Alpha) Tj 112 -78 Td (Alpha) Tj ET", options)
                result = pdf_text(self.pdf, "search", "alpha")
                self.assertEqual(result["matches"], [1])
                self.assertTrue(result["has_text"])
                self.assertFalse(result["truncated"])
                hits = result["highlights"]["1"]
                self.assertEqual(len(hits), 2)
                image_data, _ = render_page(self.pdf, 1)
                with Image.open(io.BytesIO(image_data)) as image:
                    gray = image.convert("L")
                    for hit in hits:
                        self.assertEqual(len(hit), 1)
                        left, top, width, height = hit[0]
                        self.assertGreater(width, 0)
                        self.assertGreater(height, 0)
                        self.assertLessEqual(left + width, 1.000001)
                        self.assertLessEqual(top + height, 1.000001)
                        edges = (left, top, left + width, top + height)
                        sizes = (image.width, image.height) * 2
                        crop = gray.crop(tuple(round(value * size) for value, size in zip(edges, sizes)))
                        self.assertLess(crop.getextrema()[0], 24, "Highlight should overlap rendered text")
                    self.assertNotEqual(hits[0], hits[1])

    def test_search_highlights_folded_words_and_a_phrase_across_line_breaks(self):
        make_pdf(self.pdf, b"BT /F1 18 Tf 53 173 Td (Stra\337e) Tj 0 -32 Td (Omega) Tj ET")
        result = pdf_text(self.pdf, "search", "  STRASSE   omega  ")
        self.assertEqual(result["matches"], [1])
        self.assertEqual(len(result["highlights"]["1"]), 1)
        self.assertEqual(len(result["highlights"]["1"][0]), 2)

    def test_no_matching_text_keeps_the_existing_response_shape(self):
        make_pdf(self.pdf, b"BT /F1 18 Tf 53 173 Td (Alpha) Tj ET")
        self.assertEqual(
            pdf_text(self.pdf, "search", "beta"),
            {"matches": [], "has_text": True, "truncated": False},
        )

    def test_search_highlight_budget_limits_rectangles(self):
        make_pdf(self.pdf, b"BT /F1 18 Tf 53 173 Td (Alpha Alpha Alpha) Tj ET")
        with pypdfium2.PdfDocument(self.pdf) as pdf, patch("drive.pdf_previews.MAX_SEARCH_RECTS", 2):
            result = search_text(pdf, "alpha")
        self.assertEqual(result["matches"], [1])
        self.assertEqual(len(result["highlights"][1]), 2)
        self.assertTrue(result["truncated"])
