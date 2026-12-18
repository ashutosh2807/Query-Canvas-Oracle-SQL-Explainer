from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from drive.models import default_quota
from drive.services import lock_directory, quota_values

from .access import active_assignments, can_revoke, is_super_admin, issue_assignment, manageable_sections, revoke_assignment
from .editor_preferences import get_editor_preferences
from .forms import AssignmentForm, EditorPreferencesForm, QuotaLimitForm, WorkspaceAssignmentForm
from .models import EditorPreferences, Section, SectionAssignment


@login_required
@require_http_methods(["GET", "HEAD"])
def settings(request):
    return render(request, "organization/settings.html", {"settings_tab": "workspace"})


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def workspaces(request):
    from drive.models import WorkspaceAssignment
    from drive.workspaces import assign_supervisor, can_manage_workspaces

    if not can_manage_workspaces(request.user):
        raise PermissionDenied("Administrator access is required to manage workspace supervision.")
    form = WorkspaceAssignmentForm()
    if request.method == "POST":
        action = request.POST.get("action", "assign")
        if action not in {"assign", "remove"}:
            return HttpResponseBadRequest("Choose Assign or Remove.")
        removing = action == "remove"
        form = WorkspaceAssignmentForm(request.POST, removing=removing)
        if form.is_valid():
            member = form.cleaned_data["member"]
            try:
                assign_supervisor(request.user, member=member, supervisor=form.cleaned_data.get("supervisor"))
            except ValidationError as error:
                form.add_error(None, error)
            else:
                message = "Workspace access removed." if removing else "Workspace supervisor assigned."
                messages.success(request, message)
                return redirect("organization:workspaces")

    assigned = WorkspaceAssignment.objects.select_related("member", "supervisor").order_by("member__username", "pk")
    search = request.GET.get("q", "").strip()[:150]
    if search:
        assigned = assigned.filter(Q(member__username__icontains=search) | Q(supervisor__username__icontains=search))
    return render(request, "organization/workspaces.html", {
        "settings_tab": "workspaces",
        "workspace_form": form,
        "workspace_search": search,
        "workspace_assignments": Paginator(assigned, 30).get_page(request.GET.get("page")),
    })


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def editor(request):
    form = EditorPreferencesForm(
        request.POST if request.method == "POST" else None,
        initial=get_editor_preferences(request.user),
    )
    if request.method == "POST" and form.is_valid():
        if form.has_changed():
            EditorPreferences.objects.update_or_create(user=request.user, defaults=form.cleaned_data)
            messages.success(request, "Editor settings saved.")
        return redirect("organization:editor")
    return render(request, "organization/editor.html", {"settings_tab": "editor", "editor_form": form})


@login_required
@require_http_methods(["GET", "HEAD"])
def storage(request):
    account_page = None
    accounts = []
    query = request.GET.get("q", "").strip()[:150]
    default = default_quota()
    if is_super_admin(request.user):
        model = get_user_model()
        owners = model.objects.select_related("drive_quota").order_by(model.USERNAME_FIELD, "pk")
        if query:
            owners = owners.filter(**{f"{model.USERNAME_FIELD}__icontains": query})
        account_page = Paginator(owners, 25).get_page(request.GET.get("page"))
        for owner in account_page:
            quota = getattr(owner, "drive_quota", None)
            accounts.append({
                "owner": owner,
                "used": quota.used_bytes if quota else 0,
                "limit": quota.limit_bytes if quota else default,
                "custom_limit": quota is not None and quota.limit_bytes != default,
            })
    own_quota = quota_values(request.user.pk)
    return render(request, "organization/storage.html", {
        "settings_tab": "storage",
        "own_quota": own_quota,
        "own_usage_meter": min(own_quota["used"], max(own_quota["limit"], 1)),
        "accounts": accounts,
        "account_page": account_page,
        "account_query": query,
        "may_manage_quotas": is_super_admin(request.user),
    })


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def quota(request, owner_id):
    if not is_super_admin(request.user):
        raise PermissionDenied("Super-admin access is required to update quotas.")
    owner = get_object_or_404(get_user_model(), pk=owner_id)
    usage = quota_values(owner.pk)
    form = QuotaLimitForm(request.POST if request.method == "POST" else None,
                          initial={"limit_bytes": usage["limit"]})
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            account_quota = lock_directory(owner.pk)
            account_quota.limit_bytes = form.cleaned_data["limit_bytes"]
            account_quota.save(update_fields=("limit_bytes",))
        messages.success(request, f"Storage limit updated for {owner.get_username()}.")
        return redirect("organization:quota", owner_id=owner.pk)
    return render(request, "organization/quota.html", {
        "settings_tab": "storage",
        "quota_owner": owner,
        "quota_usage": usage,
        "quota_form": form,
    })


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def access(request):
    sections = manageable_sections(request.user)
    if not sections:
        raise PermissionDenied("Section admin access is required.")
    assignments = SectionAssignment.objects.filter(section__in=sections).select_related(
        "user", "group", "issued_by", "authority",
    )
    form = AssignmentForm(request.user, sections)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "grant":
            form = AssignmentForm(request.user, sections, request.POST)
            if form.is_valid():
                data = form.cleaned_data
                try:
                    issue_assignment(
                        request.user, section=data["section"], role=data["role"],
                        user=data.get("user"), group=data.get("group"), expires_at=data["expires_at"],
                    )
                except ValidationError as error:
                    form.add_error(None, error)
                else:
                    messages.success(request, "Section access granted.")
                    return redirect("organization:access")
        elif action == "revoke":
            pk = request.POST.get("assignment", "")
            try:
                pk = int(pk)
            except (ValueError, TypeError):
                raise PermissionDenied("Choose an assignment you can revoke.")
            assignment = get_object_or_404(assignments, pk=pk)
            revoke_assignment(request.user, assignment)
            messages.success(request, "Section access revoked.")
            return redirect("organization:access")
        else:
            raise PermissionDenied("Unknown access action.")

    scope = request.GET.get("section", "")
    if scope in sections:
        assignments = assignments.filter(section=scope)
    page = Paginator(assignments, 25).get_page(request.GET.get("page"))
    rows = list(page)
    active = set(active_assignments().filter(pk__in=[row.pk for row in rows]).values_list("pk", flat=True))
    now = timezone.now()
    for row in rows:
        row.may_revoke = can_revoke(request.user, row, sections)
        if row.revoked_at:
            row.status = "Revoked"
        elif row.pk in active:
            row.status = "Active"
        elif row.expires_at and row.expires_at <= now:
            row.status = "Expired"
        else:
            row.status = "Authority ended"
    return render(request, "organization/access.html", {
        "settings_tab": "access",
        "assignment_form": form,
        "assignments": rows,
        "assignment_page": page,
        "managed_sections": [(key, label) for key, label in Section.choices if key in sections],
        "selected_section": scope,
        "is_super_admin": is_super_admin(request.user),
        "organization_timezone": timezone.get_current_timezone_name(),
    })
