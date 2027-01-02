import uuid

from django.conf import settings
from django.db import models

from .connection_models import OracleConnection, OracleProbe


class Flow(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=160)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    profile = models.CharField(max_length=64, blank=True)
    revision_number = models.PositiveIntegerField(default=0)
    # Lower values are claimed first when several jobs wait in the queue.
    priority = models.PositiveIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")


class FlowRevision(models.Model):
    flow = models.ForeignKey(Flow, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    name = models.CharField(max_length=160)
    profile = models.CharField(max_length=64, blank=True)
    definition = models.JSONField()
    dependencies = models.JSONField(default=dict)
    resources = models.JSONField(default=list)
    lineage = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-number",)
        constraints = [
            models.UniqueConstraint(fields=("flow", "number"), name="etl_revision_number_unique")
        ]


class FlowSchedule(models.Model):
    """When a published workflow runs.

    ``time`` is the local start time. ``rule`` holds the banking-calendar
    frequency (see ``etl.scheduling``) and ``options`` the day, holiday, repeat
    and retry rules. Rows created before those columns exist stay daily.
    """

    flow = models.OneToOneField(Flow, on_delete=models.CASCADE, related_name="schedule")
    revision = models.ForeignKey(FlowRevision, null=True, on_delete=models.PROTECT)
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    time = models.TimeField()
    timezone = models.CharField(max_length=64)
    enabled = models.BooleanField(default=False)
    report_offset = models.SmallIntegerField(default=0)
    inputs = models.JSONField(default=dict)
    next_occurrence_at = models.DateTimeField(null=True, db_index=True)
    # How ``next_occurrence_at`` was derived: ``shifted_from`` keeps the calendar
    # date when a closed day moved the run, so the report date stays the business date.
    next_info = models.JSONField(default=dict, blank=True)
    rule = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=dict, blank=True)
    # ``{"run": id, "due_at": iso, "attempt": n}`` while a failed run waits for its retry.
    pending_retry = models.JSONField(default=dict, blank=True)
    warning = models.CharField(max_length=400, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class HolidayCalendar(models.Model):
    """A cached copy of a holiday table read from Oracle by the worker."""

    profile = models.CharField(max_length=64)
    table = models.CharField(max_length=512)
    date_column = models.CharField(max_length=128)
    description_column = models.CharField(max_length=128, blank=True)
    dates = models.JSONField(default=list)
    names = models.JSONField(default=dict)
    window_start = models.DateField()
    window_end = models.DateField()
    fetched_at = models.DateTimeField(null=True)
    error = models.CharField(max_length=400, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("profile", "table", "date_column", "description_column"), name="etl_holiday_calendar_unique",
            )
        ]


class FlowTableUse(models.Model):
    revision = models.ForeignKey(FlowRevision, on_delete=models.CASCADE, related_name="table_uses")
    table = models.CharField(max_length=512, db_index=True)
    operation = models.CharField(max_length=8)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("revision", "table", "operation"), name="etl_table_use_unique"),
        ]


class FlowRun(models.Model):
    class Mode(models.TextChoices):
        EXECUTE = "execute", "Execute"
        TEST = "test", "Test"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        UNKNOWN = "unknown", "Needs reconciliation"
        CANCELLED = "cancelled", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    flow = models.ForeignKey(Flow, on_delete=models.PROTECT, related_name="runs")
    revision = models.ForeignKey(FlowRevision, on_delete=models.PROTECT, related_name="runs")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    schedule = models.ForeignKey(FlowSchedule, null=True, on_delete=models.SET_NULL)
    parent = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="children")
    root = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="+")
    report_date = models.DateField(db_index=True)
    scheduled_for = models.DateTimeField(null=True)
    mode = models.CharField(max_length=12, choices=Mode.choices, default=Mode.EXECUTE)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    inputs = models.JSONField(default=dict)
    input_hash = models.CharField(max_length=64)
    outputs = models.JSONField(default=dict)
    error = models.TextField(blank=True)
    # 1 for a first try; automatic retries of a scheduled run increment it.
    attempt = models.PositiveSmallIntegerField(default=1)
    retry_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="retries")
    # ``{"step_id", "title", "path", "error", "index", "total"}`` for the step that failed.
    failure = models.JSONField(default=dict, blank=True)
    group_item = models.ForeignKey("JobGroupRunItem", null=True, blank=True, on_delete=models.SET_NULL, related_name="runs")
    checkpoint_count = models.PositiveIntegerField(default=0)
    runtime_ms = models.PositiveBigIntegerField(null=True)
    cancel_requested = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    heartbeat_at = models.DateTimeField(null=True)
    reconciled_at = models.DateTimeField(null=True)
    reconciled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="reconciled_etl_runs",
    )
    reconciliation_note = models.CharField(max_length=1200, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("flow", "scheduled_for"), name="etl_schedule_occurrence_unique")
        ]
        indexes = [
            models.Index(fields=("status", "created_at"), name="etl_run_queue_idx"),
            models.Index(fields=("revision", "report_date", "input_hash", "status"), name="etl_run_reuse_idx"),
        ]


