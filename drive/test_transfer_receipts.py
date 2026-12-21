import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .models import Entry, StorageQuota, TransferReceipt


class TransferReceiptTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=self.root, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        self.owner = get_user_model().objects.create_user("transfer-owner")
        self.client.force_login(self.owner)
        self.token = uuid.uuid4()

    @property
    def status_url(self):
        return reverse("drive:transfer_status", args=[self.token])

    @property
    def cancel_url(self):
        return reverse("drive:cancel_transfer", args=[self.token])

    def upload(self):
        return self.client.post(reverse("drive:upload"), {
            "files": SimpleUploadedFile("notes.txt", b"Test transfer content"),
            "paths": json.dumps(["Project/Documents/notes.txt"]),
        }, HTTP_X_DRIVE_TRANSFER=self.token.hex)

    def copy(self, source):
        return self.client.post(reverse("drive:transfer"), {
            "operation": "copy", "ids": [source], "parent": None,
        }, content_type="application/json", HTTP_X_DRIVE_TRANSFER=self.token.hex)

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_replayed_upload_returns_same_entries_and_folder_map(self, scan, scanner):
        self.assertEqual(self.client.get(self.status_url).json(), {"state": "pending"})
        result = self.upload()
        self.assertEqual(result.status_code, 201, result.content)
        replay = self.upload()
        self.assertEqual(replay.status_code, 201, replay.content)
        self.assertEqual(result.json(), replay.json())
        self.assertEqual(Entry.objects.count(), 3)
        self.assertEqual(TransferReceipt.objects.count(), 1)
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, len(b"Test transfer content"))
        self.assertEqual(set(result.json()["folders"]), {"Project", "Project/Documents"})
        self.assertEqual(self.client.post(self.cancel_url).json(), {"state": "completed", "result": result.json()})
        self.assertEqual(self.client.get(self.status_url).json(), {"state": "completed", "result": result.json()})
        scan.assert_called_once()
        scanner.assert_called_once()

    def test_retry_after_copy_response_loss_does_not_duplicate_items(self):
        source = self.client.post(reverse("drive:entries"), {
            "kind": "sql", "name": "source.sql", "content": "SELECT 1",
        }, content_type="application/json")
        self.assertEqual(source.status_code, 201, source.content)
        source_id = source.json()["id"]
        result = self.copy(source_id)
        self.assertEqual(result.status_code, 201, result.content)
        replay = self.copy(source_id)
        self.assertEqual(replay.status_code, 201, replay.content)
        self.assertEqual(replay.json(), result.json())
        self.assertEqual(Entry.objects.count(), 2)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_cancelling_during_scan_prevents_publication_and_removes_staging(self, scan, _scanner):
        cancellation = Client()
        cancellation.force_login(self.owner)

        def stop_during_validation(*_args):
            self.assertEqual(cancellation.post(self.cancel_url).json(), {"state": "cancelled"})

        scan.side_effect = stop_during_validation
        result = self.upload()
        self.assertEqual(result.status_code, 409, result.content)
        self.assertEqual(result.json()["code"], "transfer_cancelled")
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(list(self.root.iterdir()))
        self.assertFalse(StorageQuota.objects.filter(used_bytes__gt=0).exists())

    @patch("drive.views.upload_scanner")
    def test_cancellation_is_scoped_to_the_account_and_prevents_staging(self, scanner):
        other = Client()
        other.force_login(get_user_model().objects.create_user("other-operator"))
        self.assertEqual(other.post(self.cancel_url).json(), {"state": "cancelled"})
        self.assertEqual(self.client.get(self.status_url).json(), {"state": "pending"})
        self.assertEqual(self.client.post(self.cancel_url).json(), {"state": "cancelled"})
        cancelled = self.upload()
        self.assertEqual(cancelled.status_code, 409)
        self.assertEqual(cancelled.json()["code"], "transfer_cancelled")
        scanner.assert_not_called()
        self.assertFalse(Entry.objects.exists())

    def test_receipt_cancellation_requires_csrf(self):
        checked = Client(enforce_csrf_checks=True)
        checked.force_login(self.owner)
        self.assertEqual(checked.post(self.cancel_url).status_code, 403)
        self.assertEqual(self.client.get(self.status_url).json(), {"state": "pending"})


class ConcurrentTransferReceiptTests(TransactionTestCase):
    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_two_upload_requests_for_one_token_publish_only_once(self, scan, _scanner):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=root, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        owner = get_user_model().objects.create_user("concurrent-transfer-owner")
        self.client.force_login(owner)
        other = Client()
        other.force_login(owner)
        token = uuid.uuid4()
        staged = Barrier(2, timeout=10)
        scan.side_effect = lambda *_args: staged.wait()

        def upload(client):
            return client.post(reverse("drive:upload"), {
                "files": SimpleUploadedFile("notes.txt", b"Concurrent transfer"),
            }, HTTP_X_DRIVE_TRANSFER=token.hex)

        def send(client):
            try:
                return upload(client)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            pending = [workers.submit(send, client) for client in (self.client, other)]
            responses = [future.result(timeout=15) for future in pending]
        completed = [response for response in responses if response.status_code == 201]
        self.assertTrue(completed, [response.content for response in responses])
        # A contending SQLite request can return a retryable lock conflict.
        # Once publication succeeds, every retry yields its stored response.
        for response in responses:
            if response.status_code == 409:
                self.assertIn("in progress", response.json()["error"])
            else:
                self.assertEqual(response.status_code, 201, response.content)
                self.assertEqual(response.json(), completed[0].json())
        self.assertEqual(upload(self.client).json(), completed[0].json())
        self.assertEqual(Entry.objects.count(), 1)
        self.assertEqual(len(list(root.iterdir())), 1)
        self.assertEqual(StorageQuota.objects.get(owner=owner).used_bytes, len(b"Concurrent transfer"))
