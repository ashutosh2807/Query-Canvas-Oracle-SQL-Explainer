import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


DRIVE_SECTION = "drive"


class Kind(models.TextChoices):
    FOLDER = "folder", "Folder"
    FILE = "file", "File"
    SQL = "sql", "SQL query"
    DIAGRAM = "diagram", "Workflow diagram"


class SystemFolder(models.TextChoices):
    QUERIES = "queries", "Queries"
    USER_DATA = "usr_data", "User data"
    QUERY_HOME = "query_home", "User query library"
    USER_HOME = "user_home", "User workspace"


ROOT_FOLDERS = (SystemFolder.QUERIES, SystemFolder.USER_DATA)
HOME_FOLDERS = (SystemFolder.QUERY_HOME, SystemFolder.USER_HOME)


def default_quota():
    return getattr(settings, "DRIVE_DEFAULT_QUOTA_BYTES", 5 * 1024 ** 3)


class StorageQuota(models.Model):
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="drive_quota",
    )
    limit_bytes = models.PositiveBigIntegerField(default=default_quota)
    used_bytes = models.PositiveBigIntegerField(default=0, editable=False)
    history_used_bytes = models.PositiveBigIntegerField(default=0, editable=False)

    def __str__(self):
        return f"Drive quota for {self.owner}"


class Entry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="drive_entries",
    )
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.CASCADE, related_name="children",
    )
    section = models.CharField(max_length=12)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    system_folder = models.CharField(max_length=10, choices=SystemFolder.choices, blank=True, editable=False)
    name = models.CharField(max_length=160)
    name_key = models.CharField(max_length=480, editable=False)
    dialect = models.CharField(max_length=24, blank=True)
    blob_id = models.UUIDField(null=True, blank=True, editable=False)
    size = models.PositiveBigIntegerField(default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(system_folder="", owner__isnull=False)
                | Q(system_folder__in=ROOT_FOLDERS, owner__isnull=True, parent__isnull=True, kind=Kind.FOLDER)
                | Q(system_folder__in=HOME_FOLDERS, owner__isnull=False, parent__isnull=False, kind=Kind.FOLDER),
                name="drive_system_folder_shape",
            ),
            models.UniqueConstraint(
                fields=("system_folder",), condition=Q(system_folder__in=ROOT_FOLDERS),
                name="drive_unique_system_root",
            ),
            models.UniqueConstraint(
                fields=("owner", "system_folder"), condition=Q(system_folder__in=HOME_FOLDERS),
                name="drive_unique_workspace_home",
            ),
            models.UniqueConstraint(
                fields=("owner", "section", "name_key"),
                condition=Q(parent__isnull=True), name="drive_unique_root_name",
            ),
            models.UniqueConstraint(
                fields=("parent", "name_key"),
                condition=Q(parent__isnull=False), name="drive_unique_child_name",
            ),
            models.CheckConstraint(
                condition=Q(kind=Kind.FOLDER, blob_id__isnull=True, size=0)
                | Q(kind__in=(Kind.FILE, Kind.SQL, Kind.DIAGRAM), blob_id__isnull=False),
                name="drive_entry_shape",
            ),
        ]
        indexes = [models.Index(fields=("section", "parent"), name="drive_section_parent")]

    def __str__(self):
        return self.name


class WorkspaceAssignment(models.Model):
    member = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workspace_assignment",
    )
    supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workspace_members",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(member=models.F("supervisor")), name="drive_workspace_distinct_usrs"),
        ]


class FileVersion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    author = models.CharField(max_length=150, blank=True)
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="drive_file_versions",
    )
    created_at = models.DateTimeField()
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)
    blob_id = models.UUIDField(unique=True, editable=False)
    size = models.PositiveBigIntegerField(editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("entry", "number"), name="drive_unique_file_version"),
            models.UniqueConstraint(
                fields=("entry",), condition=Q(archived_at__isnull=True), name="drive_one_current_version",
            ),
        ]


class TransferState(models.TextChoices):
    PUBLISHING = "publishing", "Publishing"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"


class TransferReceipt(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    token = models.UUIDField()
    operation = models.CharField(max_length=6, blank=True)
    state = models.CharField(max_length=10, choices=TransferState.choices)
    result = models.JSONField(null=True)
    status_code = models.PositiveSmallIntegerField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("actor", "token"), name="drive_unique_transfer_token"),
        ]


class GrantBasis(models.TextChoices):
    OWNER = "owner", "Owner"
    SUPER = "super", "Super admin"
    SECTION = "section", "Section administrator"
    SHARED = "shared", "Delegated access"


class Share(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE,
        related_name="drive_shares",
    )
    group = models.ForeignKey(
        "auth.Group", null=True, blank=True, on_delete=models.CASCADE, related_name="drive_shares",
    )
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="issued_drive_shares",
    )
    basis = models.CharField(max_length=8, choices=GrantBasis.choices)
    source = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.CASCADE, related_name="delegated_shares",
    )
    section_authority = models.ForeignKey(
        "organization.SectionAssignment", null=True, blank=True, on_delete=models.CASCADE,
        related_name="drive_shares",
    )
    permissions = models.JSONField()
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(user__isnull=False, group__isnull=True)
                | Q(user__isnull=True, group__isnull=False), name="drive_share_single_principal",
            ),
            models.CheckConstraint(
                condition=Q(basis=GrantBasis.SHARED, source__isnull=False, section_authority__isnull=True,
                            group__isnull=True)
                | Q(basis=GrantBasis.SECTION, source__isnull=True, section_authority__isnull=False)
                | Q(basis=GrantBasis.SUPER, source__isnull=True, section_authority__isnull=True)
                | Q(basis=GrantBasis.OWNER, source__isnull=True),
                name="drive_share_valid_basis",
            ),
        ]
        indexes = [
            models.Index(fields=("user", "entry"), name="drive_share_user_entry"),
            models.Index(fields=("group", "entry"), name="drive_share_group_entry"),
        ]
