from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


MIN_AUTOSAVE_DELAY = 250
MAX_AUTOSAVE_DELAY = 60_000
DEFAULT_AUTOSAVE_DELAY = 1000


class AutosaveMode(models.TextChoices):
    OFF = "off", "Off"
    AFTER_DELAY = "after_delay", "After delay"
    ON_FOCUS_CHANGE = "on_focus_change", "On editor focus change"
    ON_WINDOW_CHANGE = "on_window_change", "On window or tab change"


class EditorPreferences(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    mode = models.CharField(max_length=16, choices=AutosaveMode.choices, default=AutosaveMode.OFF)
    delay_ms = models.PositiveIntegerField(
        default=DEFAULT_AUTOSAVE_DELAY,
        validators=[MinValueValidator(MIN_AUTOSAVE_DELAY), MaxValueValidator(MAX_AUTOSAVE_DELAY)],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(mode__in=AutosaveMode.values), name="org_editor_autosave_mode"),
            models.CheckConstraint(
                condition=Q(delay_ms__gte=MIN_AUTOSAVE_DELAY, delay_ms__lte=MAX_AUTOSAVE_DELAY),
                name="org_editor_autosave_delay",
            ),
        ]


class Section(models.TextChoices):
    QUERY = "query", "QueryCanvas"
    DESIGNER = "designer", "Workflow Designer"
    FLOW = "flow", "Flow Manager"
    BI = "bi", "Business Intelligence"


class Role(models.TextChoices):
    MEMBER = "member", "Member"
    STEWARD = "steward", "BI Data Steward"
    ADMIN = "admin", "Section Admin"


class SectionAssignment(models.Model):
    section = models.CharField(max_length=12, choices=Section.choices)
    role = models.CharField(max_length=12, choices=Role.choices)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE,
        related_name="section_assignments",
    )
    group = models.ForeignKey(
        "auth.Group", null=True, blank=True, on_delete=models.CASCADE,
        related_name="section_assignments",
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="issued_section_assignments",
    )
    authority = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.CASCADE, related_name="delegated_assignments",
    )
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="revoked_section_assignments",
    )

    class Meta:
        ordering = ("section", "-created_at", "-pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(user__isnull=False, group__isnull=True) | Q(user__isnull=True, group__isnull=False),
                name="org_assignment_single_principal",
            ),
            models.CheckConstraint(
                condition=Q(section__in=Section.values) & Q(role__in=Role.values),
                name="org_assignment_valid_scope_role",
            ),
            models.CheckConstraint(
                condition=~Q(role=Role.STEWARD) | Q(section=Section.BI),
                name="org_steward_bi_only",
            ),
            models.CheckConstraint(
                condition=Q(authority__isnull=True) | Q(user__isnull=False, role__in=(Role.MEMBER, Role.STEWARD)),
                name="org_delegation_bounded_role",
            ),
        ]
        indexes = [
            models.Index(fields=("user", "section"), name="org_assignment_user_scope"),
            models.Index(fields=("group", "section"), name="org_assignment_group_scope"),
        ]

    @property
    def principal_name(self):
        if self.user_id:
            return self.user.get_username()
        return self.group.name

    def __str__(self):
        return f"{self.principal_name}: {self.get_role_display()} · {self.get_section_display()}"
