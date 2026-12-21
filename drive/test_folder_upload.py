import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import DRIVE_SECTION, Entry, Kind, StorageQuota
from .services import MAX_DEPTH


class FolderUploadTests(TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory())
        self.root = Path(temporary)
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=self.root, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        self.owner = get_user_model().objects.create_user("folder-owner")
        self.client.force_login(self.owner)

    def upload(self, files=(), paths=(), folders=(), parent=None):
        fields = {"files": list(files), "paths": json.dumps(paths), "folders": json.dumps(folders)}
        if parent:
            fields["parent"] = str(parent.pk)
        return self.client.post(reverse("drive:upload"), fields)

    def assert_empty(self):
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(StorageQuota.objects.filter(used_bytes__gt=0).exists())
        self.assertFalse(list(self.root.iterdir()))

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_upload_preserves_subfolders_types_and_empty_directories(self, scan, _scanner):
        response = self.upload(
            [SimpleUploadedFile("run.sql", b"SELECT 1"), SimpleUploadedFile("run.sql", b"SELECT 2")],
            ["Project/First/run.sql", "Project/Second/run.sql"],
            ["Project/First/Empty", "Spare"],
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual([entry["name"] for entry in response.json()["entries"]], ["Project", "Spare"])
        project = Entry.objects.get(name="Project", kind=Kind.FOLDER)
        first = Entry.objects.get(name="First", parent=project, kind=Kind.FOLDER)
        second = Entry.objects.get(name="Second", parent=project, kind=Kind.FOLDER)
        empty = Entry.objects.get(name="Empty", parent=first, kind=Kind.FOLDER)
        spare = Entry.objects.get(name="Spare", parent=None, kind=Kind.FOLDER)
        self.assertEqual(response.json()["folders"], {
            "Project": str(project.pk),
            "Project/First": str(first.pk),
            "Project/First/Empty": str(empty.pk),
            "Project/Second": str(second.pk),
            "Spare": str(spare.pk),
        })
        self.assertTrue(Entry.objects.filter(name="run.sql", kind=Kind.SQL, parent=first).exists())
        self.assertTrue(Entry.objects.filter(name="run.sql", kind=Kind.SQL, parent=second).exists())
        self.assertEqual(scan.call_count, 2)
        self.assertEqual(StorageQuota.objects.get(owner=self.owner).used_bytes, 16)

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_folder_ids_are_relative_to_destination_and_usable_for_later_uploads(self, scan, _scanner):
        parent = Entry.objects.create(
            owner=self.owner, section=DRIVE_SECTION, kind=Kind.FOLDER, name="Destination", name_key="destination",
        )
        created = self.upload(folders=[" Cafe\u0301 / SubFolder "], parent=parent)
        self.assertEqual(created.status_code, 201, created.content)
        folder_ids = created.json()["folders"]
        self.assertEqual(set(folder_ids), {"Café", "Café/SubFolder"})
        folder = Entry.objects.get(pk=folder_ids["Café/SubFolder"])
        self.assertEqual(folder.parent.parent_id, parent.pk)

        uploaded = self.client.post(reverse("drive:upload"), {
            "parent": folder_ids["Café/SubFolder"],
            "files": SimpleUploadedFile("notes.txt", b"Notes from the next batch"),
        })
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        self.assertNotIn("folders", uploaded.json())
        self.assertEqual(Entry.objects.get(name="notes.txt").parent_id, folder.pk)
        scan.assert_called_once()

    @patch("drive.views.upload_scanner")
    def test_empty_tree_does_not_require_antivirus(self, scanner):
        response = self.upload(folders=["Project/Empty"])
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(Entry.objects.filter(name="Empty", parent__name="Project", kind=Kind.FOLDER).exists())
        scanner.assert_not_called()

    @patch("drive.views.upload_scanner")
    def test_bad_paths_and_colliding_names_are_rejected_before_scanning(self, scanner):
        cases = [
            (["Project/../report.txt"], [], 400),
            (["/Project/report.txt"], [], 400),
            (["Project/wrong.txt"], [], 400),
            (["Project/report.txt"], ["Project/REPORT.TXT"], 409),
            (["Project/report.txt"], ["project/Empty"], 409),
        ]
        for paths, folders, status in cases:
            with self.subTest(paths=paths, folders=folders):
                response = self.upload([SimpleUploadedFile("report.txt", b"text")], paths, folders)
                self.assertEqual(response.status_code, status, response.content)
                self.assert_empty()
        scanner.assert_not_called()

    @patch("drive.views.upload_scanner", return_value=("defender", "scanner"))
    @patch("drive.upload_checks.scan_upload")
    def test_invalid_file_or_quota_failure_rolls_back_entire_tree(self, scan, _scanner):
        response = self.upload(
            [SimpleUploadedFile("good.sql", b"SELECT 1"), SimpleUploadedFile("bad.png", b"plain text")],
            ["Project/One/good.sql", "Project/Two/bad.png"],
            ["Project/Empty"],
        )
        self.assertEqual(response.status_code, 415, response.content)
        self.assertTrue(scan.called)
        self.assert_empty()

        StorageQuota.objects.create(owner=self.owner, limit_bytes=10)
        response = self.upload(
            [SimpleUploadedFile("one.sql", b"SELECT 1"), SimpleUploadedFile("two.sql", b"SELECT 2")],
            ["Project/One/one.sql", "Project/Two/two.sql"],
        )
        self.assertEqual(response.status_code, 413, response.content)
        self.assert_empty()

    def test_destination_collision_and_depth_limit_are_atomic(self):
        parent = Entry.objects.create(
            owner=self.owner, section=DRIVE_SECTION, kind=Kind.FOLDER, name="Existing", name_key="existing",
        )
        response = self.upload(folders=["Existing/Empty", "Other"])
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(Entry.objects.count(), 1)

        response = self.upload(folders=["/".join(["Nested"] * MAX_DEPTH)], parent=parent)
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(Entry.objects.count(), 1)

    def test_a_different_owners_destination_requires_edit_authority(self):
        other = get_user_model().objects.create_user("folder-recipient")
        parent = Entry.objects.create(
            owner=self.owner, section=DRIVE_SECTION, kind=Kind.FOLDER, name="Private", name_key="private",
        )
        self.client.force_login(other)
        response = self.upload(folders=["Project/Empty"], parent=parent)
        self.assertEqual(response.status_code, 404, response.content)
        self.assertEqual(Entry.objects.count(), 1)
