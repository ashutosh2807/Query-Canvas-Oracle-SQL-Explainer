"""Flow Manager pages and its authenticated work queue API."""

from datetime import date, time, timedelta
from functools import wraps
import json
import re
from statistics import median
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, F, Window
from django.db.models.functions import RowNumber
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods, require_safe

from drive.line_diff import build_line_diff
from organization.access import can_access, can_manage
from organization.models import Section

from .database_lineage import CATALOG_KINDS, browse_database
from .models import Flow, FlowArtifact, FlowRun, FlowSchedule, FlowTableUse, FlowVisit, MetadataJob
from .oracle import OracleConfigurationError, OracleOperationError, oracle_profiles
from .results import affected_rows_by_run
from .holidays import lookup as holiday_lookup
from .scheduling import ScheduleError, next_occurrence as compute_next, validate_config
from .services import (
    FlowServiceError, current_revision, enqueue, normalized_inputs, publish, schedule_data, schedule_defaults,
    table_parts, walk_steps,
)
from .worker import artifact_data


def flow_access(view=None, *, manage=False):
    def decorator(fn):
        @login_required
        @wraps(fn)
        def wrapped(request, *args, **kwargs):
            check = can_manage if manage else can_access
            if not check(request.user, Section.FLOW):
                raise PermissionDenied("You do not have access to this Flow Manager action.")
            return fn(request, *args, **kwargs)
        return wrapped
    return decorator(view) if view else decorator


def payload(request):
    try:
        data = json.loads(request.body)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise FlowServiceError("Send a valid JSON request.") from error
    if not isinstance(data, dict):
        raise FlowServiceError("Send a JSON object.")
    return data


