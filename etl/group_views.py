"""Job groups: the board page, group editing, scheduling and run control."""

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_GET, require_POST

from organization.access import can_manage
from organization.models import Section

from .groups import (
    GroupError, cancel_group_run, group_data, group_run_data, resume_group_run, save_group, save_group_schedule,
    start_group_run,
)
from .models import Flow, JobGroup, JobGroupRun
from .views import flow_access, json_errors, payload, report_day


def _board_payload():
    groups = [group_data(group) for group in JobGroup.objects.prefetch_related("items__flow").order_by("priority", "name")]
    grouped = {str(item.flow_id) for group in JobGroup.objects.prefetch_related("items") for item in group.items.all()}
    flows = [
        {"id": str(flow.pk), "name": flow.name, "revision": flow.revision_number, "priority": flow.priority,
         "profile": flow.profile}
        for flow in Flow.objects.order_by("priority", "name")
    ]
    recent = [
        {"id": str(run.pk), "group": run.group.name, "status": run.status, "report_date": run.report_date,
         "trigger": run.trigger, "created_at": run.created_at, "finished_at": run.finished_at,
         "url": reverse("etl:group_run", args=[run.pk])}
        for run in JobGroupRun.objects.select_related("group").order_by("-created_at")[:25]
    ]
    return {"groups": groups, "flows": flows, "grouped": sorted(grouped), "recent": recent}


@flow_access
@require_GET
def groups_board(request):
    # Members can read the board; every edit below stays admin-only.
    return render(request, "etl/groups.html", {
        "section": Section.FLOW, "board_data": _board_payload(), "can_manage": can_manage(request.user, Section.FLOW),
    })


@flow_access
@require_http_methods(["GET", "POST"])
@json_errors
def groups_collection(request):
    """GET lists the board; POST (administrators) creates a group."""
    if request.method != "POST":
        return JsonResponse(_board_payload())
    if request.method == "POST" and not can_manage(request.user, Section.FLOW):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("A Flow Manager administrator can create job groups.")
    group = save_group(request.user, payload(request))
    return JsonResponse(group_data(group), status=201)


@flow_access
@require_GET
def group_detail(request, group_id):
    return JsonResponse(group_data(get_object_or_404(JobGroup, pk=group_id)))


@flow_access(manage=True)
@require_POST
@json_errors
def group_edit(request, group_id):
    group = get_object_or_404(JobGroup, pk=group_id)
    group = save_group(request.user, payload(request), group=group, expected=payload(request).get("updated_at"))
    return JsonResponse(group_data(group))


@flow_access(manage=True)
@require_POST
@json_errors
def group_schedule(request, group_id):
    group = get_object_or_404(JobGroup, pk=group_id)
    group = save_group_schedule(request.user, group, payload(request), expected=payload(request).get("updated_at"))
    return JsonResponse(group_data(group))


@flow_access(manage=True)
@require_POST
@json_errors
def group_delete(request, group_id):
    group = get_object_or_404(JobGroup, pk=group_id)
    if JobGroupRun.objects.filter(group=group, status__in=("queued", "running")).exists():
        raise GroupError("Cancel the running group before deleting it.")
    # Runs keep the group for audit: a group with history is disabled, not erased.
    history = JobGroupRun.objects.filter(group=group).count()
    if history:
        raise GroupError(
            f"This group has {history} run{'s' if history != 1 else ''} in its history, so it cannot be deleted. "
            "Untick its schedule to stop it running, or remove its jobs."
        )
    group.delete()
    return JsonResponse({"deleted": str(group.pk)})


@flow_access(manage=True)
@require_POST
@json_errors
def group_run_create(request, group_id):
    group = get_object_or_404(JobGroup, pk=group_id)
    data = payload(request)
    day = report_day(data.get("report_date"), timezone.localdate())
    run = start_group_run(group, request.user, report_date=day, inputs=data.get("inputs") or {})
    return JsonResponse({"id": str(run.pk), "url": reverse("etl:group_run", args=[run.pk])}, status=202)


@flow_access
@require_GET
def group_run_page(request, run_id):
    run = get_object_or_404(JobGroupRun.objects.select_related("group"), pk=run_id)
    return render(request, "etl/group_run.html", {
        "section": Section.FLOW, "run": run, "run_data": group_run_data(run),
        "can_manage": can_manage(request.user, Section.FLOW),
    })


@flow_access
@require_GET
def group_run_status(request, run_id):
    return JsonResponse(group_run_data(get_object_or_404(JobGroupRun, pk=run_id)))


@flow_access(manage=True)
@require_POST
@json_errors
def group_run_cancel(request, run_id):
    run = cancel_group_run(get_object_or_404(JobGroupRun, pk=run_id), request.user)
    return JsonResponse(group_run_data(run))


@flow_access(manage=True)
@require_POST
@json_errors
def group_run_resume(request, run_id):
    previous = get_object_or_404(JobGroupRun, pk=run_id)
    data = payload(request)
    order = data.get("from_order")
    if order is not None and (isinstance(order, bool) or not isinstance(order, int) or not 1 <= order <= 200):
        raise GroupError("Choose the job to resume from.")
    run = resume_group_run(previous, request.user, order)
    return JsonResponse({"id": str(run.pk), "url": reverse("etl:group_run", args=[run.pk])}, status=202)
