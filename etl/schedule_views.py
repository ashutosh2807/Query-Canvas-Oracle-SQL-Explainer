"""Schedule previews, run-now, the overall job order and the overview dashboard data.

These read-only helpers never open an Oracle connection: holiday names come from
the cache that the worker refreshes.
"""

from calendar import monthrange
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Avg, Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .groups import group_config
from .holidays import lookup as holiday_lookup
from .models import Flow, FlowRun, FlowSchedule, FlowStepRun, HolidayCalendar, JobGroup, JobGroupRun
from .scheduling import (
    DAY_KINDS, FREQUENCIES, WEEKDAYS, ScheduleError, day_kind, describe, is_working_day, next_occurrence,
    occurrences, validate_config,
)
from .services import FlowServiceError, current_revision, enqueue, schedule_config, schedule_data
from .views import _require_run_connection, flow_access, json_errors, payload, report_day


def _flow_or_none(value):
    """Look a flow up by id without trusting the shape of the value."""
    try:
        return Flow.objects.filter(pk=str(value)).first() if value else None
    except (ValueError, TypeError):
        return None


def preview_rows(config, start, holidays, names, count=12, *, title=""):
    rows = []
    for item in occurrences(config, start, count, holidays):
        local = item["at"].astimezone(ZoneInfo(config["timezone"]))
        info = item["info"]
        rows.append({
            "at": item["at"], "title": title, "local_date": local.date().isoformat(),
            "local_time": local.strftime("%H:%M"), "weekday": WEEKDAYS[local.weekday()],
            "kind": day_kind(local.date(), config["day_rules"]),
            "kind_label": DAY_KINDS.get(day_kind(local.date(), config["day_rules"]), ""),
            "holiday": names.get(local.date().isoformat(), ""),
            "shifted_from": info.get("shifted_from", ""), "reason": info.get("reason", ""),
            "repeat": bool(info.get("repeat")),
            "report_date": (local.date() + timedelta(days=config.get("report_offset", 0))).isoformat(),
            "working": is_working_day(local.date(), config["day_rules"]),
        })
    return rows


@flow_access
@require_POST
@json_errors
def schedule_preview(request):
    """The next runs of a proposed schedule, so a user sees holidays and shifts before saving."""
    data = payload(request)
    flow = _flow_or_none(data.get("flow"))
    profile = flow.profile if flow else ""
    try:
        config = validate_config(data, profile=profile)
    except ScheduleError as error:
        raise FlowServiceError(str(error)) from error
    holidays, names, warning = holiday_lookup(config["holiday"], profile)
    rows = preview_rows(config, timezone.now(), holidays, names)
    return JsonResponse({
        "description": describe(config), "occurrences": rows, "warning": warning,
        "days": _week_days(config),
    })


def _week_days(config):
    """Which weekdays the day rules allow, for a compact Mo-Su strip in the UI."""
    monday = date(2027, 2, 1)
    return [{"weekday": index, "name": name[:3], "allowed": is_working_day(monday + timedelta(days=index), config["day_rules"])}
            for index, name in enumerate(WEEKDAYS)]


@flow_access(manage=True)
@require_POST
@json_errors
def schedule_run(request, flow_id):
    """Run a scheduled job now with its saved inputs (the manual run after retries end)."""
    flow = get_object_or_404(Flow, pk=flow_id)
    schedule = getattr(flow, "schedule", None)
    revision = (schedule.revision if schedule and schedule.revision_id else None) or current_revision(flow)
    _require_run_connection(revision, FlowRun.Mode.EXECUTE)
    data = payload(request)
    day = report_day(data.get("report_date"),
                     timezone.localdate() + timedelta(days=schedule.report_offset if schedule else 0))
    run = enqueue(revision, day, schedule.inputs if schedule else {}, request.user)
    return JsonResponse({"id": str(run.id), "url": reverse("etl:run", args=[run.id])}, status=202)


@flow_access(manage=True)
@require_POST
@json_errors
def job_priorities(request):
    """Assign the overall job order shown on the board and used by the queue."""
    items = payload(request).get("jobs")
    if not isinstance(items, list) or not items or len(items) > 500:
        raise FlowServiceError("Send the list of jobs with their order.")
    updated = 0
    for entry in items:
        if not isinstance(entry, dict) or isinstance(entry.get("priority"), bool) \
                or not isinstance(entry.get("priority"), int) or not 1 <= entry["priority"] <= 9999:
            raise FlowServiceError("Job order must be between 1 and 9999.")
        updated += Flow.objects.filter(pk=str(entry.get("id"))).update(priority=entry["priority"])
    return JsonResponse({"updated": updated})


@flow_access
@require_GET
@json_errors
def overview(request):
    try:
        days = max(2, min(int(request.GET.get("days", "30")), 180))
    except ValueError:
        days = 30
    return JsonResponse(build_overview(days, request.user))


