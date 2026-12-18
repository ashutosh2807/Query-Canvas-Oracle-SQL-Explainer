from io import BytesIO
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from django.test import SimpleTestCase

from .document_previews import document_preview


OFFICE = "http://schemas.openxmlformats.org"
REL = f"{OFFICE}/officeDocument/2006/relationships"
PKG = f"{OFFICE}/package/2006/relationships"
WORD = f"{OFFICE}/wordprocessingml/2006/main"
SHEET = f"{OFFICE}/spreadsheetml/2006/main"
PRESENTATION = f"{OFFICE}/presentationml/2006/main"
DRAW = f"{OFFICE}/drawingml/2006/main"


def package(parts):
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for part, content in parts.items():
            archive.writestr(part, content)
    return buffer


def preview(name, parts):
    buffer = package(parts)
    return document_preview(buffer, name, buffer.tell())


class DocumentPreviewTests(SimpleTestCase):
    def test_word_paragraphs_and_line_breaks(self):
        result = preview("Notes.DOCX", {"word/document.xml": f"""
            <w:document xmlns:w="{WORD}"><w:body>
                <w:p><w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>Project status</w:t></w:r>
                    <w:r><w:rPr><w:vanish/></w:rPr><w:t>Hidden Word text</w:t></w:r></w:p>
                <w:p><w:r><w:t>First line</w:t><w:br/><w:t>Second &amp; final</w:t></w:r></w:p>
            </w:body></w:document>
        """})
        self.assertEqual(result["kind"], "document")
        self.assertEqual(result["sections"][0]["text"], "Project status\n\nFirst line\nSecond & final")
        self.assertFalse(result["truncated"])

    def test_spreadsheet_uses_workbook_relationships_and_cell_types(self):
        result = preview("Budget.xlsx", {
            "xl/workbook.xml": f"""
                <workbook xmlns="{SHEET}" xmlns:r="{REL}"><sheets>
                    <sheet name="Budget" sheetId="1" r:id="shown"/>
                    <sheet name="Hidden" sheetId="2" state="hidden" r:id="hidden"/>
                </sheets></workbook>
            """,
            "xl/_rels/workbook.xml.rels": f"""
                <Relationships xmlns="{PKG}">
                    <Relationship Id="shown" Type="{REL}/worksheet" Target="/xl/worksheets/details.xml"/>
                    <Relationship Id="hidden" Type="{REL}/worksheet" Target="worksheets/hidden.xml"/>
                    <Relationship Id="shared" Type="{REL}/sharedStrings" Target="sharedStrings.xml"/>
                </Relationships>
            """,
            "xl/sharedStrings.xml": f'<sst xmlns="{SHEET}"><si><r><t>Re</t></r><r><t>venue</t></r></si></sst>',
            "xl/worksheets/details.xml": f"""
                <worksheet xmlns="{SHEET}"><sheetData>
                    <row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1"><f>1+2</f><v>3</v></c></row>
                    <row r="6"><c r="B6" t="inlineStr"><is><t>Next Quarter</t></is></c><c r="C6" t="b"><v>1</v></c></row>
                </sheetData></worksheet>
            """,
            "xl/worksheets/hidden.xml": f'<worksheet xmlns="{SHEET}"/>',
        })
        self.assertEqual(result["kind"], "document")
        self.assertEqual(result["sections"], [{
            "title": "Budget", "columns": ["Row", "A", "B", "C"],
            "rows": [["1", "Revenue", "", "3"], ["6", "", "Next Quarter", "TRUE"]],
        }])

    def test_slides_use_deck_order_and_never_resolve_external_relationships(self):
        def slide(text, show="true"):
            return (f'<p:sld xmlns:p="{PRESENTATION}" xmlns:a="{DRAW}" show="{show}">'
                    f'<p:cSld><p:spTree><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:spTree></p:cSld></p:sld>')

        result = preview("Deck.pptx", {
            "ppt/presentation.xml": f"""
                <p:presentation xmlns:p="{PRESENTATION}" xmlns:r="{REL}"><p:sldIdLst>
                    <p:sldId id="257" r:id="later"/><p:sldId id="256" r:id="earlier"/><p:sldId id="258" r:id="remote"/>
                    <p:sldId id="259" r:id="hidden"/>
                </p:sldIdLst></p:presentation>
            """,
            "ppt/_rels/presentation.xml.rels": f"""
                <Relationships xmlns="{PKG}">
                    <Relationship Id="earlier" Type="{REL}/slide" Target="slides/slide1.xml"/>
                    <Relationship Id="later" Type="{REL}/slide" Target="slides/slide2.xml"/>
                    <Relationship Id="remote" Type="{REL}/slide" Target="https://example.com/" TargetMode="External"/>
                    <Relationship Id="hidden" Type="{REL}/slide" Target="slides/slide3.xml"/>
                </Relationships>
            """,
            "ppt/slides/slide1.xml": slide("After"),
            "ppt/slides/slide2.xml": slide("Before"),
            "ppt/slides/slide3.xml": slide("Hidden slide", show="0"),
        })
        self.assertEqual(result["kind"], "document")
        self.assertEqual(result["sections"], [
            {"title": "Slide 1", "text": "Before"},
            {"title": "Slide 2", "text": "After"},
        ])
        self.assertTrue(result["truncated"])

    def test_hidden_columns_and_rows_are_omitted_from_excel_preview(self):
        result = preview("Workbook.xlsx", {
            "xl/workbook.xml": f"""
                <workbook xmlns="{SHEET}" xmlns:r="{REL}"><sheets>
                    <sheet name="Visible" sheetId="1" r:id="shown"/>
                </sheets></workbook>
            """,
            "xl/_rels/workbook.xml.rels": f"""
                <Relationships xmlns="{PKG}">
                    <Relationship Id="shown" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/>
                </Relationships>
            """,
            "xl/worksheets/sheet1.xml": f"""
                <worksheet xmlns="{SHEET}">
                    <cols><col min="2" max="3" hidden="1"/><col min="5" max="6" hidden="false"/></cols>
                    <sheetData>
                        <row r="1">
                            <c r="A1" t="str"><v>Left</v></c><c r="B1" t="str"><v>Hidden B</v></c>
                            <c r="C1" t="str"><v>Hidden C</v></c><c r="D1" t="str"><v>Right</v></c>
                            <c r="E1" t="str"><v>Visible E</v></c>
                        </row>
                        <row r="2" hidden="true"><c r="A2" t="str"><v>Hidden row</v></c></row>
                    </sheetData>
                </worksheet>
            """,
        })
        self.assertEqual(result["sections"], [{
            "title": "Visible", "columns": ["Row", "A", "D", "E"],
            "rows": [["1", "Left", "Right", "Visible E"]],
        }])

    def test_zip_lists_names_without_reading_contents(self):
        buffer = package({"tasks/": "", "tasks/notes.txt": "a note"})
        with patch.object(ZipFile, "open", side_effect=AssertionError("Do not read ZIP member payloads.")):
            result = document_preview(buffer, "Archive.zip", buffer.tell())
        self.assertEqual(result["sections"][0]["rows"], [
            ["tasks/", "Folder", ""], ["tasks/notes.txt", "File", "6"],
        ])

    def test_zip64_is_rejected_before_opening_the_directory(self):
        with patch("zipfile.ZIP64_LIMIT", 1):
            buffer = package({"notes.txt": "a note"})
        self.assertIn(b"PK\x06\x07", buffer.getvalue())
        with patch("drive.document_previews.ZipFile", side_effect=AssertionError("Open no ZIP64 directory.")):
            result = document_preview(buffer, "Archive.zip", buffer.tell())
        self.assertEqual(result["kind"], "unsupported")

    def test_legacy_standard_archives_do_not_need_upload_metadata(self):
        buffer = package({"Old Documents/note.txt": "a note"})
        with ZipFile(buffer, "a") as archive:
            archive.comment = b"Archived outside QueryCanvas"
        result = document_preview(buffer, "Legacy.ZIP", len(buffer.getvalue()))
        self.assertEqual(result["kind"], "document")
        self.assertEqual(result["sections"][0]["rows"], [["Old Documents/note.txt", "File", "6"]])

    def test_archives_with_invalid_xml_or_oversized_parts_have_a_safe_fallback(self):
        for archive, part in [
            ("bad.docx", "not XML"),
            ("bad.docx", '<!DOCTYPE document SYSTEM "ignored"><document/>'),
            ("bad.docx", b"x" * 4_194_305),
            ("bad.docx", b"\xff\xfe" + '<!DOCTYPE document SYSTEM "ignored"><document/>'.encode("utf-16-le")),
        ]:
            with self.subTest(archive=archive, part_length=len(part)):
                self.assertEqual(preview(archive, {"word/document.xml": part})["kind"], "unsupported")
        self.assertEqual(document_preview(BytesIO(b"not an archive"), "broken.zip", 14)["kind"], "unsupported")

    def test_unsupported_archive_member_errors_have_a_safe_fallback(self):
        buffer = package({"word/document.xml": "<document/>"})
        with patch.object(ZipFile, "open", side_effect=NotImplementedError("Unsupported archive member.")):
            result = document_preview(buffer, "Notes.docx", buffer.tell())
        self.assertEqual(result["kind"], "unsupported")

    def test_returned_text_is_bounded(self):
        result = preview("Long.docx", {
            "word/document.xml": f'<w:document xmlns:w="{WORD}"><w:body>'
            '<w:p><w:r><w:t>' + "a" * 65_537 + '</w:t></w:r></w:p></w:body></w:document>',
        })
        self.assertEqual(result["kind"], "document")
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["sections"][0]["text"]), 65_536)
