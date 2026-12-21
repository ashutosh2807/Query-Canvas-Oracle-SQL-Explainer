from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from organization.access import issue_assignment
from organization.models import Role, Section


class WorkspaceTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.supervisor = users.create_user("sam")
        self.member = users.create_user("maya")
        self.other = users.create_user("nora")
        self.admin = users.create_user("section-admin")
        self.root = users.create_superuser("workspace-admin")
        issue_assignment(self.root, section=Section.FLOW, role=Role.ADMIN, user=self.admin)
        private = TemporaryDirectory()
        self.addCleanup(private.cleanup)
        settings = self.settings(
            DRIVE_STORAGE_ROOT=private.name, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        )
        settings.enable()
        self.addCleanup(settings.disable)

    def directory(self, actor, folder=None, *, managed=False):
        self.client.force_login(actor)
        fields = {}
        if folder:
            fields["folder"] = folder
        if managed:
            fields["managed"] = "1"
        return self.client.get(reverse("drive:entries"), fields)

    def save_sql(self, actor, folder, name="daily.sql"):
        self.client.force_login(actor)
        return self.client.post(reverse("drive:entries"), {
            "parent": folder, "kind": "sql", "name": name, "content": "SELECT 1 FROM DUAL",
        }, content_type="application/json")

    def test_managed_roots_and_user_folders_are_stable_and_charge_the_file_owner(self):
        first = self.directory(self.member, managed=True).json()
        later = self.directory(self.member, managed=True).json()
        self.assertEqual(first["defaults"], later["defaults"])
        self.assertEqual({row["name"] for row in first["entries"]}, {"queries", "usr_data"})
        query_folder = first["defaults"]["queries"]
        self.assertEqual([row["name"] for row in self.directory(self.member, query_folder).json()["breadcrumbs"]],
                         ["queries", "maya"])
        saved = self.save_sql(self.member, query_folder)
        self.assertEqual(saved.status_code, 201, saved.content)
        self.assertEqual(saved.json()["owner"], "maya")
        other_folder = self.directory(self.other).json()["defaults"]["queries"]
        self.assertEqual(self.save_sql(self.other, other_folder).status_code, 201)
        self.assertGreater(self.directory(self.member).json()["quota"]["used"], 0)
        self.assertEqual(self.directory(self.root).json()["quota"]["used"], 0)

    def test_first_visit_to_a_namespace_includes_the_current_accounts_home(self):
        namespace = self.directory(self.member).json()["roots"]["user_data"]
        listing = self.directory(self.other, namespace).json()
        self.assertEqual([entry["id"] for entry in listing["entries"]], [listing["defaults"]["user_data"]])

    def test_direct_supervision_grants_only_read_and_download_and_unassignment_revokes_it(self):
        from .workspaces import assign_supervisor

        assign_supervisor(self.admin, member=self.member, supervisor=self.supervisor)
        directories = self.directory(self.member).json()
        home = directories["defaults"]["user_data"]
        self.assertEqual(self.directory(self.other, home).status_code, 404)
        self.assertEqual(self.directory(self.root, home).status_code, 200)
        self.assertEqual(self.directory(self.admin, home).status_code, 200)
        self.assertEqual(self.directory(self.supervisor, home).status_code, 200)
        self.assertEqual(self.save_sql(self.supervisor, home).status_code, 403)

        sql = self.save_sql(self.member, home).json()
        self.client.force_login(self.supervisor)
        item_path = reverse("drive:item", args=[sql["id"]])
        self.assertEqual(self.client.get(item_path).json()["permissions"], ["download", "view"])
        self.assertEqual(self.client.delete(item_path).status_code, 403)
        stream = self.client.get(reverse("drive:download", args=[sql["id"]]))
        self.assertEqual(b"".join(stream.streaming_content), b"SELECT 1 FROM DUAL")
        stream.close()

        supervisor = self.directory(self.supervisor).json()["defaults"]["user_data"]
        self.assertEqual(self.directory(self.member, supervisor).status_code, 404)
        assign_supervisor(self.admin, member=self.member, supervisor=None)
        self.assertEqual(self.directory(self.supervisor, home).status_code, 404)

    def test_namespaces_and_account_folders_cannot_move_rename_or_be_deleted(self):
        data = self.directory(self.root, managed=True).json()
        ids = [*data["roots"].values(), *data["defaults"].values()]
        for folder in ids:
            url = reverse("drive:item", args=[folder])
            self.assertEqual(self.client.patch(url, {"name": "Renamed"}, content_type="application/json").status_code, 403)
            self.assertEqual(self.client.delete(url).status_code, 403)
        self.assertEqual(self.save_sql(self.root, data["roots"]["queries"]).status_code, 403)
        self.assertEqual(self.save_sql(self.root, data["defaults"]["queries"]).status_code, 201)

    def test_only_admins_assign_workspaces_and_assigned_members_are_leaves(self):
        from .workspaces import assign_supervisor

        with self.assertRaises(PermissionDenied):
            assign_supervisor(self.supervisor, member=self.member, supervisor=self.supervisor)
        assign_supervisor(self.admin, member=self.member, supervisor=self.supervisor)
        with self.assertRaises(ValidationError):
            assign_supervisor(self.admin, member=self.other, supervisor=self.member)
        with self.assertRaises(ValidationError):
            assign_supervisor(self.admin, member=self.supervisor, supervisor=self.other)

    def test_explicit_file_sharing_does_not_expose_the_rest_of_a_private_workspace(self):
        folders = self.directory(self.member).json()
        home = folders["defaults"]["user_data"]
        shared = self.save_sql(self.member, home, "shared.sql").json()
        private = self.save_sql(self.member, home, "private.sql").json()
        granted = self.client.post(reverse("drive:shares", args=[shared["id"]]), {
            "username": self.other.username, "permissions": ["view", "download"],
        }, content_type="application/json")
        self.assertEqual(granted.status_code, 201, granted.content)

        listing = self.directory(self.other, managed=True).json()
        self.assertIn(shared["id"], {entry["id"] for entry in listing["entries"]})
        self.assertEqual(self.directory(self.other, home).status_code, 404)
        self.assertEqual(self.client.get(reverse("drive:item", args=[private["id"]])).status_code, 404)
        self.assertEqual(self.client.get(reverse("drive:text", args=[shared["id"]])).status_code, 200)
