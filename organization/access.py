"""Server-side section and delegation policy for the organization."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from .models import Role, Section, SectionAssignment


PUBLIC_SECTIONS = frozenset({Section.QUERY, Section.DESIGNER})


def has_account(user):
    return bool(user and user.is_authenticated and user.is_active)


def is_super_admin(user):
    return has_account(user) and user.is_superuser


def active_assignments(now=None):
    """Resolve current grants and discard grants whose issuing authority ended."""
    now = now or timezone.now()
    memberships = get_user_model().groups.through.objects.filter(
        user_id=OuterRef("issued_by_id"), group_id=OuterRef("authority__group_id"),
    )
    return (
        SectionAssignment.objects.alias(issuer_group_member=Exists(memberships))
        .filter(revoked_at__isnull=True)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .filter(
            Q(authority__isnull=True)
            | (
                Q(issued_by__is_active=True, authority__role=Role.ADMIN,
                  authority__section=F("section"), authority__authority__isnull=True,
                  authority__revoked_at__isnull=True)
                & (Q(authority__expires_at__isnull=True) | Q(authority__expires_at__gt=now))
                & (Q(authority__user_id=F("issued_by_id")) | Q(issuer_group_member=True))
            )
        )
    )


def _assignments_for(user, now=None):
    if not has_account(user):
        return SectionAssignment.objects.none()
    return active_assignments(now).filter(Q(user=user) | Q(group_id__in=user.groups.values("pk")))


def visible_sections(user):
    if is_super_admin(user):
        return tuple(Section.values)
    assigned = set(_assignments_for(user).values_list("section", flat=True))
    return tuple(section for section in Section.values if section in PUBLIC_SECTIONS or section in assigned)


def manageable_sections(user):
    if is_super_admin(user):
        return tuple(Section.values)
    assigned = set(_assignments_for(user).filter(role=Role.ADMIN).values_list("section", flat=True))
    return tuple(section for section in Section.values if section in assigned)


def can_access(user, section):
    if section not in Section.values:
        return False
    return section in PUBLIC_SECTIONS or is_super_admin(user) or _assignments_for(user).filter(section=section).exists()


def can_manage(user, section):
    if section not in Section.values:
        return False
    return is_super_admin(user) or _assignments_for(user).filter(section=section, role=Role.ADMIN).exists()


def can_analyze_procedures(user, managed=None):
    if not has_account(user):
        return False
    sections = manageable_sections(user) if managed is None else managed
    return Section.QUERY in sections or Section.FLOW in sections


def can_manage_bi_data(user):
    return is_super_admin(user) or _assignments_for(user).filter(
        section=Section.BI, role__in=(Role.ADMIN, Role.STEWARD),
    ).exists()


def management_authority(user, section, now=None):
    """Prefer the manager grant with the latest end date."""
    return (
        _assignments_for(user, now)
        .filter(section=section, role=Role.ADMIN)
        .order_by(F("expires_at").desc(nulls_first=True), "pk")
        .first()
    )


@transaction.atomic
def issue_assignment(issuer, *, section, role, user=None, group=None, expires_at=None):
    if section not in Section.values or role not in Role.values:
        raise ValidationError("Choose an available section and role.")
    if role == Role.STEWARD and section != Section.BI:
        raise ValidationError("Data stewardship is available only for Business Intelligence.")
    if (user is None) == (group is None):
        raise ValidationError("Choose one account or one group.")
    if user is not None and not user.is_active:
        raise ValidationError("The account is inactive.")
    now = timezone.now()
    if expires_at is not None and (timezone.is_naive(expires_at) or expires_at <= now):
        raise ValidationError("Choose an expiry in the future.")
    authority = None
    if not is_super_admin(issuer):
        authority = management_authority(issuer, section, now)
        if authority is None or role == Role.ADMIN or group is not None or user == issuer:
            raise PermissionDenied("Your role cannot grant this access.")
        if authority.expires_at:
            if expires_at and expires_at > authority.expires_at:
                raise ValidationError("Access cannot extend past your section admin assignment.")
            expires_at = expires_at or authority.expires_at
    return SectionAssignment.objects.get_or_create(
        section=section, role=role, user=user, group=group, issued_by=issuer,
        authority=authority, expires_at=expires_at, revoked_at=None,
    )[0]


def can_revoke(issuer, assignment, managed=None):
    if assignment.revoked_at:
        return False
    if is_super_admin(issuer):
        return True
    return (
        has_account(issuer)
        and assignment.issued_by_id == issuer.pk
        and assignment.authority_id is not None
        and assignment.role in (Role.MEMBER, Role.STEWARD)
        and (can_manage(issuer, assignment.section) if managed is None else assignment.section in managed)
    )


@transaction.atomic
def revoke_assignment(issuer, assignment):
    if not can_revoke(issuer, assignment):
        raise PermissionDenied("Your role cannot revoke this assignment.")
    assignment.revoked_at = timezone.now()
    assignment.revoked_by = issuer
    assignment.save(update_fields=("revoked_at", "revoked_by"))
