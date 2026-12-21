from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from organization.models import Role, Section, SectionAssignment

from .models import DRIVE_SECTION, Entry, StorageQuota
from .recovery import recovery_path
from .services import copy_blob


class UnifiedDriveTests(TestCase):
    def setUp(self):
        self.storage = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=self.storage, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        users = get_user_model().objects
        self.owner = users.create_user("owner")
        self.reader = users.create_user("reader")
        self.manager = users.create_user("manager")
        self.admin = users.create_user("admin", is_superuser=True)
        self.client.force_login(self.owner)

    def api(self, action, entry=None):
        return reverse(f"drive:{action}", args=[entry] if entry else [])

    def post(self, action, payload, entry=None):
        return self.client.post(self.api(action, entry), payload, content_type="application/json")

    def create(self, name, kind="folder", **properties):
        response = self.post("entries", {"name": name, "kind": kind, **properties})
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["id"]

    def transfer(self, operation, selected, parent=None):
        return self.post("transfer", {"ids": selected, "operation": operation, "parent": parent})

    def rows(self, **query):
        response = self.client.get(self.api("entries"), query)
        self.assertEqual(response.status_code, 200, response.content)
        return {row["id"]: row for row in response.json()["entries"]}

    def assign(self, user, role, section):
        return SectionAssignment.objects.create(user=user, section=section, role=role, issued_by=self.admin)

    def share(self, entry, user, permissions):
        response = self.post("shares", {"username": user.username, "permissions": permissions}, entry)
        self.assertEqual(response.status_code, 201, response.content)

    def test_single_root_lists_legacy_files_and_new_entries_without_application_locations(self):
        query = self.create("Query files", section=Section.QUERY)
        designer = self.create("Designer files", section=Section.DESIGNER)
        neutral = self.create("My files")
        sql = self.create("Linked query.sql", "sql", section=Section.QUERY, parent=designer, content="SELECT 1")
        self.assertEqual(set(self.rows()), {query, designer, neutral})
        self.assertEqual(self.rows()[neutral]["section"], DRIVE_SECTION)
        self.assertEqual(set(self.rows(folder=designer, kind="sql")), {sql})
        self.assertEqual(self.post("entries", {"name": "query files", "kind": "folder"}).status_code, 409)
        self.client.force_login(self.admin)
        self.assertEqual(set(self.rows()), {query, designer, neutral})

    def test_copy_nested_items_and_preserve_original_blob_after_copy_is_edited(self):
        folder = self.create("Team")
        nested = self.create("Archive", parent=folder)
        sql = self.create("Metrics.sql", "sql", parent=nested, content="SELECT 1", dialect="postgres")
        response = self.transfer("copy", [folder, nested, sql, sql])
        self.assertEqual(response.status_code, 201, response.content)
        copied_folder, = response.json()["entries"]
        self.assertEqual(copied_folder["name"], "Team - copy")
        copied_nested, = self.rows(folder=copied_folder["id"]).values()
        copied_sql, = self.rows(folder=copied_nested["id"]).values()
        self.assertEqual(copied_sql["dialect"], "postgres")
        self.assertNotEqual(Entry.objects.get(pk=sql).blob_id, Entry.objects.get(pk=copied_sql["id"]).blob_id)
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, 16)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(self.api("item", copied_sql["id"]), {"content": "SELECT 2"},
                                         content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.client.get(self.api("text", sql)).json()["content"], "SELECT 1")
        self.assertEqual(self.client.get(self.api("text", copied_sql["id"])).json()["content"], "SELECT 2")
        self.assertEqual(self.transfer("copy", [sql], nested).json()["entries"][0]["name"], "Metrics - copy.sql")

    def test_historical_roots_with_same_name_are_preserved_and_copies_are_distinct(self):
        first = self.create("Documents", section=Section.QUERY)
        legacy = Entry.objects.create(owner=self.owner, section=Section.DESIGNER, kind="folder",
                                      name="Documents", name_key="documents")
        self.assertEqual(set(self.rows()), {first, str(legacy.pk)})
        result = self.transfer("copy", [first, str(legacy.pk)])
        self.assertEqual(result.status_code, 201, result.content)
        self.assertEqual([item["name"] for item in result.json()["entries"]],
                         ["Documents - copy", "Documents - copy (2)"])
        result = self.transfer("copy", [first], str(legacy.pk))
        self.assertEqual(result.status_code, 201, result.content)
        self.assertEqual([item["name"] for item in self.rows(parent=str(legacy.pk)).values()], ["Documents"])

    def test_move_batch_validates_cycles_duplicates_and_parent_child_selections(self):
        source = self.create("Source", section=Section.DESIGNER)
        destination = self.create("Destination")
        folder = self.create("Folder", parent=source)
        nested = self.create("Nested", parent=folder)
        file = self.create("Query.sql", "sql", parent=source, content="SELECT 1")
        self.create("query.sql", "sql", parent=destination, content="SELECT 2")
        self.assertEqual(self.transfer("move", [folder, file], nested).status_code, 400)
        self.assertEqual(self.transfer("move", [folder, file], destination).status_code, 409)
        self.assertEqual(set(self.rows(folder=source)), {folder, file})
        response = self.transfer("move", [folder, nested], destination)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([entry["id"] for entry in response.json()["entries"]], [folder])
        self.assertEqual(set(self.rows(folder=folder)), {nested})
        self.assertEqual(self.rows(folder=destination)[folder]["section"], Section.DESIGNER)

    def test_cross_scope_moves_do_not_extend_protected_legacy_access(self):
        self.assign(self.owner, Role.MEMBER, Section.BI)
        self.assign(self.manager, Role.ADMIN, Section.BI)
        folder = self.create("Generic folder")
        report = self.create("Restricted.sql", "sql", section=Section.BI, content="SELECT 1")
        self.share(folder, self.reader, ["view", "download"])
        self.assertEqual(self.transfer("move", [report], folder).status_code, 200)
        self.client.force_login(self.reader)
        self.assertEqual(self.rows(folder=folder), {})
        self.assertEqual(self.client.get(self.api("item", report)).status_code, 404)
        self.client.force_login(self.manager)
        self.assertEqual(set(self.rows()), {report})
        self.assertEqual(self.client.get(self.api("item", folder)).status_code, 404)
        self.client.force_login(self.owner)
        SectionAssignment.objects.filter(user=self.owner, section=Section.BI).delete()
        self.assertEqual(self.client.delete(self.api("item", folder)).status_code, 404)
        self.assertEqual(self.transfer("move", [folder]).status_code, 404)
        self.assertTrue(Entry.objects.filter(pk=report, parent=folder).exists())

    def test_copy_checks_download_access_for_all_descendants_and_charges_destination(self):
        folder = self.create("Shared")
        private_bi = self.assign(self.owner, Role.MEMBER, Section.BI)
        report = self.create("Restricted.sql", "sql", section=private_bi.section, content="SELECT 1")
        self.assertEqual(self.transfer("move", [report], folder).status_code, 200)
        sql = self.create("Shared.sql", "sql", parent=folder, content="SELECT 2")
        self.share(folder, self.reader, ["view", "download"])
        self.client.force_login(self.reader)
        self.assertEqual(self.transfer("copy", [folder]).status_code, 404)
        self.assertEqual(self.transfer("move", [sql]).status_code, 403)
        StorageQuota.objects.create(owner=self.reader, limit_bytes=7)
        self.assertEqual(self.transfer("copy", [sql]).status_code, 413)
        self.assertEqual(self.rows().keys(), {folder})
        StorageQuota.objects.filter(owner=self.reader).update(limit_bytes=8)
        response = self.transfer("copy", [sql])
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["entries"][0]["owner"], self.reader.username)
        self.assertEqual(StorageQuota.objects.get(owner=self.reader).used_bytes, 8)

    def test_copy_cleans_up_all_created_files_when_a_source_blob_is_missing(self):
        first = self.create("First.sql", "sql", content="SELECT 1")
        second = self.create("Second.sql", "sql", content="SELECT 2")
        blob_id = Entry.objects.get(pk=second).blob_id
        recovery_path(blob_id).unlink()
        (self.storage / blob_id.hex).unlink()
        remaining_blobs = set(self.storage.iterdir())
        response = self.transfer("copy", [first, second])
        self.assertEqual(response.status_code, 404, response.content)
        self.assertEqual(set(self.storage.iterdir()), remaining_blobs)
        self.assertEqual(set(self.rows()), {first, second})
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, 16)

    def test_copy_rechecks_sources_after_staging_and_discards_staged_files(self):
        sql = self.create("Metrics.sql", "sql", content="SELECT 1")
        remaining_blobs = set(self.storage.iterdir())

        def rename_during_copy(entry, **kwargs):
            blob = copy_blob(entry, **kwargs)
            Entry.objects.filter(pk=entry.pk).update(name="Updated.sql", name_key="updated.sql")
            return blob

        with patch("drive.services.copy_blob", side_effect=rename_during_copy):
            response = self.transfer("copy", [sql])

        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual([row["name"] for row in self.rows().values()], ["Updated.sql"])
        self.assertEqual(set(self.storage.iterdir()), remaining_blobs)
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, 8)