def _latest_runs():
    """The latest top-level run per job, for the jobs health table."""
    latest = {}
    for row in FlowRun.objects.filter(parent__isnull=True).order_by("flow_id", "-created_at").values(
        "flow_id", "id", "status", "finished_at", "created_at", "runtime_ms", "failure", "attempt", "error",
    ):
        latest.setdefault(row["flow_id"], row)
    return latest


def build_overview(days, user=None):
    today = timezone.localdate()
    start = today - timedelta(days=days - 1)
    window = FlowRun.objects.filter(parent__isnull=True, created_at__date__gte=start)
    totals = {status: 0 for status in FlowRun.Status.values}
    for status, count in window.values_list("status").annotate(Count("id")):
        totals[status] = count
    finished = totals["succeeded"] + totals["failed"] + totals["cancelled"] + totals["unknown"]
    per_day = {status: {} for status in ("succeeded", "failed", "cancelled", "unknown")}
    for day, status, count in window.values_list("created_at__date", "status").annotate(Count("id")):
        if status in per_day:
            per_day[status][day] = count
    days_axis = [start + timedelta(days=index) for index in range(days)]
    latest = _latest_runs()
    pending = {row["flow_id"] for row in FlowSchedule.objects.exclude(pending_retry={}).values("flow_id")}
    needs_manual = [flow_id for flow_id, row in latest.items() if row["status"] == FlowRun.Status.FAILED
                    and flow_id not in pending]

    # Failure hotspots: which step fails most often, across all jobs.
    hotspots = []
    groups = (
        FlowStepRun.objects.filter(status="failed", run__parent__isnull=True, run__created_at__date__gte=start)
        .values("run__revision__name", "run__flow_id", "step_id", "title")
        .annotate(failures=Count("id")).order_by("-failures", "title")[:8]
    )
    for row in groups:
        step = FlowStepRun.objects.filter(
            status="failed", run__flow_id=row["run__flow_id"], step_id=row["step_id"],
        ).order_by("-finished_at").values_list("detail", flat=True).first()
        error = step.get("error", "") if isinstance(step, dict) else ""
        hotspots.append({
            "flow_id": str(row["run__flow_id"]), "flow": row["run__revision__name"], "step_id": row["step_id"],
            "title": row["title"], "failures": row["failures"], "error": str(error)[:160],
        })

    # Runtime trend for the five busiest jobs.
    busiest = list(window.filter(status="succeeded", runtime_ms__isnull=False).values("flow_id")
                   .annotate(runs=Count("id")).order_by("-runs").values_list("flow_id", flat=True)[:5])
    runtime = {flow_id: {} for flow_id in busiest}
    for flow_id, day, average in window.filter(flow_id__in=busiest, status="succeeded", runtime_ms__isnull=False) \
            .values_list("flow_id", "created_at__date").annotate(average=Avg("runtime_ms")):
        runtime[flow_id][day] = round(average)
    names = dict(Flow.objects.filter(pk__in=busiest).values_list("pk", "name"))

    upcoming = _upcoming(days=14)
    jobs = _jobs_table(latest, pending, needs_manual)
    group_runs = JobGroupRun.objects.filter(status__in=("queued", "running")).count()
    return {
        "range_days": days, "start": start, "end": today, "generated_at": timezone.now(),
        "kpis": {
            "jobs": Flow.objects.count(), "scheduled": FlowSchedule.objects.filter(enabled=True).count(),
            "groups": JobGroup.objects.count(), "groups_running": group_runs,
            "running": FlowRun.objects.filter(parent__isnull=True, status="running").count(),
            "queued": FlowRun.objects.filter(parent__isnull=True, status="queued").count(),
            "succeeded": totals["succeeded"], "failed": totals["failed"], "cancelled": totals["cancelled"],
            "unknown": totals["unknown"], "finished": finished,
            "success_rate": round(100 * totals["succeeded"] / finished, 1) if finished else None,
            "avg_runtime_ms": round(window.filter(status="succeeded", runtime_ms__isnull=False)
                                   .aggregate(average=Avg("runtime_ms"))["average"] or 0),
            "needs_manual": len(needs_manual), "today": sum(per_day[s].get(today, 0) for s in per_day),
        },
        "per_day": [{"date": day, **{status: per_day[status].get(day, 0) for status in per_day}} for day in days_axis],
        "hotspots": hotspots,
        "runtime": {"flows": [{"flow_id": str(flow_id), "name": names.get(flow_id, "")} for flow_id in busiest],
                    "points": {str(flow_id): {day.isoformat(): value for day, value in points.items()}
                               for flow_id, points in runtime.items()}},
        "upcoming": upcoming,
        "jobs": jobs,
    }


