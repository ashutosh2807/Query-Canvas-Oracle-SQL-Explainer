from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from .access import issue_assignment
from .models import Role, Section


class WorkspaceAssignmentSettingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        accounts = get_user_model().objects
        cls.root = accounts.create_superuser("workspace-root")
        cls.admin = accounts.create_user("section-admin")
        cls.supervisor = accounts.create_user("desk-lead")
        cls.member = accounts.create_user("desk-member")
        issue_assignment(cls.root, section=Section.BI, role=Role.ADMIN, user=cls.admin)

    def test_section_admin_can_assign_and_remove_workspace_supervision(self):
        from drive.models import WorkspaceAssignment

        self.client.force_login(self.admin)
        url = "/settings/workspaces/"
        self.assertContains(self.client.get(url), "Workspace access")
        assigned = self.client.post(url, {
            "member": self.member.username, "supervisor": self.supervisor.username,
        })
        self.assertRedirects(assigned, url)
        self.assertEqual(WorkspaceAssignment.objects.get(member=self.member).supervisor, self.supervisor)
        self.assertContains(self.client.get(url), self.member.username)
        removed = self.client.post(url, {"action": "remove", "member": self.member.username})
        self.assertRedirects(removed, url)
        self.assertFalse(WorkspaceAssignment.objects.filter(member=self.member).exists())

    def test_regular_members_cannot_change_relationships(self):
        self.client.force_login(self.supervisor)
        url = "/settings/workspaces/"
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {
            "member": self.member.username, "supervisor": self.supervisor.username,
        }).status_code, 403)

    def test_workspace_supervision_writes_require_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.root)
        self.assertEqual(browser.post("/settings/workspaces/", {
            "member": self.member.username, "supervisor": self.supervisor.username,
        }).status_code, 403)