class FlowStepRun(models.Model):
    run = models.ForeignKey(FlowRun, on_delete=models.CASCADE, related_name="steps")
    path = models.CharField(max_length=768)
    step_id = models.CharField(max_length=64)
    kind = models.CharField(max_length=32)
    title = models.CharField(max_length=160)
    status = models.CharField(max_length=12)
    detail = models.JSONField(default=dict)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ("pk",)
        constraints = [models.UniqueConstraint(fields=("run", "path"), name="etl_step_path_unique")]


class FlowArtifact(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(FlowRun, on_delete=models.CASCADE, related_name="artifacts")
    filename = models.CharField(max_length=200)
    size = models.PositiveIntegerField()
    storage_key = models.CharField(max_length=64)


class FlowVisit(models.Model):
    flow = models.ForeignKey(Flow, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    visited_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("flow", "user"), name="etl_visit_unique")]
        indexes = [models.Index(fields=("user", "-visited_at"), name="etl_visit_recency_idx")]


class MetadataJob(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    profile = models.CharField(max_length=64)
    table = models.CharField(max_length=260)
    status = models.CharField(max_length=12, default=FlowRun.Status.QUEUED, db_index=True)
    columns = models.JSONField(default=list)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)


class ProcedureCatalogSnapshot(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    profile = models.CharField(max_length=64)
    schema = models.CharField(max_length=128)
    configuration = models.CharField(max_length=64, editable=False)
    loaded_at = models.DateTimeField()
    result = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("user", "profile", "schema"), name="etl_procedure_catalog_scope")]


class JobGroup(models.Model):
    """An ordered chain of workflows that a bank runs as one unit, such as EOD."""

    class Failure(models.TextChoices):
        STOP = "stop", "Stop the group"
        CONTINUE = "continue", "Continue with the next job"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=160, unique=True)
    description = models.CharField(max_length=400, blank=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    on_failure = models.CharField(max_length=12, choices=Failure.choices, default=Failure.STOP)
    # The same validated configuration a job schedule uses: time, timezone, rule,
    # day_rules, holiday, repeat and report_offset. ``enabled`` turns it on.
    schedule = models.JSONField(default=dict, blank=True)
    next_occurrence_at = models.DateTimeField(null=True, db_index=True)
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    enabled = models.BooleanField(default=False)
    priority = models.PositiveIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")


class JobGroupItem(models.Model):
    """One workflow and its place in a group's run order."""

    group = models.ForeignKey(JobGroup, on_delete=models.CASCADE, related_name="items")
    flow = models.ForeignKey(Flow, on_delete=models.PROTECT, related_name="group_items")
    order = models.PositiveSmallIntegerField()
    enabled = models.BooleanField(default=True)
    inputs = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ("order", "pk")
        constraints = [
            models.UniqueConstraint(fields=("group", "flow"), name="etl_group_item_flow_unique"),
            models.UniqueConstraint(fields=("group", "order"), name="etl_group_item_order_unique"),
        ]


class JobGroupRun(models.Model):
    """One execution of a job group: jobs run one after another in their order."""

    class Trigger(models.TextChoices):
        MANUAL = "manual", "Manual"
        SCHEDULED = "scheduled", "Scheduled"
        RESUME = "resume", "Resumed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(JobGroup, on_delete=models.PROTECT, related_name="runs")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    trigger = models.CharField(max_length=12, choices=Trigger.choices, default=Trigger.MANUAL)
    resumed_from = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="resumes")
    resumed_at_order = models.PositiveSmallIntegerField(null=True, blank=True)
    report_date = models.DateField(db_index=True)
    scheduled_for = models.DateTimeField(null=True)
    status = models.CharField(max_length=12, choices=FlowRun.Status.choices, default=FlowRun.Status.QUEUED)
    inputs = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = [
            models.UniqueConstraint(fields=("group", "scheduled_for"), name="etl_group_occurrence_unique")
        ]


class JobGroupRunItem(models.Model):
    """A job's outcome inside one group run. ``runs`` links the attempts."""

    group_run = models.ForeignKey(JobGroupRun, on_delete=models.CASCADE, related_name="items")
    item = models.ForeignKey(JobGroupItem, null=True, blank=True, on_delete=models.SET_NULL)
    flow = models.ForeignKey(Flow, on_delete=models.PROTECT)
    title = models.CharField(max_length=160)
    order = models.PositiveSmallIntegerField()
    # pending, running, succeeded, failed, skipped, unknown or cancelled
    status = models.CharField(max_length=12, default="pending")
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ("order", "pk")
        constraints = [
            models.UniqueConstraint(fields=("group_run", "order"), name="etl_group_run_item_order_unique")
        ]
