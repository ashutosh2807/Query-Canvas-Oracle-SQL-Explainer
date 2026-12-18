"""Provision Drive's managed namespaces and assign direct workspace supervisors."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from organization.access import has_account, manageable_sections

from .models import DRIVE_SECTION, HOME_FOLDERS, Entry, Kind, SystemFolder, WorkspaceAssignment
from .services import DriveError, validate_name


WORKSPACE_FOLDERS = {
    "queries": (SystemFolder.QUERIES, SystemFolder.QUERY_HOME),
    "user_data": (SystemFolder.USER_DATA, SystemFolder.USER_HOME),
}


def can_manage_workspaces(user):
    return bool(manageable_sections(user))


def _create_root(role):
    return Entry.objects.get_or_create(system_folder=role, defaults={
        "section": DRIVE_SECTION, "kind": Kind.FOLDER, "name": role.value, "name_key": role.value,
    })[0]


def _workspace_name(user, parent):
    try:
        name = validate_name(user.get_username())
    except DriveError:
        name = f"account-{user.pk}"
    if Entry.objects.filter(parent=parent, name_key=name.casefold()).exists():
        name = f"{name[:125]} [account {user.pk}]"
    return name


def _create_home(role, user, parent):
    name = _workspace_name(user, parent)
    return Entry.objects.get_or_create(owner=user, system_folder=role, defaults={
        "section": DRIVE_SECTION, "kind": Kind.FOLDER, "parent": parent,
        "name": name, "name_key": name.casefold(),
    })[0]


def workspace_folders(user):
    """Return the managed roots and personal directories, creating missing rows once."""
    folders = {
        entry.system_folder: entry for entry in Entry.objects.filter(
            system_folder__in=HOME_FOLDERS, owner=user,
        ).select_related("parent")
    }
    for home in tuple(folders.values()):
        parent = home.parent
        folders[parent.system_folder] = parent
    for namespace_role, home_role in WORKSPACE_FOLDERS.values():
        if home_role not in folders:
            with transaction.atomic():
                namespace = _create_root(namespace_role)
                folders[namespace_role] = namespace
                folders[home_role] = _create_home(home_role, user, namespace)
    return (
        {key: folders[roles[0]] for key, roles in WORKSPACE_FOLDERS.items()},
        {key: folders[roles[1]] for key, roles in WORKSPACE_FOLDERS.items()},
    )


@transaction.atomic
def assign_supervisor(actor, *, member, supervisor):
    if not can_manage_workspaces(actor):
        raise PermissionDenied("A workspace administrator is required to change assignments.")
    if supervisor is None:
        WorkspaceAssignment.objects.filter(member=member).delete()
        return None
    if not has_account(member) or not has_account(supervisor) or supervisor.pk == member.pk:
        raise ValidationError("Choose two different active accounts.")
    people = list(get_user_model().objects.select_for_update().filter(
        pk__in=(member.pk, supervisor.pk), is_active=True,
    ).order_by("pk"))
    if len(people) != 2:
        raise ValidationError("Choose two different active accounts.")
    if WorkspaceAssignment.objects.filter(member=supervisor).exists():
        raise ValidationError("An assigned member cannot supervise another workspace.")
    if WorkspaceAssignment.objects.filter(supervisor=member).exists():
        raise ValidationError("Remove this account's supervised members before assigning it a supervisor.")
    assignment, _ = WorkspaceAssignment.objects.update_or_create(member=member, defaults={
        "supervisor": supervisor, "assigned_by": actor,
    })
    workspace_folders(member)
    return assignment
