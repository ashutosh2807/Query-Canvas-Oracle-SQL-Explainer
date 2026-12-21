import io
import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from organization.models import Role, Section, SectionAssignment

from .models import Entry, Share, StorageQuota


class DriveTests(TestCase):
    def setUp(self):
        private_files = TemporaryDirectory()
        self.addCleanup(private_files.cleanup)
        self.storage = Path(private_files.name)
        setting = override_settings(
            DRIVE_STORAGE_ROOT=self.storage, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
            DRIVE_DEFAULT_QUOTA_BYTES=1024 ** 2,
        )
        setting.enable()
        self.addCleanup(setting.disable)
        users = get_user_model()
        self.owner = users.objects.create_user("owner")
        self.recipient = users.objects.create_user("reviewer")
        self.other = users.objects.create_user("other")
        self.admin = users.objects.create_user("scopeadmin")
        self.superadmin = users.objects.create_user("super", is_superuser=True)
        self.client.force_login(self.owner)

    def path(self, action="entries", entry=None, share=None):
        args = [] if entry is None else [entry]
        if share:
            args.append(share)
        return reverse(f"drive:{action}", args=args)

    def post(self, action, payload, entry=None):
        return self.client.post(self.path(action, entry), payload, content_type="application/json")

    def create(self, name, kind="folder", **fields):
        result = self.post("entries", {"name": name, "kind": kind, **fields})
        self.assertEqual(result.status_code, 201, result.content)
        return result.json()["id"]

    def read_file(self, entry):
        response = self.client.get(self.path("download", entry))
        self.assertEqual(response.status_code, 200, response.content if not response.streaming else "")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        return b"".join(response.streaming_content)

    def share(self, entry, username, permissions, **fields):
        return self.post("shares", {"username": username, "permissions": permissions, **fields}, entry)

    def test_signin_and_csrf_are_required(self):
        guest = Client()
        self.assertEqual(guest.get(self.path()).status_code, 401)
        self.assertEqual(guest.get(reverse("drive:index")).status_code, 302)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        response = csrf_client.post(self.path(), {"name": "New", "kind": "folder"}, content_type="application/json")
        self.assertEqual(response.status_code, 403)

    def test_folder_sql_and_diagram_round_trip(self):
        parent = self.create("Queries")
        sql = self.create("Revenue.sql", "sql", parent=parent, content="SELECT 1", dialect="postgres")
        diagram = self.create("Model.json", "diagram", parent=parent, content={"nodes": [], "edges": []})
        folder = self.client.get(self.path(), {"folder": parent, "kind": "sql"}).json()
        self.assertEqual([entry["id"] for entry in folder["entries"]], [sql])
        self.assertEqual(folder["breadcrumbs"], [{"id": parent, "name": "Queries"}])
        self.assertEqual(self.client.get(self.path("text", sql)).json()["dialect"], "postgres")
        self.assertEqual(json.loads(self.read_file(diagram)), {"nodes": [], "edges": []})
        edited = self.client.patch(
            self.path("item", sql), {"content": "SELECT 12", "dialect": "oracle"}, content_type="application/json",
        )
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(self.read_file(sql), b"SELECT 12")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.path("text", sql)).status_code, 404)
        self.assertEqual(self.client.get(self.path("download", sql)).status_code, 404)

    def test_nested_folder_duplicates_and_cycles(self):
        first = self.create("Folder")
        second = self.create("Nested", parent=first)
        duplicate = self.post("entries", {"name": "folder", "kind": "folder"})
        self.assertEqual(duplicate.status_code, 409)
        invalid_name = self.post("entries", {"name": "../Escape", "kind": "folder"})
        self.assertEqual(invalid_name.status_code, 400)
        cycle = self.client.patch(self.path("item", first), {"parent": second}, content_type="application/json")
        self.assertEqual(cycle.status_code, 400)
        renamed = self.client.patch(self.path("item", second), {"parent": None, "name": "Renamed"}, content_type="application/json")
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["parent"], None)
        self.assertEqual(renamed.json()["name"], "Renamed")

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_upload_quota_rolls_back_batch_and_delete_frees_storage(self, _scan, _scanner):
        StorageQuota.objects.create(owner=self.owner, limit_bytes=15)
        folder = self.create("Files")
        first = self.client.post(self.path("upload"), {
            "parent": folder,
            "files": [SimpleUploadedFile("data.csv", b"one,two"), SimpleUploadedFile("calc.sql", b"SELECT 1")],
        })
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(first.json()["entries"][1]["kind"], "sql")
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, 15)
        over = self.client.post(self.path("upload"), {"parent": folder, "files": SimpleUploadedFile("next.csv", b"1")})
        self.assertEqual(over.status_code, 413)
        self.assertEqual(len(list(self.storage.iterdir())), 2)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(self.path("item", folder)).status_code, 200)
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, 0)
        self.assertFalse(list(self.storage.iterdir()))

    def test_shared_folder_inherits_and_can_be_zipped_as_attachment(self):
        hidden = self.create("Private root")
        folder = self.create("Shared folder", parent=hidden)
        document = self.create("summary.sql", "sql", parent=folder, content="SELECT 1")
        team = Group.objects.create(name="BI Readers")
        team.user_set.add(self.recipient)
        granted = self.post("shares", {"group": team.name, "permissions": ["view", "download"]}, folder)
        self.assertEqual(granted.status_code, 201, granted.content)
        self.client.force_login(self.recipient)
        root = self.client.get(self.path()).json()
        self.assertEqual([entry["id"] for entry in root["entries"]], [folder])
        opened = self.client.get(self.path(), {"folder": folder}).json()
        self.assertEqual(opened["breadcrumbs"], [{"id": folder, "name": "Shared folder"}])
        self.assertEqual([entry["id"] for entry in opened["entries"]], [document])
        response = self.client.post(self.path("archive"), {"ids": [folder, document]})
        self.assertEqual(response.status_code, 200)
        with ZipFile(io.BytesIO(b"".join(response.streaming_content))) as archive:
            self.assertEqual(archive.namelist(), ["Shared folder/", "Shared folder/summary.sql"])
            self.assertEqual(archive.read("Shared folder/summary.sql"), b"SELECT 1")
        self.assertEqual(self.client.get(self.path("item", hidden)).status_code, 404)
        team.user_set.remove(self.recipient)
        self.assertEqual(self.client.get(self.path("download", document)).status_code, 404)

    def test_zip_keeps_file_extensions_when_selected_names_match(self):
        first = self.create("Report.sql", "sql", content="SELECT 1")
        self.client.force_login(self.other)
        second = self.create("Report.sql", "sql", content="SELECT 2")
        shared = self.share(second, self.owner.username, ["view", "download"])
        self.assertEqual(shared.status_code, 201)
        self.client.force_login(self.owner)

        response = self.post("archive", {"ids": [first, second]})
        self.assertEqual(response.status_code, 200)
        with ZipFile(io.BytesIO(b"".join(response.streaming_content))) as archive:
            self.assertEqual(archive.namelist(), ["Report.sql", "Report (2).sql"])
            self.assertEqual(archive.read("Report.sql"), b"SELECT 1")
            self.assertEqual(archive.read("Report (2).sql"), b"SELECT 2")

    def test_temporary_grants_only_delegate_narrower_rights_and_revoke_chain(self):
        item = self.create("Report.sql", "sql", content="SELECT 1")
        deadline = timezone.now() + timedelta(hours=1)
        direct = self.share(item, "reviewer", ["view", "download", "delegate"], expires_at=deadline.isoformat())
        self.assertEqual(direct.status_code, 201)
        self.client.force_login(self.recipient)
        impossible = self.share(item, "other", ["edit"])
        self.assertEqual(impossible.status_code, 403)
        lateral = self.share(item, "other", ["view", "download", "delegate"])
        self.assertEqual(lateral.status_code, 403)
        extended = self.share(item, "other", ["view"], expires_at=(deadline + timedelta(minutes=1)).isoformat())
        self.assertEqual(extended.status_code, 403)
        child = self.share(item, "other", ["view"])
        self.assertEqual(child.status_code, 201)
        self.assertEqual(child.json()["expires_at"], deadline.isoformat())
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.path("text", item)).status_code, 200)
        self.assertEqual(self.client.get(self.path("download", item)).status_code, 403)
        denied_archive = self.post("archive", {"ids": [item]})
        self.assertEqual(denied_archive.status_code, 403)
        self.client.force_login(self.owner)
        grant_id = direct.json()["id"]
        Share.objects.filter(pk=grant_id).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.path("text", item)).status_code, 404)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.delete(self.path("revoke_share", item, grant_id)).status_code, 200)
        self.assertFalse(Share.objects.filter(pk=child.json()["id"]).exists())

    def test_scoped_admin_and_expiring_owner_are_distinct(self):
        assigned_until = timezone.now() + timedelta(hours=1)
        owner_assignment = SectionAssignment.objects.create(
            user=self.owner, role=Role.MEMBER, section=Section.BI, expires_at=assigned_until, issued_by=self.superadmin,
        )
        admin_assignment = SectionAssignment.objects.create(
            user=self.admin, role=Role.ADMIN, section=Section.BI, expires_at=assigned_until, issued_by=self.superadmin,
        )
        private_query = self.create("Only query.sql", "sql", content="SELECT 1")
        report = self.create("Report.sql", "sql", section=Section.BI, content="SELECT 2")
        owner_grant = self.share(report, "reviewer", ["view"])
        self.assertEqual(owner_grant.status_code, 201)
        self.assertEqual(owner_grant.json()["expires_at"], assigned_until.isoformat())
        self.client.force_login(self.admin)
        self.assertEqual(self.read_file(report), b"SELECT 2")
        self.assertEqual(self.client.get(self.path("download", private_query)).status_code, 404)
        scoped = self.share(report, "other", ["view"])
        self.assertEqual(scoped.status_code, 201)
        self.assertEqual(scoped.json()["expires_at"], assigned_until.isoformat())
        admin_assignment.delete()
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.path("text", report)).status_code, 404)
        owner_assignment.delete()
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.path("text", report)).status_code, 404)
        self.client.force_login(self.recipient)
        self.assertEqual(self.client.get(self.path("text", report)).status_code, 404)
        self.client.force_login(self.superadmin)
        self.assertEqual(self.read_file(report), b"SELECT 2")
        self.assertTrue(Entry.objects.filter(pk=report).exists())

    def test_bi_steward_can_manage_data_without_general_admin_permissions(self):
        SectionAssignment.objects.create(
            user=self.owner, section=Section.BI, role=Role.MEMBER, issued_by=self.superadmin,
        )
        SectionAssignment.objects.create(
            user=self.recipient, section=Section.BI, role=Role.STEWARD, issued_by=self.superadmin,
        )
        folder = self.create("Report data", section=Section.BI)
        report = self.create("Report.sql", "sql", parent=folder, content="SELECT 2")
        self.client.force_login(self.recipient)
        root = self.client.get(self.path(), {"section": Section.BI}).json()
        self.assertEqual([row["id"] for row in root["entries"]], [folder])
        self.assertEqual(self.read_file(report), b"SELECT 2")
        edited = self.client.patch(self.path("item", report), {"content": "SELECT 3"}, content_type="application/json")
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(self.read_file(report), b"SELECT 3")
        self.assertEqual(self.client.delete(self.path("item", report)).status_code, 403)
        self.assertEqual(self.share(report, "other", ["view"]).status_code, 403)
        moved = self.client.patch(self.path("item", report), {"parent": None}, content_type="application/json")
        self.assertEqual(moved.status_code, 403)