class ConcurrentCopyTests(TransactionTestCase):
    def test_cancel_can_commit_while_copy_stages_its_blob(self):
        storage = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=storage, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        owner = get_user_model().objects.create_user("copy-owner")
        self.client.force_login(owner)
        copied_from = self.client.post(
            reverse("drive:entries"), {"name": "Input.sql", "kind": "sql", "content": "SELECT 1"},
            content_type="application/json",
        )
        self.assertEqual(copied_from.status_code, 201, copied_from.content)
        item = copied_from.json()["id"]
        token = uuid4()
        initial_blobs = set(storage.iterdir())
        copy_staged = Event()
        finish_copy = Event()
        worker_client = Client()
        worker_client.force_login(owner)

        def pause_after_staging(entry, **kwargs):
            blob = copy_blob(entry, **kwargs)
            copy_staged.set()
            if not finish_copy.wait(timeout=10):
                raise RuntimeError("Test did not release the staged copy")
            return blob

        def copy_in_worker():
            try:
                return worker_client.post(
                    reverse("drive:transfer"), {"operation": "copy", "ids": [item], "parent": None},
                    content_type="application/json", HTTP_X_DRIVE_TRANSFER=str(token),
                )
            finally:
                connections.close_all()

        with patch("drive.services.copy_blob", side_effect=pause_after_staging), ThreadPoolExecutor() as workers:
            copy = workers.submit(copy_in_worker)
            try:
                self.assertTrue(copy_staged.wait(timeout=10), "Copy did not stage its file")
                cancel = self.client.post(reverse("drive:cancel_transfer", args=[token]))
                self.assertEqual(cancel.status_code, 200, cancel.content)
                self.assertEqual(cancel.json(), {"state": "cancelled"})
            finally:
                finish_copy.set()
            copy_response = copy.result(timeout=10)

        self.assertEqual(copy_response.status_code, 409, copy_response.content)
        self.assertEqual(copy_response.json()["code"], "transfer_cancelled")
        self.assertEqual(list(Entry.objects.values_list("name", flat=True)), ["Input.sql"])
        self.assertEqual(StorageQuota.objects.get(owner=owner).used_bytes, 8)
        self.assertEqual(set(storage.iterdir()), initial_blobs)