def _upcoming(*, days=14):
    """Scheduled runs in the next days across jobs and groups, with holiday markers."""
    now, horizon = timezone.now(), timezone.now() + timedelta(days=days)
    rows = []
    schedules = FlowSchedule.objects.filter(enabled=True, next_occurrence_at__isnull=False).select_related("flow")
    for schedule in schedules:
        config = schedule_config(schedule)
        revision = schedule.revision or current_revision(schedule.flow)
        holidays, names, _ = holiday_lookup(config.get("holiday") or {}, revision.profile)
        cursor = schedule.next_occurrence_at
        for _ in range(20):
            if cursor is None or cursor > horizon:
                break
            rows.extend(preview_rows(config, cursor - timedelta(microseconds=1), holidays, names, 1,
                                     title=schedule.flow.name)[:1])
            cursor, _ = next_occurrence(config, cursor, holidays)
    for group in JobGroup.objects.filter(enabled=True, next_occurrence_at__isnull=False):
        config = group_config(group)
        holidays, names, _ = holiday_lookup(config.get("holiday") or {}, "")
        rows.extend(preview_rows(config, now, holidays, names, 3, title=f"{group.name} (group)"))
    rows.sort(key=lambda row: row["at"])
    return rows[:60]


def _jobs_table(latest, pending, needs_manual):
    items = {flow_id: [] for flow_id in latest}
    for item in Flow.objects.filter(group_items__isnull=False).values_list("pk", "group_items__group__name"):
        items.setdefault(item[0], []).append(item[1])
    schedules = {row["flow_id"]: row for row in FlowSchedule.objects.values(
        "flow_id", "enabled", "next_occurrence_at", "warning", "rule", "pending_retry",
    )}
    jobs = []
    for flow in Flow.objects.select_related("schedule").order_by("priority", "name"):
        config = schedule_data(flow.schedule) if getattr(flow, "schedule", None) else schedule_data(None)
        row = latest.get(flow.pk)
        schedule_row = schedules.get(flow.pk, {})
        jobs.append({
            "id": str(flow.pk), "name": flow.name, "revision": flow.revision_number, "priority": flow.priority,
            "groups": sorted(items.get(flow.pk, [])),
            "schedule": config.get("description") if schedule_row.get("enabled") else "",
            "frequency": FREQUENCIES.get(config["rule"].get("frequency"), ""),
            "enabled": bool(schedule_row.get("enabled")), "next_run": schedule_row.get("next_occurrence_at"),
            "warning": schedule_row.get("warning", ""),
            "retry_pending": flow.pk in pending,
            "last": {
                "id": str(row["id"]), "status": row["status"], "finished_at": row["finished_at"] or row["created_at"],
                "runtime_ms": row["runtime_ms"], "attempt": row["attempt"],
                "failed_step": (row["failure"] or {}).get("title", ""), "error": (row["error"] or "")[:160],
                "url": reverse("etl:run", args=[row["id"]]),
            } if row else None,
            "needs_manual": flow.pk in needs_manual,
        })
    return jobs


def calendar_marks(year, month, *, span=62, limit=5000):
    """How many runs the schedules plan for each day of the shown month.

    The search starts a month early so a long period between occurrences is not
    missed. Reads only the holiday cache. Each job or group counts once per day,
    however many intraday repeats it has.
    """
    first = date(year, month, 1) - timedelta(days=31)
    start = datetime.combine(first, time.min, tzinfo=UTC)
    shown_last = date(year, month, monthrange(year, month)[1])
    end = datetime.combine(shown_last + timedelta(days=1), time.min, tzinfo=UTC)
    marks = {}
    schedules = [(schedule_config(row), row.revision.profile if row.revision_id else "") for row in FlowSchedule.objects.filter(
        enabled=True, next_occurrence_at__isnull=False).select_related("revision")]
    groups = [(group_config(row), (group_config(row).get("holiday") or {}).get("profile", "")) for row in JobGroup.objects.filter(
        enabled=True, next_occurrence_at__isnull=False)]
    for config, profile in schedules + groups:
        try:
            holidays = holiday_lookup(config.get("holiday") or {}, profile)[0]
            zone = ZoneInfo(config["timezone"])
            cursor, planned = start, set()
            for _ in range(limit):
                moment, _ = next_occurrence(config, cursor, holidays)
                if moment >= end:
                    break
                cursor = moment
                day = moment.astimezone(zone).date()
                if (year, month) == (day.year, day.month):
                    planned.add(day.isoformat())
            for iso in planned:
                marks[iso] = marks.get(iso, 0) + 1
        except (ScheduleError, KeyError, ValueError):
            continue
    return marks


def calendar_holidays():
    """Holiday names from every cached holiday table, for the run calendar."""
    names = {}
    for cached in HolidayCalendar.objects.exclude(names={}):
        names.update(cached.names or {})
    return names
