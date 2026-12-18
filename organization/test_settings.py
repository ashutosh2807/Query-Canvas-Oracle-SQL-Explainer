from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase
from django.urls import reverse

from drive.models import StorageQuota

from .access import issue_assignment
from .models import Role, Section


class WorkspaceSettingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        accounts = get_user_model().objects
        cls.admin = accounts.create_superuser("ash-admin")
        cls.other = accounts.create_user("finance-reader")
        cls.manager = accounts.create_user("flow-admin")
        cls.default_owner = accounts.create_user("default-owner")
        cls.quota = StorageQuota.objects.create(owner=cls.other, limit_bytes=8192, used_bytes=4096)
        issue_assignment(cls.admin, section=Section.FLOW, role=Role.ADMIN, user=cls.manager)

    def test_workspace_and_storage_pages_only_show_your_account_to_regular_users(self):
        settings = reverse("organization:settings")
        storage = reverse("organization:storage")
        self.assertEqual(self.client.get(settings).status_code, 302)
        self.client.force_login(self.other)
        self.assertContains(self.client.get(settings), "Workspace settings")
        page = self.client.get(storage)
        self.assertContains(page, "Your storage")
        self.assertContains(page, "4 KiB")
        self.assertNotContains(page, "Manage account quotas")
        self.assertNotContains(page, self.default_owner.username)

    def test_super_admin_can_create_and_change_limits_without_replacing_usage(self):
        self.client.force_login(self.admin)
        storage = reverse("organization:storage")
        accounts = self.client.get(storage, {"q": "owner"})
        self.assertContains(accounts, self.default_owner.username)
        self.assertNotContains(accounts, self.other.username)
        for user, expected_used in ((self.default_owner, 0), (self.other, 4096)):
            editor = reverse("organization:quota", args=[user.pk])
            self.assertContains(self.client.get(editor), "data-quota-limit")
            self.assertContains(
                self.client.post(editor, {"limit_bytes": -1}), "Ensure this value is greater than or equal to 0."
            )
            updated = self.client.post(editor, {"limit_bytes": 1024})
            self.assertRedirects(updated, editor)
            result = StorageQuota.objects.get(owner=user)
            self.assertEqual(result.used_bytes, expected_used)
            self.assertEqual(result.limit_bytes, 1024)

    def test_scoped_admin_can_manage_policies_but_cannot_change_storage(self):
        self.client.force_login(self.manager)
        editor = reverse("organization:quota", args=[self.other.pk])
        self.assertEqual(self.client.get(editor).status_code, 403)
        self.assertEqual(self.client.post(editor, {"limit_bytes": 0}).status_code, 403)
        self.assertContains(self.client.get(reverse("organization:access")), "Access policies")
        self.assertContains(self.client.get("/organization/access/"), "Access policies")
        self.quota.refresh_from_db()
        self.assertEqual(self.quota.limit_bytes, 8192)

    def test_quota_updates_need_csrf_protection(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.admin)
        editor = reverse("organization:quota", args=[self.other.pk])
        self.assertEqual(browser.post(editor, {"limit_bytes": 0}).status_code, 403)

    def test_accounts_are_admin_only_and_super_admin_stays_enabled(self):
        accounts = reverse("organization:accounts")
        other_state = reverse("organization:account_state", args=[self.other.pk])
        admin_state = reverse("organization:account_state", args=[self.admin.pk])
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(accounts).status_code, 403)
        self.assertEqual(self.client.post(accounts, {"name": "Protected"}).status_code, 403)
        self.assertEqual(self.client.post(other_state, {"enable": "0"}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(accounts, {"q": self.other.username}), self.other.username)
        self.assertEqual(self.client.post(admin_state, {"enable": "0"}).status_code, 403)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        for enabled in (False, True):
            response = self.client.post(other_state, {"enable": "1" if enabled else "0"})
            self.assertRedirects(response, accounts)
            self.other.refresh_from_db()
            self.assertEqual(self.other.is_active, enabled)

    def test_in_app_groups_control_scoped_access_and_require_confirmed_deletion(self):
        self.client.force_login(self.admin)
        accounts = reverse("organization:accounts")
        create = self.client.post(accounts, {"name": "Finance reviewers"})
        group = Group.objects.get(name="Finance reviewers")
        group_page = reverse("organization:group", args=[group.pk])
        self.assertRedirects(create, group_page)
        self.assertContains(self.client.get(group_page), "Finance reviewers")
        issue_assignment(self.admin, section=Section.BI, role=Role.MEMBER, group=group)
        added = self.client.post(group_page, {"action": "add", "username": self.other.username})
        self.assertRedirects(added, group_page)
        self.assertTrue(group.user_set.filter(pk=self.other.pk).exists())
        removed = self.client.post(group_page, {"action": "remove", "account": self.other.pk})
        self.assertRedirects(removed, group_page)
        self.assertFalse(group.user_set.filter(pk=self.other.pk).exists())
        self.assertContains(self.client.post(group_page, {"action": "delete"}), "Confirm group deletion")
        self.assertTrue(Group.objects.filter(pk=group.pk).exists())
        deleted = self.client.post(group_page, {"action": "delete", "confirm": "on"})
        self.assertRedirects(deleted, accounts)
        self.assertFalse(Group.objects.filter(pk=group.pk).exists())
