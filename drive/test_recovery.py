from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Entry, StorageQuota
from .recovery import recovery_path
from .services import blob_path, delete_entry, remove_unreferenced


class DriveRecoveryTests(TestCase):
    sql = "SELECT 1 FROM dual\r\n"

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=self.root / "primary",
            DRIVE_RECOVERY_ROOT=self.root / "recovery",
        ))
        self.owner = get_user_model().objects.create_user("recovery-owner")
        self.client.force_login(self.owner)

    def create(self, name="report.sql", content=sql):
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(reverse("drive:entries"), {
                "name": name, "kind": "sql", "content": content,
            }, content_type="application/json")
        self.assertEqual(result.status_code, 201, result.content)
        return Entry.objects.get(pk=result.json()["id"])

    def read(self, entry):
        return self.client.get(reverse("drive:text", args=[entry.pk]))

    def audit(self, *options):
        call_command("check_drive_storage", *options, stdout=StringIO(), stderr=StringIO())

    def files(self):
        return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def test_open_recovers_missing_file_without_an_edit_or_quota_change(self):
        entry = self.create()
        primary = blob_path(entry.blob_id)
        recovery = recovery_path(entry.blob_id)
        self.assertTrue(primary.is_relative_to(self.root / "primary"))
        self.assertTrue(recovery.is_relative_to(self.root / "recovery"))
        self.assertFalse(primary.samefile(recovery))
        primary.unlink()
        self.assertFalse(primary.exists())
        result = self.read(entry)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["content"], self.sql)
        self.assertEqual(primary.read_bytes(), self.sql.encode())
        self.assertTrue(recovery.is_file())
        self.assertEqual(entry.versions.count(), 1)
        self.assertEqual(Entry.objects.get(pk=entry.pk).updated_at, entry.updated_at)
        quota = StorageQuota.objects.get(owner=self.owner)
        self.assertEqual((quota.used_bytes, quota.history_used_bytes), (entry.size, 0))

    def test_unauthorized_read_does_not_trigger_recovery(self):
        entry = self.create()
        primary = blob_path(entry.blob_id)
        primary.unlink()
        self.client.force_login(get_user_model().objects.create_user("other-owner"))
        self.assertIn(self.read(entry).status_code, (403, 404))
        self.assertFalse(primary.exists())

    def test_unwritable_recovery_store_preserves_previous_content_and_quota(self):
        entry = self.create()
        before = self.files()
        with patch("drive.recovery.protect", side_effect=OSError("disk full")):
            response = self.client.patch(reverse("drive:item", args=[entry.pk]), {
                "expected_updated_at": entry.updated_at.isoformat(), "content": "SELECT 2 FROM dual",
            }, content_type="application/json")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "recovery_unavailable")
        self.assertEqual(self.files(), before)
        self.assertEqual(self.read(entry).json()["content"], self.sql)
        self.assertEqual(entry.versions.count(), 1)
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, entry.size)

    def test_publish_failure_releases_both_staged_copies(self):
        with patch("drive.services.os.replace", side_effect=OSError("publication failed")):
            response = self.client.post(reverse("drive:entries"), {
                "name": "new.sql", "kind": "sql", "content": self.sql,
            }, content_type="application/json")
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Entry.objects.filter(name="new.sql").exists())
        self.assertEqual(self.files(), {})

    def test_open_after_loss_of_entire_primary_directory(self):
        entry = self.create()
        path = blob_path(entry.blob_id)
        path.unlink()
        path.parent.rmdir()
        with self.assertRaises(CommandError):
            self.audit()
        self.assertFalse(path.parent.exists())
        self.assertEqual(self.read(entry).json()["content"], self.sql)
        self.audit()

    def test_uploaded_python_source_recovers_exact_bytes_on_preview(self):
        raw = b"\xef\xbb\xbfprint('hello')\r\n"
        with (
            patch("drive.views.upload_scanner", return_value=("defender", "scanner")),
            patch("drive.upload_checks.scan_upload"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            result = self.client.post(reverse("drive:upload"), {"files": SimpleUploadedFile("sample.py", raw)})
        self.assertEqual(result.status_code, 201, result.content)
        entry = Entry.objects.get(pk=result.json()["entries"][0]["id"])
        primary = blob_path(entry.blob_id)
        primary.unlink()
        preview = self.client.get(reverse("drive:preview", args=[entry.pk]))
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.json()["text"], raw.decode("utf-8-sig"))
        self.assertEqual(primary.read_bytes(), raw)

    def test_corrupt_recovery_is_never_served_or_published(self):
        entry = self.create()
        primary = blob_path(entry.blob_id)
        recovery = recovery_path(entry.blob_id)
        primary.unlink()
        data = bytearray(recovery.read_bytes())
        data[len(data) // 2] ^= 1
        recovery.write_bytes(data)
        result = self.read(entry)
        self.assertIn(result.status_code, (404, 409), result.content)
        self.assertEqual(result.json()["code"], "blob_missing")
        with self.assertRaises(CommandError):
            self.audit("--repair")
        self.assertFalse(primary.exists())
        self.assertEqual(recovery.read_bytes(), data)

    def test_copy_recovers_missing_source_and_protects_copy_independently(self):
        original = self.create()
        blob_path(original.blob_id).unlink()
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(reverse("drive:transfer"), {
                "ids": [str(original.pk)], "operation": "copy", "parent": None,
            }, content_type="application/json")
        self.assertEqual(result.status_code, 201, result.content)
        copy = Entry.objects.get(pk=result.json()["entries"][0]["id"])
        self.assertNotEqual(copy.blob_id, original.blob_id)
        self.assertEqual(blob_path(copy.blob_id).read_bytes(), self.sql.encode())
        with self.captureOnCommitCallbacks(execute=True):
            delete_entry(original)
        self.assertFalse(recovery_path(original.blob_id).exists())
        blob_path(copy.blob_id).unlink()
        self.assertEqual(self.read(copy).json()["content"], self.sql)

    def test_another_files_valid_copy_cannot_replace_missing_contents(self):
        first = self.create()
        second = self.create("other.sql", self.sql.replace("1", "2"))
        self.assertEqual(first.size, second.size)
        blob_path(first.blob_id).unlink()
        recovery_path(first.blob_id).write_bytes(recovery_path(second.blob_id).read_bytes())
        result = self.read(first)
        self.assertIn(result.status_code, (404, 409), result.content)
        self.assertEqual(result.json()["code"], "blob_missing")
        self.assertFalse(blob_path(first.blob_id).exists())

    def test_archived_sql_restores_independently_of_the_current_revision(self):
        entry = self.create()
        first = entry.versions.get()
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.patch(reverse("drive:item", args=[entry.pk]), {
                "expected_updated_at": entry.updated_at.isoformat(), "content": "SELECT 2 FROM dual",
            }, content_type="application/json")
        self.assertEqual(result.status_code, 200, result.content)
        entry.refresh_from_db()
        self.assertNotEqual(entry.blob_id, first.blob_id)
        remove_unreferenced([first.blob_id, entry.blob_id])
        self.audit()
        blob_path(first.blob_id).unlink()
        self.audit("--current-only")
        with self.assertRaises(CommandError):
            self.audit()
        self.assertFalse(blob_path(first.blob_id).exists())
        result = self.client.get(reverse("drive:version", args=[entry.pk, first.pk]))
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["content"], self.sql)
        self.assertEqual(blob_path(first.blob_id).read_bytes(), self.sql.encode())
        self.assertEqual(self.read(entry).json()["content"], "SELECT 2 FROM dual")
        self.assertEqual(entry.versions.count(), 2)
        with self.captureOnCommitCallbacks(execute=True):
            delete_entry(entry)
        for blob in (first.blob_id, entry.blob_id):
            self.assertFalse(blob_path(blob).exists())
            self.assertFalse(recovery_path(blob).exists())

    def test_rollback_keeps_both_copies_and_delete_purges_only_after_commit(self):
        entry = self.create()
        paths = (blob_path(entry.blob_id), recovery_path(entry.blob_id))
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                delete_entry(entry)
                transaction.set_rollback(True)
        self.assertTrue(Entry.objects.filter(pk=entry.pk).exists())
        self.assertTrue(all(path.is_file() for path in paths))
        with self.captureOnCommitCallbacks(execute=True):
            delete_entry(entry)
            self.assertTrue(all(path.is_file() for path in paths))
        self.assertFalse(any(path.exists() for path in paths))
        self.audit()

    @override_settings(DRIVE_HISTORY_MAX_VERSIONS=1)
    def test_pruning_removes_expired_version_from_both_stores_after_commit(self):
        entry = self.create()
        previous = (blob_path(entry.blob_id), recovery_path(entry.blob_id))
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.patch(reverse("drive:item", args=[entry.pk]), {
                "expected_updated_at": entry.updated_at.isoformat(), "content": "SELECT 2 FROM dual",
            }, content_type="application/json")
            self.assertEqual(result.status_code, 200, result.content)
            self.assertTrue(all(path.exists() for path in previous))
        self.assertFalse(any(path.exists() for path in previous))
        entry.refresh_from_db()
        self.assertEqual(entry.versions.count(), 1)
        self.assertTrue(recovery_path(entry.blob_id).is_file())
        self.audit()

    def test_rejected_create_after_staging_leaves_no_primary_or_recovery_orphan(self):
        self.create()
        original = self.files()
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(reverse("drive:entries"), {
                "name": "report.sql", "kind": "sql", "content": "SELECT 3 FROM dual",
            }, content_type="application/json")
        self.assertEqual(result.status_code, 409, result.content)
        self.assertEqual(self.files(), original)

    def test_protect_existing_then_audit_and_repair_multiple_missing_files(self):
        entries = [self.create(), self.create("other.sql", "SELECT 3 FROM dual"), self.create("empty.sql", "")]
        expected = {blob_path(entry.blob_id): blob_path(entry.blob_id).read_bytes() for entry in entries}
        for entry in entries:
            recovery_path(entry.blob_id).unlink()
        self.audit("--protect-existing")
        self.assertTrue(all(recovery_path(entry.blob_id).is_file() for entry in entries))
        self.audit()
        for path in expected:
            path.unlink()
        before = self.files()
        with self.assertRaises(CommandError):
            self.audit()
        self.assertEqual(self.files(), before)
        self.audit("--repair")
        for path, data in expected.items():
            self.assertEqual(path.read_bytes(), data)
        self.audit()

    def test_audit_detects_same_length_change_and_repair_never_overwrites_existing_file(self):
        entry = self.create()
        primary = blob_path(entry.blob_id)
        primary.write_bytes(self.sql.replace("1", "2").encode())
        self.assertEqual(primary.stat().st_size, entry.size)
        before = self.files()
        for options in ((), ("--repair",)):
            with self.subTest(options=options), self.assertRaises(CommandError):
                self.audit(*options)
            self.assertEqual(self.files(), before)
