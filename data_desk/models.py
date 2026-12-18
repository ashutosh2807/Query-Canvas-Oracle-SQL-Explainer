from uuid import uuid4

from django.conf import settings
from django.db import models


class TransferKind(models.TextChoices):
    EXPORT = "export", "Export reports"
    IMPORT = "import", "Import data"


class JobStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    RUNNING = "running", "Running"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"
    UNKNOWN = "unknown", "Needs review"


class SavedWorkflow(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=8, choices=TransferKind.choices)
    profile = models.CharField(max_length=80, blank=True)
    config = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)


class TransferJob(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=8, choices=TransferKind.choices)
    profile = models.CharField(max_length=80)
    target_fingerprint = models.CharField(max_length=64, blank=True)
    config = models.JSONField()
    source_filename = models.CharField(max_length=160, blank=True)
    status = models.CharField(max_length=10, choices=JobStatus.choices, default=JobStatus.QUEUED)
    done = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    message = models.CharField(max_length=800, blank=True)
    files = models.JSONField(default=list)
    cancel_requested = models.BooleanField(default=False)
    committing = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    heartbeat_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [
            models.Index(fields=("status", "created_at"), name="data_job_queue"),
            models.Index(fields=("owner", "created_at"), name="data_job_history"),
        ]
