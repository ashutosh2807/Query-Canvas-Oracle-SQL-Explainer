from io import BytesIO
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from django.test import SimpleTestCase

from .services import DriveError
from .upload_checks import check_zip_member, validate_upload


def archive_data(entries, method=ZIP_DEFLATED):
    archive = BytesIO()
    with ZipFile(archive, "w", method) as package:
        for name, contents in entries.items():
            package.writestr(name, contents)
    return archive.getvalue()


class ArchiveBrowsingTests(SimpleTestCase):
    def browse(self, archive, **options):
        from .archive_browser import browse_zip

        return browse_zip(BytesIO(archive), len(archive), **options)

    def test_navigation_infers_folders_without_opening_any_member(self):
        archive = archive_data({"notes/2026/test.txt": "Hello", "empty/": "", "README.txt": "Read me"})
        with patch.object(ZipFile, "open", side_effect=AssertionError("Browsing must only use metadata.")):
            root = self.browse(archive)
            second = self.browse(archive, directory="notes")
            third = self.browse(archive, directory="notes/2026")
            empty = self.browse(archive, directory="empty")
        self.assertEqual(root["kind"], "archive")
        self.assertEqual([(entry["name"], entry["kind"]) for entry in root["entries"]],
                         [("empty", "folder"), ("notes", "folder"), ("README.txt", "file")])
        self.assertEqual(second["entries"][0]["path"], "notes/2026")
        self.assertEqual(third["breadcrumbs"], [{"label": "notes", "path": "notes"},
                                                {"label": "2026", "path": "notes/2026"}])
        self.assertEqual(third["entries"], [{"name": "test.txt", "path": "notes/2026/test.txt", "kind": "file", "size": 5}])
        self.assertFalse(empty["entries"])

    def test_filters_before_paging_and_rejects_non_directory_paths(self):
        archive = archive_data({f"reports/note-{index:03}.txt": "" for index in range(106)})
        page = self.browse(archive, directory="reports", page="2")
        self.assertEqual((page["page"], page["pages"], page["total"]), (2, 2, 106))
        self.assertEqual(len(page["entries"]), 6)
        filtered = self.browse(archive, directory="reports", query="NOTE-105")
        self.assertEqual([entry["name"] for entry in filtered["entries"]], ["note-105.txt"])
        with self.assertRaises(DriveError) as invalid:
            self.browse(archive, directory="../reports")
        self.assertEqual(invalid.exception.status, 400)
        with self.assertRaises(DriveError) as missing:
            self.browse(archive, directory="reports/note-105.txt")
        self.assertEqual(missing.exception.status, 404)

    def test_nested_archives_are_ordinary_items_when_browsing_legacy_zip(self):
        archive = archive_data({"project/wheel.whl": archive_data({"sample.txt": "Hello"})})
        with patch.object(ZipFile, "open", side_effect=AssertionError("Browsing must only use metadata.")):
            result = self.browse(archive, directory="project")
        self.assertEqual(result["entries"][0]["kind"], "file")
        self.assertEqual(result["entries"][0]["name"], "wheel.whl")

    def test_archive_traversal_is_rejected_instead_of_listing_files(self):
        archive = archive_data({"../notes.txt": "Hello"})
        with self.assertRaises(DriveError) as invalid:
            self.browse(archive)
        self.assertEqual(invalid.exception.status, 422)


class ArchiveUploadLimitsTests(SimpleTestCase):
    def validate(self, archive):
        with TemporaryDirectory() as directory:
            payload = Path(directory, "sample.upload")
            payload.write_bytes(archive)
            return validate_upload(payload, "sample.zip", len(archive), ("defender", "mock"), 100_000)

    @patch("drive.upload_checks.scan_upload")
    def test_valid_archive_is_scanned_after_integrity_checks(self, scan):
        payload = Random(81).randbytes(150_000) + b"A small report\n" * 6_000
        for method in (ZIP_DEFLATED, ZIP_STORED):
            with self.subTest(method=method):
                entries = {"project/data.txt": payload, "project/empty/": b""}
                self.assertEqual(self.validate(archive_data(entries, method)), {})
        self.assertEqual(scan.call_count, 2)

    @patch("drive.upload_checks.scan_upload")
    def test_nested_upload_is_rejected_before_antivirus(self, scan):
        nested = archive_data({"sample.txt": "Hello"})
        for filename in ("project/copy.zip", "project/sample.dat"):
            with self.subTest(filename=filename), self.assertRaises(DriveError) as invalid:
                self.validate(archive_data({filename: nested}))
            self.assertEqual(invalid.exception.status, 422)
        scan.assert_not_called()

    def test_members_are_bounded_using_metadata_without_expanding_large_inputs(self):
        entry = ZipInfo("data.txt")
        entry.compress_type = ZIP_DEFLATED
        entry.file_size = 30
        entry.compress_size = 4
        with patch("drive.upload_checks.ZIP_RATIO_MIN_BYTES", 20), patch("drive.upload_checks.ZIP_MAX_RATIO", 5):
            with self.assertRaises(DriveError) as invalid:
                check_zip_member(entry)
        self.assertEqual(invalid.exception.status, 413)

    @patch("drive.upload_checks.scan_upload")
    def test_total_expanded_limit_precedes_antivirus(self, scan):
        archive = archive_data({"one.txt": "Hello", "two.txt": "World"})
        with patch("drive.upload_checks.ZIP_MAX_EXPANDED_BYTES", 9):
            with self.assertRaises(DriveError) as invalid:
                self.validate(archive)
        self.assertEqual(invalid.exception.status, 413)
        scan.assert_not_called()
