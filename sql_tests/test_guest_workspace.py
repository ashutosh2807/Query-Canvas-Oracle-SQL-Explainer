import hashlib
import json
import re
from html import unescape
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse


class GuestWorkspaceTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)

    def csrf_token(self, response):
        match = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', response.content)
        self.assertIsNotNone(match)
        return match[1].decode()

    def analysis_data(self, response):
        match = re.search(
            rb'<script id="analysisData" type="application/json">(.*?)</script>',
            response.content,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        return json.loads(match[1])

    def test_guest_can_analyze_and_edit_sql_with_csrf(self):
        workspace = self.client.get(reverse("dashboard"))
        self.assertEqual(workspace.status_code, 200)
        analyze_url = reverse("analyze_sql")
        sql = "SELECT e.id FROM employees e JOIN departments d ON e.dept_id = d.id"
        response = self.client.post(analyze_url, {
            "sql": sql,
            "dialect": "oracle",
            "csrfmiddlewaretoken": self.csrf_token(workspace),
        })
        self.assertEqual(response.context["board_key"], self.storage_key("guest", sql, guest=True))
        self.assertContains(response, 'data-view="er-edit"')
        data = self.analysis_data(response)
        self.assertEqual(data["error"], "")
        self.assertTrue(data["analysis"]["relationships"])

        sql = "SELECT 'A&B < C > D' answer FROM dual"
        edited = self.client.post(analyze_url, {
            "sql": sql,
            "dialect": "oracle",
            "csrfmiddlewaretoken": self.csrf_token(response),
        })
        self.assertContains(edited, "INLINE DATA")
        self.assertEqual(self.analysis_data(edited)["error"], "")
        textarea = re.search(rb'<textarea id="editableSqlQuery"[^>]*>(.*?)</textarea>', edited.content, re.DOTALL)
        self.assertIsNotNone(textarea)
        self.assertEqual(unescape(textarea[1].decode()), sql)
        rejected = self.client.post(analyze_url, {"sql": "SELECT 1 FROM dual"})
        self.assertEqual(rejected.status_code, 403)

    def test_public_views_and_staff_only_admin(self):
        for route in ("home", "dashboard", "workflow_preview", "bi_reports_preview"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(route)).status_code, 200)

        canvas = self.client.get(reverse("manual_diagram"))
        self.assertContains(canvas, 'data-page-mode="manual"')
        self.assertEqual(self.analysis_data(canvas), {"analysis": None, "error": ""})
        self.assertRedirects(self.client.get(reverse("analyze_sql")), reverse("dashboard"))
        admin_url = reverse("admin:index")
        admin_login = reverse("admin:login")
        admin_response = self.client.get(admin_url)
        self.assertRedirects(admin_response, f"{admin_login}?{urlencode({'next': admin_url}, safe='/')}")

        user = get_user_model().objects.create_user("viewer", password="QueryCanvas-viewer-2026!")
        self.client.force_login(user)
        self.assertEqual(self.client.get(admin_url).status_code, 302)
        user.is_staff = True
        user.save(update_fields=["is_staff"])
        self.assertEqual(self.client.get(admin_url).status_code, 200)

    def test_large_guest_query_returns_a_connected_report(self):
        branch_count = 300
        sql = " UNION ALL ".join(f"SELECT id FROM source_{index}" for index in range(branch_count))
        response = self.client.post(reverse("analyze_sql"), {
            "sql": sql,
            "dialect": "oracle",
            "csrfmiddlewaretoken": self.csrf_token(self.client.get(reverse("dashboard"))),
        })
        self.assertEqual(response.status_code, 200)
        data = self.analysis_data(response)
        self.assertEqual(data["error"], "")
        report = data["analysis"]
        ids = {node["id"] for node in report["nodes"]}
        self.assertEqual(len(ids), 2 * branch_count + 2)
        self.assertTrue(all(edge["from"] in ids and edge["to"] in ids for edge in report["edges"]))
        self.assertEqual(len(report["column_lineage"][0]["base_sources"]), branch_count)

    def test_account_flow_preserves_browser_storage_keys(self):
        dashboard_url = reverse("dashboard")
        canvas_url = reverse("manual_diagram")
        guest_library_key = self.client.get(dashboard_url).context["query_library_key"]
        guest_board_key = self.client.get(canvas_url).context["board_key"]
        self.assertEqual(guest_board_key, self.storage_key("guest", "manual", guest=True))
        self.assertEqual(guest_library_key, self.storage_key("guest", "query-library", guest=True))

        username = "BoardOwner"
        password = "A-long-Test-Only-Password-241!"
        register_url = reverse("register")
        login_url = reverse("login")
        self.assertRedirects(self.client.post(register_url, {
            "username": username,
            "password": password,
            "csrfmiddlewaretoken": self.csrf_token(self.client.get(register_url)),
        }), login_url)
        user = get_user_model().objects.get(username=username)
        self.assertTrue(user.check_password(password))
        self.assertRedirects(self.client.post(login_url, {
            "username": username,
            "password": password,
            "csrfmiddlewaretoken": self.csrf_token(self.client.get(login_url)),
        }), dashboard_url)

        workspace = self.client.get(dashboard_url)
        self.assertEqual(workspace.context["query_library_key"], self.storage_key(username, "query-library"))
        self.assertEqual(self.client.get(canvas_url).context["board_key"], self.storage_key(username, "manual"))
        logout_url = reverse("logout")
        self.assertEqual(self.client.get(logout_url).status_code, 405)
        self.assertRedirects(self.client.post(logout_url, {
            "csrfmiddlewaretoken": self.csrf_token(workspace),
        }), reverse("home"))
        self.assertEqual(self.client.get(dashboard_url).context["query_library_key"], guest_library_key)

    @staticmethod
    def storage_key(username, value, guest=False):
        digest = hashlib.sha256(f"{username.casefold()}\0{value}".encode()).hexdigest()[:20]
        return f"guest-{digest}" if guest else digest
