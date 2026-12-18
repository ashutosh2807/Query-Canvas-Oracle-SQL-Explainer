"""Saved Oracle configurations and the last result reported by an ETL worker."""

from django.conf import settings
from django.db import models


class OracleConnection(models.Model):
    name = models.CharField(max_length=64, primary_key=True)
    dsn = models.CharField(max_length=350)
    username = models.CharField(max_length=128)
    password_encrypted = models.TextField()
    routines = models.JSONField(default=list)
    test_only = models.BooleanField(default=False)
    test_profile = models.CharField(max_length=64, blank=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                              related_name="owned_oracle_connections", editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ("name",)


class OracleProbe(models.Model):
    profile = models.CharField(max_length=64, primary_key=True)
    configuration = models.CharField(max_length=64)
    request_id = models.UUIDField(null=True)
    requested_at = models.DateTimeField(null=True)
    claimed_at = models.DateTimeField(null=True)
    checked_at = models.DateTimeField(null=True)
    succeeded = models.BooleanField(null=True)
    error = models.CharField(max_length=300, blank=True)
