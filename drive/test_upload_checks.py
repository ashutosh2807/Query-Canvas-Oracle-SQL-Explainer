import base64
import io
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Entry, StorageQuota


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jGHsAAAAASUVORK5CYII="
)
PDF = b"%PDF-1.4\nstartxref\n0\n%%EOF\n"


class UploadChecksTests(TestCase):
    def setUp(self):
        private = TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name)
        settings = override_settings(
            DRIVE_STORAGE_ROOT=self.root, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
            DRIVE_DEFAULT_QUOTA_BYTES=1024 ** 2,
        )
        self.enterContext(settings)
        self.owner = get_user_model().objects.create_user("upload-owner")
        self.reader = get_user_model().objects.create_user("upload-reader")
        self.client.force_login(self.owner)

    @staticmethod
    def url(name, entry=None):
        return reverse(f"drive:{name}", args=[entry] if entry else [])

    def upload(self, *files):
        return self.client.post(self.url("upload"), {"files": list(files)})

    def assert_empty(self):
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(list(self.root.iterdir()))
        self.assertFalse(StorageQuota.objects.filter(used_bytes__gt=0).exists())

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_multipart_checks_staged_bytes_and_classifies_documents(self, scan, _scanner):
        def before_publish(path, _scanner):
            self.assertTrue(path.is_file())
            self.assertEqual(path.suffix, ".pending")
            self.assertFalse(Entry.objects.exists())

        scan.side_effect = before_publish
        response = self.upload(
            SimpleUploadedFile("input.sql", b"SELECT 1 FROM dual", content_type="image/png"),
            SimpleUploadedFile("canvas.json", b'{"nodes":[],"edges":[]}'),
            SimpleUploadedFile("data.csv", b"label,total\nPopulation,2"),
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual([row["kind"] for row in response.json()["entries"]], ["sql", "diagram", "file"])
        self.assertEqual(scan.call_count, 3)
        self.assertFalse(list(self.root.glob("*.pending")))

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_source_files_use_text_preview_and_attachment_download(self, scan, _scanner):
        sources = {
            "report.PY": '# Report\r\n\r\nprint("hello")\r\n',
            "example.ts": "const result: number = 1;\n",
            "example.html": "<strong>Plain source instead of rendered markup</strong>\n",
        }
        uploaded = self.upload(*(SimpleUploadedFile(name, text.encode()) for name, text in sources.items()))
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        self.assertEqual(scan.call_count, len(sources))
        for entry in uploaded.json()["entries"]:
            with self.subTest(name=entry["name"]):
                preview = self.client.get(self.url("preview", entry["id"]))
                self.assertEqual(preview["Content-Type"], "application/json")
                self.assertEqual(preview.json(), {"kind": "text", "text": sources[entry["name"]], "truncated": False})
                with closing(self.client.get(self.url("download", entry["id"]))) as download:
                    self.assertEqual(download["Content-Type"], "application/octet-stream")
                    self.assertTrue(download["Content-Disposition"].startswith("attachment"))

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_sqlite_databases_are_scanned_and_downloaded_as_attachments(self, scan, _scanner):
        for filename, page_size in (("app.sqlite3", 4096), ("archive.SQLITE", 65536)):
            with self.subTest(filename=filename), closing(sqlite3.connect(":memory:")) as database:
                database.execute(f"PRAGMA page_size = {page_size}")
                database.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")
                contents = database.serialize()
                uploaded = self.upload(SimpleUploadedFile(filename, contents))
                self.assertEqual(uploaded.status_code, 201, uploaded.content)
                entry, = uploaded.json()["entries"]
                self.assertEqual(entry["kind"], "file")
                self.assertEqual(self.client.get(self.url("preview", entry["id"])).json()["kind"], "unsupported")
                with closing(self.client.get(self.url("download", entry["id"]))) as download:
                    self.assertEqual(download["Content-Type"], "application/octet-stream")
                    self.assertTrue(download["Content-Disposition"].startswith("attachment"))
                    self.assertEqual(b"".join(download.streaming_content), contents)
        self.assertEqual(scan.call_count, 2)

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_invalid_sqlite_and_empty_binary_are_rejected(self, scan, _scanner):
        with closing(sqlite3.connect(":memory:")) as database:
            database.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")
            contents = database.serialize()
        for filename, data, status in (
            ("fake.sqlite3", b"Not a database", 415),
            ("truncated.sqlite3", contents[:-1], 415),
            ("invalid-page.sqlite3", contents[:16] + b"\x03\x00" + contents[18:], 415),
            ("empty.sqlite3", b"", 400),
            ("empty.json", b"", 400),
            ("empty.exe", b"", 415),
        ):
            with self.subTest(filename=filename):
                response = self.upload(SimpleUploadedFile(filename, data))
                self.assertEqual(response.status_code, status, response.content)
                self.assert_empty()
        scan.assert_not_called()

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_empty_source_and_sql_files_are_kept(self, scan, _scanner):
        response = self.upload(SimpleUploadedFile("__init__.py", b""), SimpleUploadedFile("draft.sql", b""))
        self.assertEqual(response.status_code, 201, response.content)
        entries = response.json()["entries"]
        self.assertEqual([(entry["name"], entry["kind"], entry["size"]) for entry in entries],
                         [("__init__.py", "file", 0), ("draft.sql", "sql", 0)])
        scan.assert_not_called()

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_bad_format_rolls_back_batch(self, scan, _scanner):
        response = self.upload(
            SimpleUploadedFile("first.sql", b"SELECT 1 FROM dual"),
            SimpleUploadedFile("fake.png", b"I am plain text", content_type="image/png"),
        )
        self.assertEqual(response.status_code, 415, response.content)
        self.assertIn("fake.png", response.json()["error"])
        self.assertEqual(scan.call_count, 1)
        self.assert_empty()

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_bad_json_unsafe_archive_and_binary_text_are_rejected(self, scan, _scanner):
        file = io.BytesIO()
        with ZipFile(file, "w") as zip_file:
            zip_file.writestr("../unsafe.sql", b"SELECT 1")
        for filename, data, status in (
            ("bad.json", b'{"nodes":[]', 415),
            ("binary.sql", b"MZ\x00\x00", 415),
            ("binary.py", b"source\x00bytes", 415),
            ("unsupported.cmd", b"echo hello", 415),
            ("unsafe.zip", file.getvalue(), 422),
            ("unsupported.svg", b"<svg/>", 415),
        ):
            with self.subTest(filename=filename):
                response = self.upload(SimpleUploadedFile(filename, data))
                self.assertEqual(response.status_code, status, response.content)
                self.assert_empty()
        scan.assert_not_called()

    @override_settings(DRIVE_AV_ENGINE="clamav", DRIVE_AV_EXECUTABLE="missing-antivirus")
    @patch("drive.upload_checks.shutil.which", return_value=None)
    def test_unavailable_scanner_keeps_storage_empty(self, _which):
        response = self.upload(SimpleUploadedFile("data.txt", b"Some data"))
        self.assertEqual(response.status_code, 503, response.content)
        self.assert_empty()

    @override_settings(DRIVE_AV_ENGINE="clamav")
    @patch("drive.upload_checks.shutil.which", return_value="scanner")
    @patch("drive.upload_checks.subprocess.run")
    def test_malware_verdict_and_scanner_errors_never_publish(self, run, _which):
        for outcome, status in (
            (subprocess.CompletedProcess([], 1, b"scanner result: FOUND", b""), 422),
            (subprocess.CompletedProcess([], 2, b"", b"scanner failure"), 503),
            (subprocess.CompletedProcess([], 0, b"No files scanned", b""), 503),
            (subprocess.TimeoutExpired("scanner", 120), 503),
        ):
            with self.subTest(outcome=outcome):
                if isinstance(outcome, Exception):
                    run.side_effect = outcome
                else:
                    run.return_value = outcome
                response = self.upload(SimpleUploadedFile("data.txt", b"Some data"))
                self.assertEqual(response.status_code, status, response.content)
                self.assert_empty()

    @override_settings(DRIVE_MAX_UPLOAD_BATCH_BYTES=6)
    @patch("drive.views.upload_scanner")
    def test_non_multipart_and_oversize_batch_are_rejected_before_scanning(self, scanner):
        json = self.client.post(self.url("upload"), {"files": []}, content_type="application/json")
        self.assertEqual(json.status_code, 415)
        response = self.upload(SimpleUploadedFile("one.txt", b"four"), SimpleUploadedFile("two.txt", b"four"))
        self.assertEqual(response.status_code, 413)
        scanner.assert_not_called()
        self.assert_empty()

    @override_settings(DRIVE_MAX_UPLOAD_BYTES=6, DRIVE_MAX_UPLOAD_BATCH_BYTES=12)
    @patch("drive.views.upload_scanner")
    def test_per_file_limit_rejects_oversize_parts_before_scanning(self, scanner):
        response = self.upload(SimpleUploadedFile("one.txt", b"7 bytes"))
        self.assertEqual(response.status_code, 413)
        scanner.assert_not_called()
        self.assert_empty()

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_document_saves_and_renames_keep_real_file_types(self, _scan, _scanner):
        def create(name):
            return self.client.post(self.url("entries"), {
                "name": name, "kind": "sql", "content": "SELECT 1 FROM dual",
            }, content_type="application/json")

        self.assertEqual(create("query.cmd").status_code, 415)
        created = create("query")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["name"], "query.sql")
        uploaded = self.upload(SimpleUploadedFile("memo.txt", b"memo"))
        self.assertEqual(uploaded.status_code, 201)
        item_url = self.url("item", uploaded.json()["entries"][0]["id"])
        renamed = self.client.patch(item_url, {"name": "memo.pdf"}, content_type="application/json")
        self.assertEqual(renamed.status_code, 415)
        renamed = self.client.patch(item_url, {"name": "safe-memo.TXT"}, content_type="application/json")
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["name"], "safe-memo.TXT")

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_preview_handles_text_images_and_permission_checks(self, _scan, _scanner):
        text = "×" * 32_768 + "…"
        response = self.upload(
            SimpleUploadedFile("pic.png", PNG), SimpleUploadedFile("data.txt", text.encode()),
        )
        self.assertEqual(response.status_code, 201, response.content)
        image_id, text_id = [row["id"] for row in response.json()["entries"]]
        metadata = self.client.get(self.url("preview", text_id)).json()
        self.assertEqual(metadata, {"kind": "text", "text": "×" * 32_768, "truncated": True})
        image = self.client.get(self.url("preview", image_id)).json()
        self.assertEqual(image["kind"], "image")
        preview = self.client.get(image["url"])
        self.assertEqual(preview["Content-Type"], "image/png")
        self.assertEqual(preview["Cache-Control"], "private, no-store")
        self.assertIn("sandbox", preview["Content-Security-Policy"])
        self.assertEqual(b"".join(preview.streaming_content), PNG)

        share = self.client.post(self.url("shares", image_id), {"username": self.reader.username, "permissions": ["view"]},
                                 content_type="application/json")
        self.assertEqual(share.status_code, 201, share.content)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(self.url("preview", image_id)).json()["kind"], "unsupported")
        self.assertEqual(self.client.get(image["url"]).status_code, 403)
        self.assertEqual(self.client.get(self.url("preview", text_id)).status_code, 404)

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_pdf_preview_renders_each_page_without_a_system_renderer(self, _scan, _scanner):
        document = io.BytesIO()
        with Image.new("RGB", (120, 80), "red") as first, Image.new("RGB", (80, 120), "blue") as second:
            first.save(document, "PDF", save_all=True, append_images=[second])
        upload = self.upload(SimpleUploadedFile("sample.pdf", document.getvalue()))
        self.assertEqual(upload.status_code, 201, upload.content)
        entry = upload.json()["entries"][0]["id"]
        with patch.dict(os.environ, {"PATH": ""}):
            preview = self.client.get(self.url("preview", entry)).json()
            self.assertEqual(preview["kind"], "pdf")
            sizes = []
            for page in (1, 2):
                payload = self.client.get(preview["url"], {"page": page})
                self.assertEqual(payload.status_code, 200, payload.content)
                self.assertEqual(payload["Content-Type"], "image/png")
                self.assertEqual(payload["X-Drive-Page-Count"], "2")
                with Image.open(io.BytesIO(payload.content)) as image:
                    sizes.append(image.size)
            self.assertGreater(sizes[0][0], sizes[0][1])
            self.assertGreater(sizes[1][1], sizes[1][0])
            self.assertEqual(self.client.get(preview["url"], {"page": 3}).status_code, 404)
            text = self.client.post(preview["text_url"], {"page": 1}, content_type="application/json")
            self.assertEqual(text.status_code, 200, text.content)
            self.assertEqual(text.json()["text"], "")
            search = self.client.post(preview["text_url"], {"query": "test"}, content_type="application/json")
            self.assertEqual(search.json(), {"matches": [], "has_text": False, "truncated": False})

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_corrupt_pdf_has_a_specific_preview_error(self, _scan, _scanner):
        upload = self.upload(SimpleUploadedFile("corrupt.pdf", PDF))
        self.assertEqual(upload.status_code, 201, upload.content)
        entry = upload.json()["entries"][0]["id"]
        response = self.client.get(self.url("preview_file", entry))
        self.assertEqual(response.status_code, 422)
        self.assertIn("damaged", response.json()["error"])

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_preview_serves_csv_rows_and_zip_member_names(self, _scan, _scanner):
        zip_buffer = io.BytesIO()
        with ZipFile(zip_buffer, "w") as archive:
            archive.writestr("report.csv", "code,description")
        upload = self.upload(
            SimpleUploadedFile("table.csv", b'code,description\n1,"comma, kept"\n'),
            SimpleUploadedFile("archive.zip", zip_buffer.getvalue()),
        )
        self.assertEqual(upload.status_code, 201, upload.content)
        csv_id, zip_id = (entry["id"] for entry in upload.json()["entries"])
        csv_preview = self.client.get(self.url("preview", csv_id)).json()
        self.assertEqual(csv_preview["kind"], "document")
        self.assertEqual(csv_preview["sections"][0]["rows"], [["code", "description"], ["1", "comma, kept"]])
        zip_preview = self.client.get(self.url("preview", zip_id)).json()
        self.assertEqual(zip_preview["kind"], "archive")
        self.assertEqual(zip_preview["entries"][0]["name"], "report.csv")

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_truncated_tabular_preview_omits_the_partial_record(self, _scan, _scanner):
        for index, tail in enumerate((b"Partial," + b"x" * 70_000, b'Partial,"line one\n' + b"x" * 70_000 + b'"')):
            with self.subTest(index=index):
                upload = self.upload(SimpleUploadedFile(f"large-{index}.csv", b"Code,Description\n1,Complete\n" + tail))
                self.assertEqual(upload.status_code, 201, upload.content)
                entry = upload.json()["entries"][0]["id"]
                response = self.client.get(self.url("preview", entry)).json()
                self.assertEqual(response["kind"], "document")
                self.assertTrue(response["truncated"])
                self.assertEqual(response["sections"][0]["rows"], [["Code", "Description"], ["1", "Complete"]])

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_multipart_archives_share_one_expansion_budget_and_roll_back(self, scan, _scanner):
        def package(name, members):
            data = io.BytesIO()
            with ZipFile(data, "w") as archive:
                for filename, content in members.items():
                    archive.writestr(filename, content)
            return SimpleUploadedFile(name, data.getvalue())

        word_parts = {"[Content_Types].xml": b"<a/>", "word/document.xml": b"<b/>"}
        with patch("drive.upload_checks.ZIP_MAX_EXPANDED_BYTES", 9):
            oversized = self.upload(
                package("notes.zip", {"notes.txt": b"Hello"}),
                package("document.docx", word_parts),
            )
            self.assertEqual(oversized.status_code, 413, oversized.content)
            self.assertIn("combined", oversized.json()["error"])
            self.assertEqual(scan.call_count, 1)
            self.assert_empty()

            accepted = self.upload(
                package("notes.zip", {"notes.txt": b"A"}),
                package("document.docx", word_parts),
                SimpleUploadedFile("ordinary.txt", b"Ordinary text is not archive expansion."),
            )
            self.assertEqual(accepted.status_code, 201, accepted.content)
            self.assertEqual(len(accepted.json()["entries"]), 3)
            self.assertEqual(scan.call_count, 4)
