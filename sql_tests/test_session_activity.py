from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone


class SessionActivityTests(TestCase):
    def setUp(self):
        self.endpoint = reverse("session_activity")
        self.client.force_login(get_user_model().objects.create_user("active-user"))

    def test_session_stays_live_during_use_and_renewal_is_throttled(self):
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        session = Session.objects.get(pk=key)
        expiry = timezone.now() + timedelta(seconds=10)
        Session.objects.filter(pk=key).update(expire_date=expiry)

        idle_request = self.client.get(reverse("dashboard"))
        self.assertEqual(idle_request.status_code, 200)
        session.refresh_from_db()
        self.assertEqual(session.expire_date, expiry)

        response = self.client.post(self.endpoint)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.cookies[settings.SESSION_COOKIE_NAME].value, key)
        session.refresh_from_db()
        renewed_until = session.expire_date
        self.assertGreater(renewed_until, expiry)

        self.assertEqual(self.client.post(self.endpoint).status_code, 204)
        session.refresh_from_db()
        self.assertEqual(session.expire_date, renewed_until)

    def test_activity_cannot_restore_an_expired_or_signed_out_session(self):
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        Session.objects.filter(pk=key).update(expire_date=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.post(self.endpoint).status_code, 401)

        self.client.force_login(get_user_model().objects.get(username="active-user"))
        self.client.post(reverse("logout"))
        self.assertEqual(self.client.post(self.endpoint).status_code, 401)

    def test_browser_activity_requires_csrf_and_post(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(get_user_model().objects.get(username="active-user"))
        self.assertEqual(client.get(self.endpoint).status_code, 405)
        self.assertEqual(client.post(self.endpoint).status_code, 403)
        client.get(reverse("dashboard"))
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(client.post(self.endpoint, headers={"X-CSRFToken": token}).status_code, 204)
