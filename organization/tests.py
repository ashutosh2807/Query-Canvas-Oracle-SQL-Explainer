from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .access import (
    can_access, can_manage, can_manage_bi_data, issue_assignment, manageable_sections,
    revoke_assignment, visible_sections,
)
from .models import Role, Section, SectionAssignment


class OrganizationRolesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        account = get_user_model().objects
        cls.super_admin = account.create_superuser("super-admin")
        cls.manager = account.create_user("flow-manager")
        cls.member = account.create_user("report-reader")
        cls.other = account.create_user("another-member")

    def test_default_public_tools_and_restricted_sections(self):
        self.assertEqual(visible_sections(AnonymousUser()), ("query", "designer"))
        self.assertEqual(visible_sections(self.member), ("query", "designer"))
        self.assertFalse(can_access(self.member, Section.FLOW))
        self.assertFalse(can_manage(self.member, Section.DESIGNER))
        self.assertEqual(visible_sections(self.super_admin), ("query", "designer", "flow", "bi"))
        self.assertEqual(manageable_sections(self.super_admin), ("query", "designer", "flow", "bi"))
        self.assertFalse(can_access(self.super_admin, "unknown"))

    def test_bi_steward_can_manage_data_without_assigning_access(self):
        issue_assignment(self.super_admin, section=Section.BI, role=Role.STEWARD, user=self.member)
        self.assertTrue(can_access(self.member, Section.BI))
        self.assertTrue(can_manage_bi_data(self.member))
        self.assertFalse(can_manage(self.member, Section.BI))
        with self.assertRaises(ValidationError):
            issue_assignment(self.super_admin, section=Section.FLOW, role=Role.STEWARD, user=self.member)
        with self.assertRaises(PermissionDenied):
            issue_assignment(self.member, section=Section.BI, role=Role.MEMBER, user=self.other)

    def test_scoped_admin_cannot_escalate_or_outlive_an_assignment(self):
        end = timezone.now() + timedelta(hours=1)
        admin = issue_assignment(self.super_admin, section=Section.FLOW, role=Role.ADMIN, user=self.manager, expires_at=end)
        self.assertTrue(can_manage(self.manager, Section.FLOW))
        self.assertFalse(can_manage(self.manager, Section.BI))
        with self.assertRaises(PermissionDenied):
            issue_assignment(self.manager, section=Section.FLOW, role=Role.ADMIN, user=self.member)
        with self.assertRaises(PermissionDenied):
            issue_assignment(self.manager, section=Section.BI, role=Role.MEMBER, user=self.member)
        with self.assertRaises(PermissionDenied):
            issue_assignment(self.manager, section=Section.FLOW, role=Role.MEMBER, user=self.manager)
        with self.assertRaises(ValidationError):
            issue_assignment(self.manager, section=Section.FLOW, role=Role.MEMBER, user=self.member, expires_at=end + timedelta(minutes=1))
        delegated = issue_assignment(self.manager, section=Section.FLOW, role=Role.MEMBER, user=self.member)
        self.assertEqual(delegated.expires_at, end)
        self.assertEqual(delegated.authority, admin)
        self.assertTrue(can_access(self.member, Section.FLOW))
        revoke_assignment(self.super_admin, admin)
        self.assertFalse(can_manage(self.manager, Section.FLOW))
        self.assertFalse(can_access(self.member, Section.FLOW))
        delegated.refresh_from_db()
        self.assertEqual(delegated.issued_by, self.manager)

    def test_group_removal_disables_access_delegated_under_that_group(self):
        operators = Group.objects.create(name="Workflow operators")
        self.manager.groups.add(operators)
        group_grant = issue_assignment(self.super_admin, section=Section.FLOW, role=Role.ADMIN, group=operators)
        self.assertTrue(can_manage(self.manager, Section.FLOW))
        grant = issue_assignment(self.manager, section=Section.FLOW, role=Role.MEMBER, user=self.member)
        self.assertEqual(grant.authority, group_grant)
        self.assertTrue(can_access(self.member, Section.FLOW))
        self.manager.groups.remove(operators)
        self.assertFalse(can_access(self.member, Section.FLOW))
        self.assertFalse(can_manage(self.manager, Section.FLOW))

    def test_expiry_and_revocation_do_not_remove_independent_access(self):
        admin = issue_assignment(self.super_admin, section=Section.BI, role=Role.ADMIN, user=self.manager)
        original = issue_assignment(self.super_admin, section=Section.BI, role=Role.MEMBER, user=self.member)
        delegate = issue_assignment(self.manager, section=Section.BI, role=Role.MEMBER, user=self.member)
        with self.assertRaises(PermissionDenied):
            revoke_assignment(self.manager, original)
        revoke_assignment(self.manager, delegate)
        self.assertTrue(can_access(self.member, Section.BI))
        self.assertTrue(can_manage(self.manager, Section.BI))
        SectionAssignment.objects.filter(pk=original.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(can_access(self.member, Section.BI))
        revoke_assignment(self.super_admin, admin)


class AccessManagementPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        account = get_user_model().objects
        cls.super_admin = account.create_superuser("super-admin")
        cls.manager = account.create_user("flow-manager")
        cls.member = account.create_user("flow-user")
        cls.reader = account.create_user("bi-reader")
        issue_assignment(cls.super_admin, section=Section.FLOW, role=Role.ADMIN, user=cls.manager)
        issue_assignment(cls.super_admin, section=Section.BI, role=Role.MEMBER, user=cls.reader)

    def test_manage_route_is_authenticated_and_respects_section_scope(self):
        url = reverse("organization:access")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.manager)
        page = self.client.get(url)
        self.assertContains(page, "Access management")
        self.assertContains(page, "flow-manager")
        self.assertNotContains(page, "bi-reader")
        self.assertNotContains(page, "Manage groups")
        invalid = self.client.post(url, {
            "action": "grant", "section": "bi", "role": "admin",
            "principal_type": "user", "principal": "flow-user",
        })
        self.assertEqual(invalid.status_code, 200)
        self.assertFalse(can_access(self.member, Section.BI))
        self.assertFalse(can_manage(self.member, Section.FLOW))
        valid = self.client.post(url, {
            "action": "grant", "section": "flow", "role": "member",
            "principal_type": "user", "principal": "flow-user",
        })
        self.assertRedirects(valid, url)
        self.assertTrue(can_access(self.member, Section.FLOW))

    def test_super_admin_can_assign_a_group_to_one_section(self):
        group = Group.objects.create(name="BI readers")
        self.member.groups.add(group)
        self.client.force_login(self.super_admin)
        url = reverse("organization:access")
        self.assertContains(self.client.get(url), "Manage groups")
        response = self.client.post(url, {
            "action": "grant", "section": "bi", "role": "member",
            "principal_type": "group", "principal": "BI readers",
        })
        self.assertRedirects(response, url)
        self.assertTrue(can_access(self.member, Section.BI))
        self.assertFalse(can_access(self.member, Section.FLOW))
