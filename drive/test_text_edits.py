from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from organization.models import EditorPreferences

from .models import Entry, FileVersion, StorageQuota
from .recovery import recovery_path
from .services import DriveError, blob_path


class DriveTextEditTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=self.root, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        self.enterContext(patch("drive.views.upload_scanner", return_value=("defender", "scanner")))
        self.scanner = self.enterContext(patch("drive.upload_checks.scan_upload"))
        self.owner = get_user_model().objects.create_user("text-owner")
        self.reader = get_user_model().objects.create_user("text-reader")
        self.client.force_login(self.owner)

    def upload(self, name, content):
        result = self.client.post(reverse("drive:upload"), {
            "files": SimpleUploadedFile(name, content),
        })
        self.assertEqual(result.status_code, 201, result.content)
        return result.json()["entries"][0]

    def read(self, entry):
        return self.client.get(reverse("drive:text", args=[entry["id"]]))

    def write(self, entry, content, *, use_version=True):
        payload = {"content": content}
        if use_version:
            payload["expected_updated_at"] = entry["updated_at"]
        return self.client.patch(reverse("drive:item", args=[entry["id"]]), payload, content_type="application/json")

    def history(self, entry, page=1):
        return self.client.get(reverse("drive:versions", args=[entry["id"]]), {"page": page})

    def test_versioned_save_preserves_bom_and_returns_new_revision(self):
        original = self.upload("audit.py", b"\xef\xbb\xbf# Original\r\n")
        self.assertTrue(original["editable"])
        read = self.read(original).json()
        self.assertTrue(read["utf8_bom"])
        self.assertEqual(read["content"], "# Original\r\n")
        self.assertEqual(read["max_bytes"], 8 * 1024 ** 2)
        self.assertEqual(read["editor_preferences"], {"mode": "off", "delay_ms": 1000})
        EditorPreferences.objects.create(user=self.owner, mode="after_delay", delay_ms=1800)
        self.assertEqual(self.read(original).json()["editor_preferences"], {"mode": "after_delay", "delay_ms": 1800})
        self.assertEqual(self.write(original, "missing version", use_version=False).status_code, 400)

        self.scanner.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            saved = self.write(original, "\ufeff# Updated file\r\n")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.scanner.assert_called_once()
        self.assertNotEqual(saved.json()["updated_at"], original["updated_at"])
        stale = self.write(original, "# outdated update")
        self.assertEqual(stale.status_code, 409, stale.content)
        self.assertEqual(stale.json()["code"], "version_conflict")
        self.assertEqual(self.read(original).json()["content"], "# Updated file\r\n")
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, len("\ufeff# Updated file\r\n".encode()))
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).history_used_bytes, len(b"\xef\xbb\xbf# Original\r\n"))
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_missing_contents_can_be_replaced_with_a_versioned_save(self):
        result = self.client.post(reverse("drive:entries"), {
            "name": "report.sql", "kind": "sql", "content": "SELECT 1 FROM dual",
        }, content_type="application/json")
        self.assertEqual(result.status_code, 201)
        entry = result.json()
        original = Entry.objects.get(pk=entry["id"])
        recovery_path(original.blob_id).unlink()
        blob_path(original.blob_id).unlink()

        unavailable = self.read(entry)
        self.assertEqual(unavailable.status_code, 404)
        self.assertEqual(unavailable.json()["code"], "blob_missing")
        self.assertEqual(self.history(entry).json()["versions"][0]["number"], 1)
        self.assertFalse(self.history(entry).json()["versions"][0]["available"])

        replacement = self.write(entry, "\ufeffSELECT 2 FROM dual\r\n")
        self.assertEqual(replacement.status_code, 200)
        self.assertEqual(replacement.json()["id"], entry["id"])
        self.assertEqual(self.read(entry).json()["content"], "SELECT 2 FROM dual\r\n")
        self.assertTrue(self.read(entry).json()["utf8_bom"])
        self.assertEqual([v["number"] for v in self.history(entry).json()["versions"]], [2, 1])
        self.assertEqual([v["available"] for v in self.history(entry).json()["versions"]], [True, False])
        self.assertEqual(self.write(entry, "SELECT 3 FROM dual").status_code, 409)

    def test_truncated_text_does_not_open_as_an_empty_file(self):
        entry = self.upload("sample.py", b"print('hello')")
        blob_id = Entry.objects.get(pk=entry["id"]).blob_id
        recovery_path(blob_id).unlink()
        blob_path(blob_id).write_bytes(b"")
        for response in (self.read(entry), self.client.get(reverse("drive:preview", args=[entry["id"]]))):
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["code"], "blob_missing")
        self.assertFalse(self.history(entry).json()["versions"][0]["available"])

    def test_save_preserves_generic_json_type_and_rejects_invalid_json(self):
        entry = self.upload("report.json", b'{"name":"report"}')
        invalid = self.write(entry, '{"name":}')
        self.assertEqual(invalid.status_code, 415, invalid.content)
        self.assertEqual(self.read(entry).json()["content"], '{"name":"report"}')
        valid = self.write(entry, '{"nodes":[],"edges":[]}')
        self.assertEqual(valid.status_code, 200, valid.content)
        self.assertEqual(valid.json()["kind"], "file")

    def test_scanner_failure_does_not_replace_content_or_change_quota(self):
        entry = self.upload("report.txt", b"original")
        self.scanner.side_effect = DriveError("The scanner rejected the file.", 422)
        blocked = self.write(entry, "new text")
        self.assertEqual(blocked.status_code, 422, blocked.content)
        self.assertEqual(self.read(entry).json()["content"], "original")
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, len(b"original"))
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_save_rechecks_version_after_the_scanner_runs(self):
        entry = self.upload("notes.txt", b"old text")
        updated_at = timezone.now() + timedelta(seconds=1)

        def concurrent_update(*_):
            Entry.objects.filter(pk=entry["id"]).update(updated_at=updated_at)

        self.scanner.side_effect = concurrent_update
        rejected = self.write(entry, "new text")
        self.assertEqual(rejected.status_code, 409, rejected.content)
        self.assertEqual(rejected.json()["code"], "version_conflict")
        current = self.read(entry).json()
        self.assertEqual(current["updated_at"], updated_at.isoformat())
        self.assertEqual(current["content"], "old text")
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_other_files_still_count_against_quota_during_a_save(self):
        entry = self.upload("notes.txt", b"1234")
        self.upload("other.txt", b"12345")
        StorageQuota.objects.filter(owner=self.owner).update(limit_bytes=10)
        response = self.write(entry, "new text")
        self.assertEqual(response.status_code, 413, response.content)
        self.assertEqual(self.read(entry).json()["content"], "1234")
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, 9)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_text_reader_cannot_write_and_editor_can_clear_content(self):
        entry = self.upload("notes.txt", b"notes")
        share_url = reverse("drive:shares", args=[entry["id"]])
        shared = self.client.post(share_url, {"username": self.reader.username, "permissions": ["view"]},
                                  content_type="application/json")
        self.assertEqual(shared.status_code, 201, shared.content)
        self.client.force_login(self.reader)
        self.assertTrue(self.read(entry).json()["editable"])
        self.assertEqual(self.write(entry, "changes").status_code, 403)
        self.client.force_login(self.owner)
        empty = self.write(entry, "")
        self.assertEqual(empty.status_code, 200, empty.content)
        self.assertEqual(self.read(entry).json()["content"], "")
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, 0)

    def test_history_attributes_shared_edit_and_keeps_original_content(self):
        entry = self.upload("notes.txt", b"original\nkeep\n")
        self.assertEqual(self.history(entry).json()["versions"][0]["author"], self.owner.username)
        share_url = reverse("drive:shares", args=[entry["id"]])
        shared = self.client.post(
            share_url, {"username": self.reader.username, "permissions": ["view"]}, content_type="application/json",
        )
        self.assertEqual(shared.status_code, 201, shared.content)
        self.client.force_login(self.reader)
        self.assertEqual(self.history(entry).status_code, 403)
        self.client.force_login(self.owner)
        edited_share = self.client.post(
            share_url, {"username": self.reader.username, "permissions": ["view", "edit"]},
            content_type="application/json",
        )
        self.assertEqual(edited_share.status_code, 201, edited_share.content)
        self.client.force_login(self.reader)
        saved = self.write(entry, "revised\nkeep\n")
        self.assertEqual(saved.status_code, 200, saved.content)
        latest, original = self.history(entry).json()["versions"]
        self.assertEqual((latest["number"], latest["author"], latest["author_id"]), (2, "text-reader", self.reader.pk))
        self.assertEqual((original["number"], original["author"]), (1, "text-owner"))
        self.reader.username = "renamed"
        self.reader.save(update_fields=["username"])
        self.assertEqual(self.history(entry).json()["versions"][0]["author"], "text-reader")

        detail = self.client.get(reverse("drive:version", args=[entry["id"], original["id"]]))
        self.assertEqual(detail.json()["content"], "original\nkeep\n")
        diff = self.client.get(reverse("drive:version_diff", args=[entry["id"], latest["id"]])).json()
        self.assertEqual(diff["previous"], original)
        self.assertEqual(diff["version"], latest)
        self.assertEqual(
            [(row["kind"], row["text"]) for row in diff["hunks"][0]["rows"]],
            [("remove", "original"), ("add", "revised"), ("context", "keep")],
        )

    def test_noop_save_and_failed_save_preserve_history(self):
        entry = self.upload("notes.txt", b"original")
        initial = self.history(entry).json()
        self.scanner.reset_mock()
        unchanged = self.write(entry, "original")
        self.assertEqual(unchanged.status_code, 200, unchanged.content)
        self.assertEqual(unchanged.json()["updated_at"], entry["updated_at"])
        self.scanner.assert_not_called()
        self.scanner.side_effect = DriveError("Rejected.", 422)
        self.assertEqual(self.write(entry, "new").status_code, 422)
        self.assertEqual(self.history(entry).json(), initial)

    def test_first_edit_creates_unattributed_baseline_for_legacy_files(self):
        entry = self.upload("legacy.txt", b"legacy")
        FileVersion.objects.filter(entry_id=entry["id"]).delete()
        self.assertEqual(self.history(entry).json()["versions"], [])
        saved = self.write(entry, "new")
        self.assertEqual(saved.status_code, 200, saved.content)
        latest, baseline = self.history(entry).json()["versions"]
        self.assertEqual(latest["author"], self.owner.username)
        self.assertIsNone(baseline["author"])
        detail = self.client.get(reverse("drive:version", args=[entry["id"], baseline["id"]]))
        self.assertEqual(detail.json()["content"], "legacy")

    @override_settings(DRIVE_TEXT_MAX_BYTES=8)
    def test_comparison_reports_previous_content_that_exceeds_editor_limit(self):
        entry = self.upload("notes.txt", b"longer than editor limit")
        saved = self.write(entry, "short")
        self.assertEqual(saved.status_code, 200, saved.content)
        latest, original = self.history(entry).json()["versions"]
        result = self.client.get(reverse("drive:version_diff", args=[entry["id"], latest["id"]]))
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["previous"], original)
        self.assertFalse(result.json()["identical"])
        self.assertIn("too large", result.json()["unavailable_reason"])

    @override_settings(DRIVE_HISTORY_MAX_VERSIONS=3)
    def test_version_limit_prunes_old_blobs_and_subtree_delete_releases_storage(self):
        folder = self.client.post(reverse("drive:entries"), {"kind": "folder", "name": "Archive"},
                                  content_type="application/json").json()
        uploaded = self.client.post(reverse("drive:upload"), {
            "parent": folder["id"], "files": SimpleUploadedFile("notes.txt", b"0"),
        })
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        entry = uploaded.json()["entries"][0]
        for value in range(1, 6):
            with self.captureOnCommitCallbacks(execute=True):
                saved = self.write(entry, str(value))
            self.assertEqual(saved.status_code, 200, saved.content)
            entry = saved.json()
        versions = self.history(entry).json()["versions"]
        self.assertEqual([version["number"] for version in versions], [6, 5, 4])
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).history_used_bytes, 2)
        self.assertEqual(len(list(self.root.iterdir())), 3)

        with self.captureOnCommitCallbacks(execute=True):
            deleted = self.client.delete(reverse("drive:item", args=[folder["id"]]))
        self.assertEqual(deleted.status_code, 200, deleted.content)
        quota = StorageQuota.objects.get(owner=self.owner)
        self.assertEqual((quota.used_bytes, quota.history_used_bytes), (0, 0))
        self.assertFalse(FileVersion.objects.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    @override_settings(DRIVE_HISTORY_MAX_BYTES=5)
    def test_history_budget_retires_oldest_snapshot_across_files(self):
        first = self.upload("first.txt", b"old")
        second = self.upload("second.txt", b"old!")
        oldest = self.history(first).json()["versions"][0]
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.write(first, "one").status_code, 200)
            self.assertEqual(self.write(second, "two").status_code, 200)
        self.assertEqual([v["number"] for v in self.history(first).json()["versions"]], [2])
        self.assertEqual([v["number"] for v in self.history(second).json()["versions"]], [2, 1])
        self.assertEqual(
            self.client.get(reverse("drive:version", args=[first["id"], oldest["id"]])).status_code, 404,
        )
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).history_used_bytes, 4)
        self.assertEqual(len(list(self.root.iterdir())), 3)

    @override_settings(DRIVE_HISTORY_MAX_BYTES=5)
    def test_oversized_snapshot_does_not_displace_other_files_history(self):
        first = self.upload("first.txt", b"old")
        second = self.upload("second.txt", b"too large")
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.write(first, "one").status_code, 200)
            self.assertEqual(self.write(second, "two").status_code, 200)
        self.assertEqual([v["number"] for v in self.history(first).json()["versions"]], [2, 1])
        self.assertEqual([v["number"] for v in self.history(second).json()["versions"]], [2])
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).history_used_bytes, 3)

    def test_copied_sql_file_starts_independent_history(self):
        entry = self.client.post(reverse("drive:entries"), {
            "kind": "sql", "name": "sample", "content": "select 1 from dual",
        }, content_type="application/json").json()
        saved = self.write(entry, "select 2 from dual")
        self.assertEqual(saved.status_code, 200, saved.content)
        copied = self.client.post(reverse("drive:transfer"), {
            "operation": "copy", "ids": [entry["id"]], "parent": None,
        }, content_type="application/json")
        self.assertEqual(copied.status_code, 201, copied.content)
        copy = copied.json()["entries"][0]
        versions = self.history(copy).json()["versions"]
        self.assertEqual([version["number"] for version in versions], [1])
        detail = self.client.get(reverse("drive:version", args=[copy["id"], versions[0]["id"]]))
        self.assertEqual(detail.json()["content"], "select 2 from dual")
        original = self.history(entry).json()["versions"][0]
        self.assertEqual(self.client.get(reverse("drive:version", args=[copy["id"], original["id"]])).status_code, 404)
