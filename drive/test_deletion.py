from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from organization.models import Section

from .models import Entry, StorageQuota
from .services import blob_path


class DriveDeletionTests(TestCase):
    endpoint = "/drive/api/delete/"

    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=Path(storage.name), DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        users = get_user_model()
        self.owner = users.objects.create_user("deletion-owner")
        self.reviewer = users.objects.create_user("deletion-reviewer")
        self.admin = users.objects.create_user("deletion-admin", is_superuser=True)
        self.client.force_login(self.owner)

    def create(self, name, kind="folder", **fields):
        if kind == "sql":
            fields["content"] = "SELECT 1"
        response = self.client.post(
            reverse("drive:entries"), {"name": name, "kind": kind, **fields}, content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return Entry.objects.get(pk=response.json()["id"])

    def share(self, entry, permissions):
        response = self.client.post(
            reverse("drive:shares", args=[entry.pk]),
            {"username": self.reviewer.username, "permissions": permissions},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)

    def remove(self, *items):
        return self.client.post(
            self.endpoint, {"ids": [str(entry.pk) for entry in items]}, content_type="application/json",
        )

    def test_deletes_nested_roots_once_and_removes_blobs_only_on_commit(self):
        folder = self.create("Folder")
        child = self.create("child.sql", "sql", parent=str(folder.pk))
        sibling = self.create("sibling.sql", "sql")
        kept = self.create("keep.sql", "sql")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.remove(child, folder, child, sibling)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json(), {"deleted": 2})
            self.assertEqual(list(Entry.objects.values_list("pk", flat=True)), [kept.pk])
            self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, kept.size)
            self.assertTrue(blob_path(child.blob_id).exists())
            self.assertTrue(blob_path(sibling.blob_id).exists())
        self.assertFalse(blob_path(child.blob_id).exists())
        self.assertFalse(blob_path(sibling.blob_id).exists())
        self.assertTrue(blob_path(kept.blob_id).exists())

    def test_admin_can_delete_items_from_two_owners_and_restores_each_quota(self):
        first = self.create("owner.sql", "sql")
        self.client.force_login(self.reviewer)
        second = self.create("reviewer.sql", "sql")
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.remove(first, second)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["deleted"], 2)
        self.assertFalse(Entry.objects.exists())
        self.assertEqual(list(StorageQuota.objects.order_by("owner_id").values_list("used_bytes", flat=True)), [0, 0])
        self.assertFalse(blob_path(first.blob_id).exists())
        self.assertFalse(blob_path(second.blob_id).exists())

    def test_permission_failure_rolls_back_the_entire_selection(self):
        removable = self.create("allowed.sql", "sql")
        protected = self.create("protected.sql", "sql")
        self.share(removable, ["view", "delete"])
        self.share(protected, ["view"])
        self.client.force_login(self.reviewer)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            response = self.remove(removable, protected)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertFalse(callbacks)
        self.assertEqual(Entry.objects.count(), 2)
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, removable.size + protected.size)
        self.assertTrue(blob_path(removable.blob_id).exists())

    def test_folder_delete_checks_every_descendant_under_current_policy(self):
        self.client.force_login(self.admin)
        folder = self.create("Shared root")
        protected = self.create("private-bi.sql", "sql", section=Section.BI)
        move = self.client.patch(
            reverse("drive:item", args=[protected.pk]), {"parent": str(folder.pk)}, content_type="application/json",
        )
        self.assertEqual(move.status_code, 200, move.content)
        self.share(folder, ["view", "delete"])
        self.client.force_login(self.reviewer)
        removable = self.create("allowed.sql", "sql")
        response = self.remove(removable, folder)
        self.assertEqual(response.status_code, 404, response.content)
        self.assertEqual(Entry.objects.count(), 3)
        self.assertTrue(blob_path(protected.blob_id).exists())

    def test_deleted_item_missing_on_retry_does_not_remove_other_items(self):
        deleted = self.create("deleted.sql", "sql")
        kept = self.create("kept.sql", "sql")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(reverse("drive:item", args=[deleted.pk]))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {"deleted": True})
        response = self.remove(kept, deleted)
        self.assertEqual(response.status_code, 404, response.content)
        self.assertTrue(Entry.objects.filter(pk=kept.pk).exists())
        self.assertTrue(blob_path(kept.blob_id).exists())

    def test_delete_requires_session_csrf_and_bounded_id_list(self):
        entry = self.create("keep.sql", "sql")
        request = {"ids": [str(entry.pk)]}
        self.assertEqual(Client().post(self.endpoint, request, content_type="application/json").status_code, 401)
        enforced = Client(enforce_csrf_checks=True)
        enforced.force_login(self.owner)
        self.assertEqual(enforced.post(self.endpoint, request, content_type="application/json").status_code, 403)
        for ids in ([], str(entry.pk), [str(uuid4())] * 257):
            with self.subTest(ids_length=len(ids)):
                response = self.client.post(self.endpoint, {"ids": ids}, content_type="application/json")
                self.assertEqual(response.status_code, 400, response.content)
        self.assertTrue(Entry.objects.filter(pk=entry.pk).exists())
