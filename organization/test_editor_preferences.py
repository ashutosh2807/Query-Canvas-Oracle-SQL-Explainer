from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .editor_preferences import get_editor_preferences
from .models import EditorPreferences


class EditorPreferencesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.reader = users.create_user("editor-one")
        cls.other = users.create_user("editor-two")

    def test_editor_settings_require_login_and_csrf(self):
        url = reverse("organization:editor")
        self.assertEqual(self.client.get(url).status_code, 302)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.reader)
        self.assertEqual(browser.post(url, {"mode": "after_delay", "delay_ms": 1000}).status_code, 403)

    def test_loading_defaults_does_not_create_a_settings_row(self):
        self.client.force_login(self.reader)
        url = reverse("organization:editor")
        self.assertContains(self.client.get(url), "Code editor")
        self.assertEqual(get_editor_preferences(self.reader), {"mode": "off", "delay_ms": 1000})
        self.assertRedirects(self.client.post(url, {"mode": "off", "delay_ms": 1000}), url)
        self.assertFalse(EditorPreferences.objects.exists())

    def test_each_signed_in_account_controls_only_its_own_autosave(self):
        self.client.force_login(self.reader)
        url = reverse("organization:editor")
        for mode, delay in (("after_delay", 250), ("on_focus_change", 1750), ("on_window_change", 60000)):
            with self.subTest(mode=mode):
                saved = self.client.post(url, {"mode": mode, "delay_ms": delay, "user": self.other.pk})
                self.assertRedirects(saved, url)
                self.assertEqual(get_editor_preferences(self.reader), {"mode": mode, "delay_ms": delay})
                self.assertEqual(get_editor_preferences(self.other), {"mode": "off", "delay_ms": 1000})

    def test_invalid_mode_and_delay_leave_the_saved_preferences_unchanged(self):
        self.client.force_login(self.reader)
        url = reverse("organization:editor")
        self.assertRedirects(self.client.post(url, {"mode": "after_delay", "delay_ms": 2000}), url)
        for data, field in (
            ({"mode": "always", "delay_ms": 1000}, "mode"),
            ({"mode": "after_delay", "delay_ms": 249}, "delay_ms"),
            ({"mode": "after_delay", "delay_ms": 60001}, "delay_ms"),
            ({"mode": "after_delay", "delay_ms": ""}, "delay_ms"),
        ):
            with self.subTest(data=data):
                response = self.client.post(url, data)
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context["editor_form"].errors)
                self.assertEqual(get_editor_preferences(self.reader), {"mode": "after_delay", "delay_ms": 2000})
