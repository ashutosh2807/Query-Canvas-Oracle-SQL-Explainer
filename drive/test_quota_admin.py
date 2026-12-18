from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .admin import StorageQuotaAdmin
from .models import StorageQuota


class StorageQuotaAdminTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.admin = users.create(username="quota-admin", is_staff=True, is_superuser=True)
        self.staff = users.create(username="ordinary-staff", is_staff=True)
        self.quota = StorageQuota.objects.create(owner=self.staff, used_bytes=1024)
        self.change_url = reverse("admin:drive_storagequota_change", args=[self.quota.pk])

    def test_superuser_can_lower_quota_below_used_storage(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.change_url)
        self.assertContains(response, "drive-quota-admin.js")
        self.assertContains(response, "data-quota-limit")
        self.assertRedirects(
            self.client.post(self.change_url, {"limit_bytes": 512, "_save": "Save"}),
            reverse("admin:drive_storagequota_changelist"),
        )
        self.quota.refresh_from_db()
        self.assertEqual(self.quota.limit_bytes, 512)
        self.assertEqual(self.quota.used_bytes, 1024)

    def test_staff_cannot_change_quota(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.change_url, {"limit_bytes": 0})
        self.assertEqual(response.status_code, 403)

    def test_saving_limits_preserves_more_recent_usage(self):
        StorageQuota.objects.filter(pk=self.quota.pk).update(used_bytes=2048)
        self.quota.limit_bytes = 4096
        StorageQuotaAdmin(StorageQuota, AdminSite()).save_model(None, self.quota, None, change=True)
        self.quota.refresh_from_db()
        self.assertEqual(self.quota.limit_bytes, 4096)
        self.assertEqual(self.quota.used_bytes, 2048)
