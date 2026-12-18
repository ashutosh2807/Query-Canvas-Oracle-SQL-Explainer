"""Resolve file permissions and enforce bounded sharing."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from organization.access import (
    PUBLIC_SECTIONS, active_assignments, can_manage_bi_data, is_super_admin, manageable_sections,
    management_authority, visible_sections,
)
from organization.models import Section

from .models import DRIVE_SECTION, HOME_FOLDERS, ROOT_FOLDERS, Entry, GrantBasis, Share, WorkspaceAssignment
from .services import DriveError, lock_directory


PERMISSIONS = frozenset({"view", "edit", "download", "delete", "delegate"})
MANAGER_PERMISSIONS = PERMISSIONS | {"move"}
MAX_DELEGATIONS = 8
UNSCOPED_DRIVE_SECTIONS = PUBLIC_SECTIONS | {DRIVE_SECTION}


class DrivePolicy:
    def __init__(self, user):
        self.user = user
        self.now = timezone.now()
        self.sections = visible_sections(user)
        self.own_sections = (*self.sections, DRIVE_SECTION)
        self.managed = manageable_sections(user)
        self.super_admin = is_super_admin(user)
        self.bi_data_steward = Section.BI not in self.managed and can_manage_bi_data(user)
        self.entries = {}
        self.ancestors = {}
        self._groups = {}
        self._validity = {}
        self._authority_ids = {}
        self._principal_grants = None
        self._workspace_members = None

    def remember(self, entries):
        for entry in entries:
            self.entries[entry.pk] = entry

    def get_entry(self, entry_id):
        if entry_id not in self.entries:
            self.entries[entry_id] = Entry.objects.filter(pk=entry_id).select_related("owner").first()
        return self.entries[entry_id]

    def group_ids(self, user):
        if user.pk not in self._groups:
            self._groups[user.pk] = set(user.groups.values_list("pk", flat=True))
        return self._groups[user.pk]

    def lineage(self, entry):
        entry_id = entry.pk
        if entry_id not in self.ancestors:
            self.remember([entry])
            path = []
            seen = set()
            while entry is not None and entry.pk not in seen:
                path.append(entry)
                seen.add(entry.pk)
                entry = self.get_entry(entry.parent_id) if entry.parent_id else None
            self.ancestors[entry_id] = path
        return self.ancestors[entry_id]

    @property
    def principal_grants(self):
        if self._principal_grants is None:
            self._principal_grants = list(
                Share.objects.filter(Q(user=self.user) | Q(group_id__in=self.group_ids(self.user)))
                .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=self.now))
                .select_related("entry", "granted_by")
            )
            self.remember(share.entry for share in self._principal_grants)
        return self._principal_grants

    def is_manager(self, entry):
        if entry.system_folder:
            return False
        if self.workspace_home(entry):
            return self.super_admin or (entry.owner_id == self.user.pk and entry.section in self.own_sections)
        return (
            self.super_admin or entry.section in self.managed
            or (entry.owner_id == self.user.pk and entry.section in self.own_sections)
        )

    def workspace_home(self, entry):
        """Only personal Drive files acquire the workspace hierarchy's permissions."""
        if entry.section != DRIVE_SECTION or entry.owner_id is None:
            return None
        return next((
            row for row in self.lineage(entry)
            if row.system_folder in HOME_FOLDERS and row.owner_id == entry.owner_id
        ), None)

    def can_read_workspace(self, owner_id):
        if owner_id == self.user.pk or self.super_admin or self.managed:
            return True
        return owner_id in self.workspace_member_ids()

    def workspace_member_ids(self):
        if self._workspace_members is None:
            assignments = list(WorkspaceAssignment.objects.filter(
                Q(member=self.user) | Q(supervisor=self.user),
            ).values_list("member_id", flat=True))
            self._workspace_members = set() if self.user.pk in assignments else set(assignments)
        return self._workspace_members

    def sharing_lineage(self, entry):
        domain = UNSCOPED_DRIVE_SECTIONS if entry.section in UNSCOPED_DRIVE_SECTIONS else {entry.section}
        for row in self.lineage(entry):
            if row.section not in domain:
                break
            yield row

    def principal_matches(self, share, user):
        return user.is_active and (share.user_id == user.pk or share.group_id in self.group_ids(user))

    def active(self, share, depth=0):
        if depth > MAX_DELEGATIONS:
            return False
        if share.pk not in self._validity:
            self._validity[share.pk] = self._check_share(share, depth)
        return self._validity[share.pk]

    def _check_share(self, share, depth):
        if (share.expires_at and share.expires_at <= self.now) or not share.granted_by.is_active:
            return False
        entry = self.get_entry(share.entry_id)
        if entry is None:
            return False
        if share.basis == GrantBasis.OWNER:
            return share.granted_by_id == entry.owner_id and (
                entry.section in UNSCOPED_DRIVE_SECTIONS or self.authority_is_live(share, entry.section)
            )
        if share.basis == GrantBasis.SUPER:
            return is_super_admin(share.granted_by)
        if share.basis == GrantBasis.SECTION:
            return self.authority_is_live(share, entry.section, admin_only=True)
        if share.basis != GrantBasis.SHARED:
            return False
        source = share.source
        return (
            source is not None
            and source.entry_id in {row.pk for row in self.sharing_lineage(entry)}
            and "delegate" in source.permissions
            and set(share.permissions) < set(source.permissions)
            and self.principal_matches(source, share.granted_by)
            and self.active(source, depth + 1)
        )

    def authority_is_live(self, share, section, admin_only=False):
        if share.granted_by_id not in self._authority_ids:
            self._authority_ids[share.granted_by_id] = {
                pk: (scope, role) for pk, scope, role in active_assignments(self.now)
                .filter(Q(user_id=share.granted_by_id) | Q(group_id__in=self.group_ids(share.granted_by)))
                .values_list("pk", "section", "role")
            }
        scope, role = self._authority_ids[share.granted_by_id].get(share.section_authority_id, (None, None))
        return scope == section and (not admin_only or role == "admin")

    def grants_for(self, entry):
        path = {row.pk for row in self.sharing_lineage(entry)}
        return [share for share in self.principal_grants if share.entry_id in path and self.active(share)]

    def permissions(self, entry):
        if entry.system_folder in ROOT_FOLDERS:
            return {"view"}
        if entry.system_folder in HOME_FOLDERS:
            if entry.owner_id == self.user.pk or self.super_admin:
                return {"view", "download", "edit"}
            return {"view", "download"} if self.can_read_workspace(entry.owner_id) else set()
        if self.is_manager(entry):
            return MANAGER_PERMISSIONS
        granted = {"view", "edit", "download"} if self.bi_data_steward and entry.section == Section.BI else set()
        if self.workspace_home(entry) and self.can_read_workspace(entry.owner_id):
            granted.update(("view", "download"))
        for share in self.grants_for(entry):
            granted.update(share.permissions)
        return granted

    def require(self, entry, permission="view"):
        if entry is None:
            raise DriveError("That item was not found.", 404)
        allowed = self.permissions(entry)
        if "view" not in allowed:
            raise DriveError("That item was not found.", 404)
        if permission not in allowed:
            raise DriveError("Your access does not allow this action.", 403)
        return entry

    def can_revoke(self, share):
        return self.is_manager(share.entry) or share.granted_by_id == self.user.pk


