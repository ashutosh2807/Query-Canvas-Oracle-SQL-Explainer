"""Integration tests for the shared Drive and four application areas."""

from datetime import timedelta
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from organization.access import issue_assignment
from organization.models import Role, Section


class ApplicationDirectoryTests(TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=root, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        users = get_user_model()
        self.owner = users.objects.create_user("analyst", password="Tester-only-password-624!")
        self.outsider = users.objects.create_user("outsider")
        self.superadmin = users.objects.create_superuser("director", password="Tester-only-password-583!")
        self.client.force_login(self.owner)

    def save_sql(self, **overrides):
        data = {"name": "payroll.sql", "section": "query", "kind": "sql",
                "content": "SELECT id FROM payroll", "dialect": "oracle"}
        data.update(overrides)
        return self.client.post(reverse("drive:entries"), data, content_type="application/json")

    def test_only_assigned_sections_open_and_expiry_takes_effect(self):
        flow = reverse("flow_manager")
        bi = reverse("business_intelligence")
        self.assertEqual(self.client.get(flow).status_code, 403)
        assignment = issue_assignment(self.superadmin, section=Section.FLOW, role=Role.MEMBER,
                                      user=self.owner, expires_at=timezone.now() + timedelta(minutes=30))
        self.assertContains(self.client.get(flow), "Open Drive")
        self.assertEqual(self.client.get(bi).status_code, 403)
        self.assertNotContains(self.client.get(reverse("dashboard")), f'href="{bi}"')
        self.assertEqual(self.save_sql(section="bi").status_code, 403)
        assignment.expires_at = timezone.now() - timedelta(seconds=1)
        assignment.save(update_fields=("expires_at",))
        self.assertEqual(self.client.get(flow).status_code, 403)
        self.client.force_login(self.superadmin)
        self.assertEqual(self.client.get(flow).status_code, 200)
        self.assertEqual(self.client.get(bi).status_code, 200)

    def test_saved_query_is_available_in_a_new_session_and_private_to_the_owner(self):
        result = self.save_sql()
        self.assertEqual(result.status_code, 201, result.content)
        entry = result.json()
        self.assertEqual(entry["dialect"], "oracle")
        text_url = reverse("drive:text", args=[entry["id"]])
        dashboard_url = reverse("dashboard") + "?file=" + entry["id"]
        another_session = Client()
        denied = another_session.get(dashboard_url)
        self.assertEqual(denied.status_code, 302)
        login = another_session.post(reverse("login"), {
            "username": self.owner.username, "password": "Tester-only-password-624!", "next": dashboard_url,
        })
        self.assertRedirects(login, dashboard_url)
        response = another_session.get(text_url)
        self.assertEqual(response.json()["content"], "SELECT id FROM payroll")
        self.assertIn("no-store", response["Cache-Control"])
        another_session.force_login(self.outsider)
        self.assertEqual(another_session.get(text_url).status_code, 404)
        self.assertEqual(
            another_session.get(reverse("drive:download", args=[entry["id"]])).status_code, 404,
        )

    def test_editor_saves_require_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        workspace = csrf_client.get(reverse("dashboard"))
        self.assertContains(workspace, "Save to Drive")
        data = {"name": "example.sql", "section": "query", "kind": "sql", "content": "SELECT 1 FROM dual"}
        url = reverse("drive:entries")
        self.assertEqual(csrf_client.post(url, data, content_type="application/json").status_code, 403)
        token = csrf_client.cookies[settings.CSRF_COOKIE_NAME].value
        result = csrf_client.post(url, data, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(result.status_code, 201, result.content)

    def test_login_rejects_external_return_url(self):
        response = Client().post(reverse("login"), {
            "username": self.owner.username, "password": "Tester-only-password-624!",
            "next": "https://example.org/drive/",
        })
        self.assertRedirects(response, reverse("dashboard"))

    def test_editor_update_rejects_stale_versions(self):
        saved = self.save_sql().json()
        item_url = reverse("drive:item", args=[saved["id"]])
        edited = self.client.patch(item_url, {"content": "SELECT 2 FROM dual",
                                   "expected_updated_at": saved["updated_at"]}, content_type="application/json")
        self.assertEqual(edited.status_code, 200)
        rejected = self.client.patch(item_url, {"content": "SELECT 3 FROM dual",
                                     "expected_updated_at": saved["updated_at"]}, content_type="application/json")
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(self.client.get(reverse("drive:text", args=[saved["id"]])).json()["content"],
                         "SELECT 2 FROM dual")

    def test_analysis_keeps_the_authorized_sql_source_and_its_original_version(self):
        saved = self.save_sql(content="SELECT 1 FROM dual").json()
        self.client.patch(reverse("drive:item", args=[saved["id"]]), {
            "content": "SELECT 2 FROM dual", "expected_updated_at": saved["updated_at"],
        }, content_type="application/json")

        fields = {"sql": "SELECT 1 FROM dual", "dialect": "oracle",
                  "drive_sql_file": saved["id"], "drive_sql_version": saved["updated_at"]}
        analyzed = self.client.post(reverse("analyze_sql"), fields)
        self.assertEqual(analyzed.context["drive_sql_file"], saved["id"])
        self.assertEqual(analyzed.context["drive_sql_version"], saved["updated_at"])
        self.client.force_login(self.outsider)
        rejected = self.client.post(reverse("analyze_sql"), fields)
        self.assertEqual(rejected.context["drive_sql_file"], "")
        self.assertEqual(rejected.context["drive_sql_version"], "")