def json_errors(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except ValueError as error:
            return JsonResponse({"error": str(error)}, status=400)
    return wrapped


def report_day(value, default=None):
    if value in (None, "") and default is not None:
        return default
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise FlowServiceError("Choose a report date.")
    day = date.fromisoformat(value)
    if not 1900 <= day.year <= 9998:
        raise FlowServiceError("Choose a report date from 1900 to 9998.")
    return day


def _dated_attempts(day):
    return FlowRun.objects.filter(report_date=day, parent__isnull=True).order_by("-created_at", "-id")


def _timeline_page(attempts, page_number):
    rows = attempts.select_related("flow", "revision").defer(
        "inputs", "outputs", "revision__definition", "revision__lineage", "revision__dependencies", "revision__resources",
    )
    page = Paginator(rows, 50).get_page(page_number)
    page.object_list = list(page.object_list)
    counts = affected_rows_by_run([run.pk for run in page])
    for run in page:
        run.affected_rows = counts.get(run.pk)
    return page


@flow_access
@require_safe
def dashboard(request):
    today = timezone.localdate()
    try:
        selected = report_day(request.GET.get("date"), today)
    except ValueError:
        selected = today
    tab = request.GET.get("tab", "runs")
    if tab not in {"overview", "flows", "groups", "recent"}:
        tab = "runs"
    attempts = _dated_attempts(selected)
    manager = can_manage(request.user, Section.FLOW)
    from .models import JobGroup

    context = {
        "section": Section.FLOW, "can_manage": manager, "section_manager": manager,
        "selected_date": selected, "today": today, "yesterday": today - timedelta(days=1),
        "tomorrow": today + timedelta(days=1), "previous_date": selected - timedelta(days=1),
        "next_date": selected + timedelta(days=1), "active_tab": tab,
        "flows": _flows_with_schedule_text(),
        "groups": JobGroup.objects.annotate(jobs=Count("items")).order_by("priority", "name") if tab == "groups" else (),
        "recent": FlowVisit.objects.filter(user=request.user).select_related("flow").order_by("-visited_at")[:25],
    }
    if tab == "runs":
        # The run calendar shows planned run days and holidays from the cache.
        from .schedule_views import calendar_holidays, calendar_marks

        context["calendar_marks"] = calendar_marks(selected.year, selected.month)
        context["calendar_holidays"] = calendar_holidays()
        history_id = request.GET.get("attempts")
        if history_id:
            try:
                history_id = UUID(history_id)
            except ValueError as exc:
                raise Http404("Workflow history was not found.") from exc
            flow = get_object_or_404(Flow, pk=history_id)
            history = _timeline_page(attempts.filter(flow=flow), request.GET.get("page"))
            context.update(history_flow=flow, history=history)
        else:
            latest = attempts.annotate(
                attempt_order=Window(
                    expression=RowNumber(), partition_by=[F("flow_id")],
                    order_by=[F("created_at").desc(), F("id").desc()],
                ),
            ).filter(attempt_order=1)
            context["runs"] = _timeline_page(latest, request.GET.get("page"))
            context["timing"] = attempts.filter(status=FlowRun.Status.SUCCEEDED).aggregate(
                avg_runtime_ms=Avg("runtime_ms"),
            )
    return render(request, "etl/dashboard.html", context)


def _record_visit(user, flow):
    FlowVisit.objects.update_or_create(user=user, flow=flow)


def _flows_with_schedule_text():
    """Published jobs for lists, each with a one-line schedule and its next run."""
    from .scheduling import describe

    flows = list(Flow.objects.select_related("schedule").order_by("priority", "name"))
    for flow in flows:
        schedule = getattr(flow, "schedule", None)
        flow.schedule_text = ""
        flow.schedule_warning = ""
        flow.next_run = None
        if schedule and schedule.enabled:
            try:
                flow.schedule_text = describe(schedule_data(schedule))
            except Exception:
                flow.schedule_text = "Scheduled"
            flow.next_run = schedule.next_occurrence_at
            flow.schedule_warning = schedule.warning
    return flows


def _schedule_data(flow):
    if not flow or not hasattr(flow, "schedule"):
        return schedule_defaults()
    return schedule_data(flow.schedule)


def _flow_data(flow=None, revision=None, *, include_history=True):
    revisions = []
    if flow:
        revision = revision or current_revision(flow)
        if include_history:
            revisions = [
                {"number": item.number, "by": item.author.get_username() if item.author else "",
                 "author": item.author.get_username() if item.author else "", "created_at": item.created_at}
                for item in flow.revisions.select_related("author").only(
                    "number", "author__username", "created_at",
                )[:100]
            ]
    return {
        "id": str(flow.pk) if flow else None,
        "name": revision.name if revision else "", "profile": revision.profile if revision else "",
        "revision": revision.number if revision else 0, "revisions": revisions,
        "definition": revision.definition if revision else {"parameters": [], "steps": []},
        "schedule": _schedule_data(flow),
    }


@flow_access
@require_safe
def designer(request, flow_id=None):
    manager = can_manage(request.user, Section.FLOW)
    if not flow_id and not manager:
        raise PermissionDenied("A Flow Manager administrator can create workflows.")
    flow = get_object_or_404(Flow, pk=flow_id) if flow_id else None
    if flow and request.method == "GET":
        _record_visit(request.user, flow)
    data = _flow_data(flow)
    profile_error = ""
    try:
        profiles = oracle_profiles(include_status=True)
    except ValueError as error:
        profiles, profile_error = {}, str(error)
    run_date = None
    if flow and manager and request.GET.get("run_date"):
        try:
            run_date = report_day(request.GET["run_date"])
        except ValueError:
            pass
    data.update({
        "profiles": profiles, "profile_error": profile_error,
        "flows": [{"id": str(item.pk), "name": item.name} for item in Flow.objects.exclude(pk=flow_id)],
        "report_date": (run_date or timezone.localdate()).isoformat(),
        "open_run": run_date is not None, "can_manage": manager,
    })
    return render(request, "etl/designer.html", {
        "section": Section.FLOW, "flow": flow, "editor_data": data, "can_manage": manager,
    })


@flow_access(manage=True)
@require_POST
@json_errors
def flow_create(request):
    data = payload(request)
    revision = publish(request.user, data.get("name"), data.get("profile", ""), data.get("definition"))
    return JsonResponse(_flow_data(revision.flow, revision), status=201)


@flow_access
@require_http_methods(["GET", "POST"])
@json_errors
def flow_detail(request, flow_id):
    flow = get_object_or_404(Flow, pk=flow_id)
    if request.method == "POST":
        if not can_manage(request.user, Section.FLOW):
            raise PermissionDenied("A Flow Manager administrator can publish workflows.")
        data = payload(request)
        revision = publish(
            request.user, data.get("name"), data.get("profile", ""), data.get("definition"),
            flow=flow, expected=data.get("revision"),
        )
        flow = revision.flow
    else:
        selected = request.GET.get("revision")
        revision = get_object_or_404(flow.revisions, number=int(selected)) if selected else current_revision(flow)
    return JsonResponse(_flow_data(flow, revision))


def _require_run_connection(revision, mode):
    if mode not in FlowRun.Mode.values:
        raise FlowServiceError("Choose Execute or Test.")
    profiles = oracle_profiles()
    if revision.profile not in profiles:
        raise FlowServiceError("Configure and select an Oracle connection profile before queueing this workflow.")
    if mode == FlowRun.Mode.TEST and not profiles[revision.profile]["test_available"]:
        raise FlowServiceError("Configure a separate Oracle test connection for this profile.")


@flow_access(manage=True)
@require_POST
@json_errors
def run_create(request, flow_id):
    flow = get_object_or_404(Flow, pk=flow_id)
    revision = current_revision(flow)
    data = payload(request)
    if data.get("revision") not in (None, revision.number):
        raise FlowServiceError("The published version changed. Reload before starting this workflow.")
    mode = data.get("mode", FlowRun.Mode.EXECUTE)
    _require_run_connection(revision, mode)
    day = report_day(data.get("report_date"))
    run = enqueue(revision, day, data.get("inputs", {}), request.user, mode=mode)
    return JsonResponse({"id": str(run.id), "url": reverse("etl:run", args=[run.id])}, status=202)


def _rerun_block_reason(run):
    attempts = _dated_attempts(run.report_date).filter(flow_id=run.flow_id)
    if attempts.values_list("pk", flat=True).first() != run.pk:
        return "A newer attempt is available. Open the timeline to re-run the latest attempt."
    matching_mode = attempts.filter(mode=run.mode)
    if matching_mode.filter(status=FlowRun.Status.UNKNOWN, reconciled_at__isnull=True).exists():
        return "Reconcile the earlier attempt before re-running this workflow."
    if matching_mode.filter(status__in=(FlowRun.Status.QUEUED, FlowRun.Status.RUNNING)).exists():
        return "An attempt is already queued or running for this workflow and report date."
    return ""


@flow_access(manage=True)
@require_http_methods(["GET", "POST"])
def run_rerun(request, run_id):
    queryset = FlowRun.objects.select_related("flow", "revision").filter(parent__isnull=True)
    if request.method == "POST":
        # SQLite uses IMMEDIATE transactions so the latest-attempt check and enqueue
        # are serialized with other writers, including another confirmation click.
        with transaction.atomic():
            run = get_object_or_404(queryset, pk=run_id)
            if request.POST.get("confirm") != "1":
                return render(request, "etl/rerun.html", {
                    "section": Section.FLOW, "run": run, "rerun_error": "Confirm the re-run to add it to the queue.",
                }, status=400)
            reason = _rerun_block_reason(run)
            if not reason:
                try:
                    _require_run_connection(run.revision, run.mode)
                    queued = enqueue(run.revision, run.report_date, run.inputs, request.user, mode=run.mode)
                except ValueError as exc:
                    reason = str(exc)
                else:
                    return redirect("etl:run", run_id=queued.pk)
        return render(request, "etl/rerun.html", {
            "section": Section.FLOW, "run": run, "rerun_error": reason, "rerun_blocked": True,
        }, status=409)
    run = get_object_or_404(queryset, pk=run_id)
    reason = _rerun_block_reason(run)
    return render(request, "etl/rerun.html", {
        "section": Section.FLOW, "run": run, "rerun_error": reason, "rerun_blocked": bool(reason),
    })


def _holiday_warning(config, profile):
    holidays, _, warning = holiday_lookup(config.get("holiday") or {}, profile)
    return holidays, warning


def _schedule_parts(config):
    return {key: config[key] for key in ("day_rules", "holiday", "repeat", "retry")}


@flow_access(manage=True)
@require_POST
@json_errors
def schedule_edit(request, flow_id):
    """Save a job schedule: frequency, calendar, start time, repeats and retries.

    The former daily-only payload (time, timezone, enabled, report_offset, inputs,
    revision) is still accepted and keeps its meaning.
    """
    flow = get_object_or_404(Flow, pk=flow_id)
    data = payload(request)
    revision = current_revision(flow)
    if data.get("revision") not in (None, revision.number):
        raise FlowServiceError("The published version changed. Reload before editing its schedule.")
    enabled = data.get("enabled")
    if type(enabled) is not bool:
        raise FlowServiceError("Choose whether the schedule is enabled.")
    try:
        config = validate_config(data, profile=revision.profile)
    except ScheduleError as error:
        raise FlowServiceError(str(error)) from error
    offset = config.pop("report_offset")
    inputs = data.get("inputs", {})
    if not isinstance(inputs, dict):
        inputs = {}
    now = timezone.now()
    if enabled:
        if revision.profile not in oracle_profiles():
            raise FlowServiceError("Select an Oracle profile before enabling this schedule.")
        normalized_inputs(revision, timezone.localdate(now) + timedelta(days=offset), inputs)
    old_schedule = getattr(flow, "schedule", None)
    holidays, warning = _holiday_warning(config, revision.profile)
    unchanged = bool(old_schedule and old_schedule.enabled and old_schedule.next_occurrence_at and (
        old_schedule.time.strftime("%H:%M"), old_schedule.timezone, old_schedule.report_offset,
        old_schedule.rule, old_schedule.options,
    ) == (config["time"], config["timezone"], offset, config["rule"], _schedule_parts(config)))
    occurrence, info = (old_schedule.next_occurrence_at, old_schedule.next_info) if unchanged else (None, {})
    if enabled and not unchanged:
        occurrence, info = compute_next(config, now, holidays)
    FlowSchedule.objects.update_or_create(flow=flow, defaults={
        "time": time.fromisoformat(config["time"]), "timezone": config["timezone"], "enabled": enabled,
        "report_offset": offset, "inputs": inputs, "edited_by": request.user, "revision": revision,
        "next_occurrence_at": occurrence, "next_info": info or {}, "rule": config["rule"],
        "options": _schedule_parts(config), "warning": warning[:400],
    })
    return JsonResponse({"schedule": _schedule_data(Flow.objects.get(pk=flow.pk))})


def _group_run_url(run):
    """The group-run page behind a run that a job group started, if any."""
    if not run.group_item_id:
        return ""
    from .models import JobGroupRunItem

    group_run_id = JobGroupRunItem.objects.filter(pk=run.group_item_id).values_list("group_run_id", flat=True).first()
    return reverse("etl:group_run", args=[group_run_id]) if group_run_id else ""


def _run_data(run, *, view="full"):
    data = {
        "id": str(run.id), "flow_id": str(run.flow_id), "flow_name": run.revision.name,
        "revision": run.revision.number, "report_date": run.report_date, "status": run.status,
        "status_label": run.get_status_display(), "mode": run.mode, "started_at": run.started_at,
        "finished_at": run.finished_at, "runtime_ms": run.runtime_ms, "duration_ms": run.runtime_ms,
        "queued_at": run.created_at, "scheduled_for": run.scheduled_for,
        "checkpoint_count": run.checkpoint_count, "cancel_requested": run.cancel_requested, "error": run.error,
        "affected_rows": affected_rows_by_run([run.pk]).get(run.pk),
        "reconciled_at": run.reconciled_at, "reconciliation_note": run.reconciliation_note,
        "attempt": run.attempt, "retry_of": str(run.retry_of_id) if run.retry_of_id else None,
        "failure": run.failure, "group_item": str(run.group_item_id) if run.group_item_id else None,
        "triggered_by_schedule": bool(run.schedule_id),
        "group_run_url": _group_run_url(run),
    }
    if view == "summary":
        return data
    if view == "full":
        data["definition"] = run.revision.definition
    steps = []
    children = {}
    for step in run.steps.all():
        duration = int((step.finished_at - step.started_at).total_seconds() * 1000) if step.started_at and step.finished_at else None
        steps.append({
            "path": step.path, "step_id": step.step_id, "kind": step.kind, "title": step.title,
            "status": step.status, "detail": step.detail, "row_count": step.detail.get("row_count"),
            "started_at": step.started_at, "finished_at": step.finished_at, "duration_ms": duration,
        })
        child = step.detail.get("child_run")
        if child:
            children[child["id"]] = child
    for child in run.children.select_related("revision"):
        children[str(child.id)] = {
            "id": str(child.id), "flow": child.revision.name, "status": child.status,
            "url": reverse("etl:run", args=[child.id]),
        }
    artifacts = []
    if run.status == FlowRun.Status.SUCCEEDED:
        linked = [
            output["artifact_id"] for output in run.outputs.values()
            if isinstance(output, dict) and "artifact_id" in output
        ]
        own = list(run.artifacts.all())
        shared = FlowArtifact.objects.filter(pk__in=linked, run__status=FlowRun.Status.SUCCEEDED).exclude(run=run)
        artifacts = [artifact_data(artifact) for artifact in [*own, *shared]]
    return {
        **data, "outputs": run.outputs, "steps": steps, "children": list(children.values()), "artifacts": artifacts,
    }


@flow_access
@require_safe
def run_detail(request, run_id):
    run = get_object_or_404(FlowRun.objects.select_related("revision", "flow"), pk=run_id)
    if request.method == "GET":
        _record_visit(request.user, run.flow)
    runtimes = list(FlowRun.objects.filter(
        revision_id=run.revision_id, mode=run.mode, status=FlowRun.Status.SUCCEEDED,
        runtime_ms__isnull=False, created_at__lt=run.created_at,
    ).order_by("-created_at").values_list("runtime_ms", flat=True)[:30])
    return render(request, "etl/run.html", {
        "section": Section.FLOW, "run": run, "run_data": _run_data(run),
        "can_manage": can_manage(request.user, Section.FLOW),
        "prior_run_count": len(runtimes), "median_runtime_ms": round(median(runtimes)) if runtimes else None,
    })


@flow_access
@require_GET
def run_status(request, run_id):
    view = request.GET.get("view", "full")
    if view not in {"summary", "progress"}:
        view = "full"
    queryset = FlowRun.objects.select_related("revision")
    if view != "full":
        queryset = queryset.defer("revision__definition", "revision__lineage", "revision__resources", "revision__dependencies")
    return JsonResponse(_run_data(get_object_or_404(queryset, pk=run_id), view=view))


@flow_access(manage=True)
@require_POST
def run_cancel(request, run_id):
    run = get_object_or_404(FlowRun, pk=run_id, parent__isnull=True)
    if not FlowRun.objects.filter(pk=run.pk, status=FlowRun.Status.QUEUED).update(
        status=FlowRun.Status.CANCELLED, cancel_requested=True, finished_at=timezone.now(),
    ):
        FlowRun.objects.filter(pk=run.pk, status=FlowRun.Status.RUNNING).update(cancel_requested=True)
    run.refresh_from_db()
    return JsonResponse({"status": run.status, "cancel_requested": run.cancel_requested})


@flow_access(manage=True)
@require_POST
@json_errors
def run_reconcile(request, run_id):
    run = get_object_or_404(FlowRun, pk=run_id)
    note = payload(request).get("note", "")
    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 1200:
        raise FlowServiceError("Describe what you verified in Oracle before releasing the run.")
    now = timezone.now()
    if not FlowRun.objects.filter(pk=run.pk, status=FlowRun.Status.UNKNOWN, reconciled_at__isnull=True).update(
        reconciled_at=now, reconciled_by=request.user, reconciliation_note=note.strip(),
    ):
        raise FlowServiceError("This run does not need reconciliation.")
    return JsonResponse({"reconciled_at": now, "reconciliation_note": note.strip()})


@flow_access
@require_GET
def artifact_download(request, artifact_id):
    artifact = get_object_or_404(FlowArtifact, pk=artifact_id, run__status=FlowRun.Status.SUCCEEDED)
    try:
        content = (settings.ETL_ARTIFACT_ROOT / artifact.storage_key).open("rb")
    except FileNotFoundError as error:
        raise Http404("This output file is unavailable.") from error
    return FileResponse(content, as_attachment=True, filename=artifact.filename)


@flow_access(manage=True)
@require_POST
@json_errors
def metadata_create(request):
    data = payload(request)
    profile, table = data.get("profile"), data.get("table")
    if not isinstance(profile, str) or profile not in oracle_profiles():
        raise FlowServiceError("Choose a configured Oracle profile.")
    table_parts(table)
    table = table.strip()
    saved = MetadataJob.objects.filter(
        requested_by=request.user, profile=profile, table=table, status=FlowRun.Status.SUCCEEDED,
        finished_at__gte=timezone.now() - timedelta(minutes=15),
    ).order_by("-finished_at").first()
    job = saved or MetadataJob.objects.create(requested_by=request.user, profile=profile, table=table)
    return JsonResponse(_metadata_data(job), status=200 if saved else 202)


def _metadata_data(job):
    return {"id": str(job.id), "status": job.status, "columns": job.columns, "error": job.error}


@flow_access(manage=True)
@require_GET
def metadata_status(request, job_id):
    return JsonResponse(_metadata_data(get_object_or_404(MetadataJob, pk=job_id, requested_by=request.user)))


@flow_access
@require_GET
def lineage(request, flow_id):
    flow = get_object_or_404(Flow, pk=flow_id)
    return JsonResponse(current_revision(flow).lineage)


@flow_access
@require_GET
@never_cache
def catalog(request):
    can_browse = can_manage(request.user, Section.FLOW)
    if request.GET.get("mode") == "database":
        if not can_browse:
            raise PermissionDenied("Database catalog access requires a Flow Manager admin role.")
        return render(request, "etl/catalog.html", {
            "section": Section.FLOW, "catalog_mode": "database", "catalog_can_browse": True,
            **_database_catalog_context(request.GET),
        })

    search = request.GET.get("table", "").strip()[:260]
    uses = FlowTableUse.objects.filter(
        revision__number=F("revision__flow__revision_number"),
    ).select_related("revision", "revision__flow").order_by("table", "revision__name", "operation", "pk")
    if search:
        uses = uses.filter(table__icontains=search)
    page = Paginator(uses, 50).get_page(request.GET.get("page"))
    return render(request, "etl/catalog.html", {
        "section": Section.FLOW, "search": search, "uses": page,
        "catalog_mode": "workflow", "catalog_can_browse": can_browse,
    })


def _catalog_url(params):
    return "?" + urlencode({name: value for name, value in params.items() if value})


def _catalog_item(item, filters):
    owner, name, kind = item["owner"], item["name"], item["kind"]
    label = ".".join(part for part in (owner, name) if part)
    link = item.get("link")
    if link:
        label += f"@{link}"
    if link or kind == "NON-EXISTENT":
        url = ""
    elif kind and owner:
        url = _catalog_url(filters | {"object_owner": owner, "object_name": name, "object_kind": kind})
    else:
        url = _catalog_url({"mode": "database", "profile": filters["profile"], "schema": owner, "q": name})
    return {**item, "label": label, "url": url}


def _database_catalog_context(params):
    search = params.get("q", "").strip()[:260]
    schema = params.get("schema", "").strip()[:128]
    kind = params.get("kind", "").strip().upper()[:23]
    column = params.get("column", "").strip()[:128]
    choice = params.get("profile", "").strip()[:64]
    try:
        page = max(1, min(int(params.get("catalog_page", "1")), 1_000_000))
    except ValueError:
        page = 1
    chosen = tuple(params.get(key, "") for key in ("object_owner", "object_name", "object_kind"))
    selection = chosen if all(chosen) and all(len(value) <= 128 and value.isprintable() for value in chosen) else None
    context = {
        "catalog_profiles": (), "catalog_profile": choice, "catalog_kinds": CATALOG_KINDS,
        "catalog_schema": schema, "catalog_kind": kind, "catalog_search": search, "catalog_column": column,
        "catalog_objects": (), "catalog_object": None, "catalog_page": page, "catalog_loaded": False,
        "catalog_scope": "", "catalog_schemas": (),
        "catalog_previous": "", "catalog_next": "", "catalog_error": "",
    }
    try:
        profiles = sorted(oracle_profiles(), key=str.casefold)
        context["catalog_profiles"] = profiles
        if not profiles:
            return context
        if not choice:
            choice = profiles[0] if len(profiles) == 1 else ""
            if not choice:
                return context
            context["catalog_profile"] = choice
        if choice not in profiles:
            raise OracleConfigurationError("Choose a configured Oracle connection.")
        result = browse_database(choice, search=search, schema=schema, kind=kind, column=column, page=page,
                                 selected=selection)
    except (OracleConfigurationError, OracleOperationError) as error:
        context["catalog_error"] = str(error)
        return context

    filters = {"mode": "database", "profile": choice, "schema": schema, "kind": kind, "q": search, "column": column}
    context["catalog_loaded"] = True
    context["catalog_scope"] = result.get("scope", "")
    context["catalog_schemas"] = result.get("schemas", ())
    context["catalog_objects"] = [_catalog_item(item, filters | {"catalog_page": page}) for item in result["objects"]]
    if page > 1:
        context["catalog_previous"] = _catalog_url(filters | {"catalog_page": page - 1})
    if result["has_next"]:
        context["catalog_next"] = _catalog_url(filters | {"catalog_page": page + 1})
    if item := result["selected"]:
        context["catalog_object"] = _catalog_item(item, filters | {"catalog_page": page})
        for direction in ("upstream", "downstream"):
            context["catalog_object"][direction] = [
                _catalog_item(neighbor, filters | {"catalog_page": page}) for neighbor in item[direction]
            ]
        context["catalog_workflow_url"] = _catalog_url({"mode": "workflow", "table": context["catalog_object"]["label"]})
    elif selection:
        context["catalog_error"] = "The selected object is no longer visible to this Oracle connection."
    return context


def _step_positions(steps, prefix=()):
    positions = {}
    for index, step in enumerate(steps):
        positions[step["id"]] = (*prefix, index)
        branches = {"decision": ("then", "else"), "loop": ("body",)}.get(step["kind"], ())
        for branch in branches:
            positions.update(_step_positions(step[branch], (*prefix, step["id"], branch)))
    return positions


def _sql_diff(before, after):
    diff = build_line_diff(before, after)
    lines = []
    marks = {"add": "+", "remove": "-", "context": " "}
    for hunk in diff["hunks"]:
        lines.append("@@")
        for row in hunk["rows"]:
            lines.append(marks[row["kind"]] + row["text"] + ("…" if row.get("line_truncated") else ""))
    return lines, diff["truncated"]


@flow_access
@require_GET
@json_errors
def compare(request, flow_id):
    flow = get_object_or_404(Flow, pk=flow_id)
    before = get_object_or_404(flow.revisions, number=int(request.GET.get("from", "0")))
    after = get_object_or_404(flow.revisions, number=int(request.GET.get("to", str(flow.revision_number))))
    before_positions = _step_positions(before.definition["steps"])
    after_positions = _step_positions(after.definition["steps"])
    changes = []
    collections = (
        ("step", "id", walk_steps(before.definition["steps"]), walk_steps(after.definition["steps"])),
        ("parameter", "name", before.definition["parameters"], after.definition["parameters"]),
    )
    for kind, key, first, second in collections:
        old = {item[key]: item for item in first}
        new = {item[key]: item for item in second}
        for identifier in dict.fromkeys([*old, *new]):
            previous, current = old.get(identifier, {}), new.get(identifier, {})
            fields = [field for field in sorted(previous.keys() | current.keys())
                      if previous.get(field) != current.get(field)]
            if kind == "step" and previous and current and before_positions[identifier] != after_positions[identifier]:
                fields.append("position")
            if fields:
                item = current or previous
                sql_diff, truncated = _sql_diff(previous.get("sql") or "", current.get("sql") or "")
                changes.append({
                    "kind": kind, "id": identifier, "title": item.get("title") or identifier,
                    "type": "added" if not previous else "removed" if not current else "modified", "fields": fields,
                    "sql_diff": sql_diff, "sql_diff_truncated": truncated,
                })
    if before.dependencies != after.dependencies:
        changes.append({"kind": "flow", "id": str(flow.pk), "title": "Child revisions", "type": "modified",
                        "fields": ["dependencies"]})
    return JsonResponse({"from": before.number, "to": after.number, "changes": changes})