def expiry_from_input(value):
    if value in (None, ""):
        return None
    try:
        result = parse_datetime(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise DriveError("Choose a valid expiration date.") from exc
    if result is None:
        raise DriveError("Choose a valid expiration date.")
    if timezone.is_naive(result):
        result = timezone.make_aware(result)
    if result <= timezone.now():
        raise DriveError("The expiration date must be in the future.")
    return result


def parse_permissions(value):
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise DriveError("Choose at least one file permission.")
    chosen = set(value)
    if not chosen <= PERMISSIONS:
        raise DriveError("Choose valid file permissions.")
    return sorted(chosen | {"view"})


def share_principal(data):
    username, group_name = data.get("username"), data.get("group")
    if any(value is not None and not isinstance(value, str) for value in (username, group_name)):
        raise DriveError("Choose a valid username or group.")
    if (not username) == (not group_name):
        raise DriveError("Choose either a username or a group.")
    if username:
        user = get_user_model().objects.filter(username__iexact=username, is_active=True)
        if user.count() != 1:
            raise DriveError("Choose an existing active account.")
        return user.first(), None
    group = Group.objects.filter(name=group_name).first()
    if group is None:
        raise DriveError("Choose an existing group.")
    return None, group


def bounded_expiry(requested, ceiling):
    if requested and ceiling and requested > ceiling:
        raise DriveError("Shared access cannot outlast the permission used to share it.")
    return requested or ceiling


@transaction.atomic
def issue_share(policy, entry, data):
    lock_directory(entry.owner_id)
    policy.require(entry, "delegate")
    permissions = parse_permissions(data.get("permissions"))
    user, group = share_principal(data)
    requested_expiry = expiry_from_input(data.get("expires_at"))
    if user and user.pk in {policy.user.pk, entry.owner_id}:
        raise DriveError("Choose another account.")
    source = authority = None
    if is_super_admin(policy.user):
        basis = GrantBasis.SUPER
    elif entry.owner_id == policy.user.pk and entry.section in policy.own_sections:
        basis = GrantBasis.OWNER
        if entry.section not in UNSCOPED_DRIVE_SECTIONS:
            authority = (
                active_assignments(policy.now).filter(section=entry.section)
                .filter(Q(user=policy.user) | Q(group_id__in=policy.group_ids(policy.user)))
                .order_by(F("expires_at").desc(nulls_first=True), "pk").first()
            )
            if authority is None:
                raise DriveError("Your workspace assignment is no longer active.", 403)
            requested_expiry = bounded_expiry(requested_expiry, authority.expires_at)
    else:
        authority = management_authority(policy.user, entry.section)
        if authority:
            basis = GrantBasis.SECTION
            requested_expiry = bounded_expiry(requested_expiry, authority.expires_at)
        else:
            basis = GrantBasis.SHARED
            if group:
                raise DriveError("Delegated access can only be shared with one account.", 403)
            wanted = set(permissions)
            candidates = [
                share for share in policy.grants_for(entry)
                if "delegate" in share.permissions and wanted < set(share.permissions)
                and (not requested_expiry or not share.expires_at or requested_expiry <= share.expires_at)
            ]
            if not candidates:
                raise DriveError("You can share only a narrower set of permissions within your access period.", 403)
            source = max(candidates, key=lambda row: (row.expires_at is None, row.expires_at or policy.now))
            requested_expiry = bounded_expiry(requested_expiry, source.expires_at)

    return Share.objects.get_or_create(
        entry=entry, user=user, group=group, granted_by=policy.user, basis=basis, source=source,
        section_authority=authority, permissions=permissions, expires_at=requested_expiry,
    )[0]
