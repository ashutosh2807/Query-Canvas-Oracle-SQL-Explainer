"""Publication, data dependencies, and dated scheduling for executable flows."""

import hashlib
import json
import re
from datetime import UTC, date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from organization.access import can_manage
from organization.models import Section

from .models import (
    Flow, FlowRevision, FlowRun, FlowSchedule, FlowTableUse, JobGroup, JobGroupRun,
)


class FlowServiceError(ValueError):
    pass


ORACLE_IDENTIFIER = r'(?:[a-zA-Z][a-zA-Z0-9_$#]{0,127}|"(?:[^"\x00-\x1f]|""){1,128}")'
ORACLE_TABLE = re.compile(fr"(?:(?P<owner>{ORACLE_IDENTIFIER})\.)?(?P<table>{ORACLE_IDENTIFIER})")


def table_parts(name):
    match = ORACLE_TABLE.fullmatch(name.strip()) if isinstance(name, str) else None
    if match is None:
        raise FlowServiceError("Enter an Oracle table name such as REPORTING.DAILY_EXTRACT.")
    return match["owner"], match["table"]


def walk_steps(steps):
    for step in steps:
        yield step
        branches = {"decision": ("then", "else"), "loop": ("body",)}.get(step["kind"], ())
        for branch in branches:
            yield from walk_steps(step.get(branch, []))


def inspect_sql(step):
    """Return analyzed table names and a conservative shared-resource fallback."""
    kind = step["kind"]
    if kind in ("call_function", "call_procedure"):
        return (), (), True
    if kind not in ("select", "insert", "update", "delete", "merge"):
        return (), (), False
    try:
        statement = parse_one(step["sql"], read="oracle")
    except (SqlglotError, RecursionError):
        return (), (), True
    if statement is None:
        return (), (), True
    target = statement.this if kind != "select" else None
    if isinstance(target, exp.Schema):
        target = target.this
    ctes = {cte.alias.upper() for cte in statement.find_all(exp.CTE)}

    def table_name(table):
        return ".".join(part.name.upper() for part in table.parts)

    reads = sorted({
        table_name(table) for table in statement.find_all(exp.Table)
        if table is not target and isinstance(table.this, exp.Identifier)
        and (table.db or table.name.upper() not in ctes) and table.name.upper() != "DUAL"
    })
    writes = [table_name(target)] if isinstance(target, exp.Table) else []
    return reads, writes, bool(kind != "select" and not writes)


def analyze_definition(definition, profile, dependencies):
    resources = set()
    nodes = [{"id": "flow", "label": "This flow", "kind": "flow"}]
    edges = []
    known = {"flow"}

    def node(key, label, kind):
        if key not in known:
            nodes.append({"id": key, "label": label, "kind": kind})
            known.add(key)

    for step in walk_steps(definition["steps"]):
        path = f"step:{step['id']}"
        reads, writes, unknown = inspect_sql(step)
        if reads or writes or unknown or step["kind"] == "subflow":
            node(path, step.get("title") or step["kind"], "step")
            edges.append({"source": "flow", "target": path, "label": "contains"})
        for access, tables in (("reads", reads), ("writes", writes)):
            for table in tables:
                key = f"table:{table}"
                node(key, table, "table")
                edges.append({"source": path, "target": key, "label": access})
                resources.add((profile, table.rsplit(".", 1)[-1], "w" if access == "writes" else "r"))
        if unknown:
            resources.add((profile, "*", "w"))
        if step["kind"] in ("call_function", "call_procedure"):
            key = f"routine:{step['target']}"
            node(key, step["target"], "routine")
            edges.append({"source": path, "target": key, "label": "calls"})
        if step["kind"] == "subflow":
            child = dependencies[str(step["flow"])]
            key = f"flow:{child.flow_id}"
            node(key, f"{child.name} \u00b7 v{child.number}", "subflow")
            edges.append({"source": path, "target": key, "label": "calls"})
            for item in child.lineage.get("nodes", []):
                nested = key if item["id"] == "flow" else f"{key}/{item['id']}"
                if len(nodes) < 2000:
                    node(nested, item["label"], item["kind"])
            for edge in child.lineage.get("edges", []):
                source = key if edge["source"] == "flow" else f"{key}/{edge['source']}"
                target = key if edge["target"] == "flow" else f"{key}/{edge['target']}"
                if source in known and target in known:
                    edges.append({"source": source, "target": target, "label": edge["label"]})
            resources.add(("@subflow", str(child.flow_id), "w"))
            resources.update(tuple(resource) for resource in child.resources)
    return sorted(resources), {"nodes": nodes, "edges": edges}


def current_revision(flow):
    return flow.revisions.get(number=flow.revision_number)


@transaction.atomic
def publish(user, name, profile, definition, *, flow=None, expected=None):
    from .definition import validate_definition
    from .oracle import build_insert_select

    if not isinstance(name, str) or not 0 < len(name.strip()) <= 160:
        raise FlowServiceError("Enter a workflow name up to 160 characters.")
    if not isinstance(profile, str) or (profile and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", profile)):
        raise FlowServiceError("Choose a valid Oracle connection profile.")
    definition = validate_definition(definition)
    for step in walk_steps(definition["steps"]):
        if step["kind"] == "insert" and step.get("source_select"):
            target = step.get("table", step.get("target_table", ""))
            owner, table = table_parts(target)
            mapping = step.get("mappings", step.get("mapping"))
            step["sql"] = build_insert_select(owner or None, table, step["source_select"], mapping)
    definition = validate_definition(definition)
    if flow:
        flow = Flow.objects.select_for_update().get(pk=flow.pk)
        if expected is not None and expected != flow.revision_number:
            raise FlowServiceError("This workflow changed since you opened it. Reload before publishing.")
    else:
        flow = Flow.objects.create(owner=user, name=name.strip(), profile=profile)

    dependencies = {}
    for step in walk_steps(definition["steps"]):
        if step["kind"] != "subflow":
            continue
        child_id = str(UUID(str(step["flow"])))
        child = Flow.objects.filter(pk=child_id).first()
        if child is None or child.pk == flow.pk:
            raise FlowServiceError("Select a published child workflow other than this workflow.")
        number = step.get("revision")
        if number in (None, ""):
            revision = current_revision(child)
        elif str(number).isdigit() and str(number).isascii() and len(str(number)) <= 9:
            revision = child.revisions.filter(number=int(number)).first()
            if revision is None:
                raise FlowServiceError(f"Choose a published revision of {child.name}.")
            step["revision"] = revision.number
        else:
            raise FlowServiceError(f"Use a positive revision number for {child.name}.")
        if _contains_flow(revision, flow.pk):
            raise FlowServiceError("A workflow cannot call itself through another workflow.")
        if child_id in dependencies and dependencies[child_id].id != revision.id:
            raise FlowServiceError(f"Use the same published revision of {child.name} within this workflow.")
        dependencies[child_id] = revision
        step["flow"] = child_id
    resources, lineage = analyze_definition(definition, profile, dependencies)
    resources.append(("@subflow", str(flow.pk), "w"))
    existing = current_revision(flow) if flow.revision_number else None
    pins = {key: value.number for key, value in dependencies.items()}
    if existing and (existing.definition, existing.profile, existing.name, existing.dependencies) == (
        definition, profile, name.strip(), pins,
    ):
        return existing
    number = flow.revision_number + 1
    revision = FlowRevision.objects.create(
        flow=flow, number=number, author=user, name=name.strip(), profile=profile, definition=definition,
        dependencies=pins, lineage=lineage, resources=resources,
    )
    tables = {node["id"]: node["label"] for node in lineage["nodes"] if node["kind"] == "table"}
    uses = {(tables[edge["target"]], edge["label"]) for edge in lineage["edges"] if edge["target"] in tables}
    FlowTableUse.objects.bulk_create([
        FlowTableUse(revision=revision, table=table, operation=operation) for table, operation in sorted(uses)
    ])
    flow.name = name.strip()
    flow.profile = profile
    flow.revision_number = number
    flow.save(update_fields=("name", "profile", "revision_number", "updated_at"))
    return revision


def _contains_flow(revision, flow_id, depth=0):
    if depth >= 12:
        raise FlowServiceError("Limit child workflows to 12 levels of nesting.")
    if revision.flow_id == flow_id:
        return True
    return any(
        _contains_flow(pinned_revision(child, number), flow_id, depth + 1)
        for child, number in revision.dependencies.items()
    )


def pinned_revision(flow_id, number):
    return FlowRevision.objects.select_related("flow").get(flow_id=flow_id, number=number)


def normalized_inputs(revision, report_date, inputs):
    from .definition import prepare_inputs, serialize_value

    if not isinstance(inputs, dict):
        raise FlowServiceError("Workflow inputs must be an object.")
    supplied = dict(inputs)
    if any(p["name"] == "p_repdt" and p["mode"] != "out" for p in revision.definition["parameters"]):
        supplied = {key: value for key, value in supplied.items() if key.lower().lstrip(":") != "p_repdt"}
        supplied["p_repdt"] = report_date.isoformat()
    return serialize_value(prepare_inputs(revision.definition, supplied))


def enqueue(revision, report_date, inputs, user, *, mode=FlowRun.Mode.EXECUTE, schedule=None,
            scheduled_for=None, parent=None, reuse=False):
    inputs = normalized_inputs(revision, report_date, inputs)
    fingerprint = hashlib.sha256(json.dumps(inputs, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    if reuse and mode == FlowRun.Mode.EXECUTE:
        previous = FlowRun.objects.filter(
            revision=revision, report_date=report_date, input_hash=fingerprint,
            mode=mode, status=FlowRun.Status.SUCCEEDED,
        ).order_by("-finished_at").first()
        if previous:
            return previous
    attributes = dict(
        flow=revision.flow, revision=revision, requested_by=user, report_date=report_date,
        inputs=inputs, input_hash=fingerprint, mode=mode, schedule=schedule, parent=parent,
    )
    if scheduled_for is not None:
        return FlowRun.objects.get_or_create(
            flow=revision.flow, scheduled_for=scheduled_for,
            defaults={key: value for key, value in attributes.items() if key != "flow"},
        )[0]
    if parent:
        attributes.update(
            root_id=parent.root_id or parent.id, started_at=timezone.now(),
            heartbeat_at=timezone.now(), status=FlowRun.Status.RUNNING,
        )
    return FlowRun.objects.create(**attributes)


def schedule_config(schedule):
    """The full validated configuration behind a stored job schedule."""
    from .scheduling import record_config

    parts = {**(schedule.options or {})}
    parts["day_rules"] = parts.get("day_rules") or {"when_closed": "next_working_day"}
    config = record_config(schedule.rule, parts)
    return {
        **config, "time": schedule.time.strftime("%H:%M"), "timezone": schedule.timezone,
        "report_offset": schedule.report_offset, "enabled": schedule.enabled, "inputs": schedule.inputs,
    }


def next_occurrence(clock, zone_name, after):
    """The next daily occurrence at a local clock time (kept for callers and tests)."""
    return _next_occurrence({"time": clock, "timezone": zone_name, "rule": {}, "day_rules": {}, "repeat": {}, "holiday": {"check": False}}, after)


def _next_occurrence(config, after, holidays=None):
    from .scheduling import next_occurrence as engine_next

    try:
        return engine_next(config, after, holidays)
    except ValueError:
        # An unevaluable rule must never wedge the whole scheduler.
        return None, {"error": "This schedule could not be evaluated."}


def _holiday_set(config, profile, *, now, refresh):
    from .holidays import lookup

    dates, names, warning = lookup(config.get("holiday") or {}, profile, now=now, refresh=refresh)
    return frozenset(dates), names, warning


def _business_date(occurrence, schedule_info, zone_name):
    """The report date is the calendar date the occurrence was planned for.

    When a closed day shifted the run, ``schedule_info['shifted_from']`` keeps
    the original date so a month-end job still reports for the month end.
    """
    from zoneinfo import ZoneInfo

    shifted = (schedule_info or {}).get("shifted_from")
    local = date.fromisoformat(shifted) if shifted else occurrence.astimezone(ZoneInfo(zone_name)).date()
    return local


def _advance(schedule, following, info, warning):
    return FlowSchedule.objects.filter(
        pk=schedule.pk, next_occurrence_at=schedule.next_occurrence_at, enabled=True,
    ).update(next_occurrence_at=following, next_info=info or {}, warning=warning[:400])


def schedule_due(now=None, *, limit=100):
    """Publish missed occurrences in order, retaining their business dates.

    Handles every frequency in ``etl.scheduling`` plus intraday repeats. Holiday
    tables are refreshed here, in the worker, and never from a web request.
    """
    now = now or timezone.now()
    count = 0
    due = FlowSchedule.objects.filter(enabled=True, next_occurrence_at__lte=now).order_by("next_occurrence_at")
    for schedule_id in list(due.values_list("pk", flat=True))[:limit]:
        while count < limit:
            with transaction.atomic():
                schedule = FlowSchedule.objects.select_related("flow", "edited_by", "revision").get(pk=schedule_id)
                occurrence = schedule.next_occurrence_at
                if not schedule.enabled or occurrence is None or occurrence > now:
                    break
                revision = schedule.revision or current_revision(schedule.flow)
                config = schedule_config(schedule)
                holidays, _, warning = _holiday_set(config, revision.profile, now=now, refresh=True)
                following, info = _next_occurrence(config, occurrence, holidays)
                if following is None:
                    # Stop a broken schedule rather than firing it every tick.
                    _advance(schedule, None, {}, "This schedule could not be evaluated. Edit and re-enable it.")
                    break
                if not _advance(schedule, following, info, warning):
                    break
                business_date = _business_date(occurrence, schedule.next_info, schedule.timezone)
                report_date = business_date + timedelta(days=schedule.report_offset)
                try:
                    if not can_manage(schedule.edited_by, Section.FLOW):
                        raise FlowServiceError("The schedule owner's Flow Manager access has ended.")
                    enqueue(
                        revision, report_date, schedule.inputs, schedule.edited_by,
                        schedule=schedule, scheduled_for=occurrence,
                    )
                except ValueError as error:
                    FlowRun.objects.get_or_create(
                        flow=schedule.flow, scheduled_for=occurrence, defaults=dict(
                            revision=revision, requested_by=schedule.edited_by, schedule=schedule,
                            report_date=report_date, status=FlowRun.Status.FAILED, finished_at=now,
                            error=str(error)[:1200],
                        ),
                    )
                count += 1
    return count


def group_schedule_due(now=None, *, limit=50):
    """Publish missed job-group occurrences exactly as job schedules are."""
    from .groups import group_config, start_group_run

    now = now or timezone.now()
    count = 0
    # A lower group order is served first when several groups are due together.
    due = JobGroup.objects.filter(enabled=True, next_occurrence_at__lte=now).order_by("priority", "next_occurrence_at")
    for group_id in list(due.values_list("pk", flat=True))[:limit]:
        while count < limit:
            with transaction.atomic():
                group = JobGroup.objects.get(pk=group_id)
                occurrence = group.next_occurrence_at
                if not group.enabled or occurrence is None or occurrence > now:
                    break
                config = group_config(group)
                holidays, _, warning = _holiday_set(config, _group_profile(group), now=now, refresh=True)
                following, info = _next_occurrence(config, occurrence, holidays)
                if following is None:
                    JobGroup.objects.filter(pk=group.pk).update(next_occurrence_at=None)
                    break
                if not JobGroup.objects.filter(pk=group.pk, next_occurrence_at=occurrence, enabled=True).update(
                    next_occurrence_at=following, schedule={**group.schedule, "info": info or {}, "warning": warning[:400]},
                ):
                    break
                business_date = _business_date(occurrence, (group.schedule or {}).get("info"), config["timezone"])
                try:
                    start_group_run(group, group.owner, report_date=business_date + timedelta(days=config["report_offset"]),
                                     trigger=JobGroupRun.Trigger.SCHEDULED, scheduled_for=occurrence)
                except ValueError as error:
                    JobGroupRun.objects.get_or_create(
                        group=group, scheduled_for=occurrence, defaults=dict(
                            requested_by=group.owner, trigger=JobGroupRun.Trigger.SCHEDULED, status=FlowRun.Status.FAILED,
                            report_date=business_date, error=str(error)[:1200], finished_at=now,
                        ),
                    )
                count += 1
    return count


def _group_profile(group):
    items = list(group.items.select_related("flow").order_by("order"))
    return (items[0].flow.profile if items else "") or ""


def retry_due(now=None, *, limit=50):
    """Queue automatic retries whose wait has ended and drop those no longer needed."""
    now = now or timezone.now()
    count = 0
    waiting = FlowSchedule.objects.exclude(pending_retry={}).select_related("flow", "edited_by").order_by("pk")
    for schedule_id in list(waiting.values_list("pk", flat=True)):
        if count >= limit:
            break
        with transaction.atomic():
            schedule = FlowSchedule.objects.select_related("flow", "edited_by", "revision").get(pk=schedule_id)
            pending = schedule.pending_retry or {}
            if not pending or _due_at(pending.get("due_at")) > now:
                continue
            run = FlowRun.objects.filter(pk=pending.get("run")).select_related("revision").first()
            schedule.pending_retry = {}
            if run is None or run.status != FlowRun.Status.FAILED:
                schedule.save(update_fields=("pending_retry",))
                continue
            # A manual or later run that already succeeded for this date makes the retry unnecessary.
            superseded = FlowRun.objects.filter(
                flow=run.flow, report_date=run.report_date, status=FlowRun.Status.SUCCEEDED,
                finished_at__gt=run.finished_at,
            ).exists() or FlowRun.objects.filter(
                flow=run.flow, report_date=run.report_date, status__in=(FlowRun.Status.QUEUED, FlowRun.Status.RUNNING),
            ).exists()
            if superseded:
                schedule.warning = ""
                schedule.save(update_fields=("pending_retry", "warning"))
                continue
            attempts = (schedule_config(schedule).get("retry") or {}).get("attempts", 1)
            # A retry is not a calendar occurrence: it must never be deduplicated
            # against the failed attempt, so it carries no ``scheduled_for``.
            retry = enqueue(
                run.revision, run.report_date, run.inputs, run.requested_by or schedule.edited_by,
                schedule=schedule,
            )
            retry.attempt, retry.retry_of, retry.failure = run.attempt + 1, run, {}
            retry.save(update_fields=("attempt", "retry_of", "failure"))
            schedule.warning = f"Try {run.attempt} of {attempts} failed. Try {retry.attempt} is queued."
            schedule.save(update_fields=("pending_retry", "warning"))
            count += 1
    return count


def iso(value):
    return value.isoformat()


def _due_at(value):
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else now_never()
    except ValueError:
        return now_never()


def now_never():
    return datetime.max.replace(tzinfo=UTC)


def plan_retry(run_id, *, now=None):
    """After a scheduled run fails, queue its retry or flag that a manual run is needed."""
    now = now or timezone.now()
    run = FlowRun.objects.filter(pk=run_id).select_related("schedule", "revision", "flow").first()
    schedule = run.schedule if run else None
    if not schedule or run.mode != FlowRun.Mode.EXECUTE:
        return
    if run.status == FlowRun.Status.SUCCEEDED:
        if schedule.pending_retry or schedule.warning:
            schedule.pending_retry, schedule.warning = {}, ""
            schedule.save(update_fields=("pending_retry", "warning"))
        return
    if run.status != FlowRun.Status.FAILED:
        return  # cancelled or uncertain runs are for a person to decide
    retry = (schedule_config(schedule).get("retry") or {}).get("attempts", 1)
    if run.attempt < retry:
        minutes = (schedule_config(schedule).get("retry") or {}).get("interval_minutes", 5)
        schedule.pending_retry = {"run": str(run.id), "due_at": iso(now + timedelta(minutes=minutes)), "attempt": run.attempt + 1}
        schedule.warning = f"Try {run.attempt} of {retry} failed. Retrying in {minutes} min."
    else:
        schedule.pending_retry = {}
        schedule.warning = f"Try {run.attempt} of {retry} failed. This job now needs a manual run."
    schedule.save(update_fields=("pending_retry", "warning"))


def schedule_defaults():
    from .scheduling import default_config

    return {"enabled": False, "time": "06:00", "timezone": settings.TIME_ZONE, "report_offset": 0, "inputs": {},
            **default_config()}


def schedule_data(schedule):
    """JSON for the designer and dashboards."""
    from .scheduling import describe

    if not schedule:
        return schedule_defaults()
    config = schedule_config(schedule)
    try:
        text = describe(config)
    except Exception:
        text = ""
    return {
        **config, "enabled": schedule.enabled, "inputs": schedule.inputs,
        "next_occurrence_at": schedule.next_occurrence_at, "next_info": schedule.next_info,
        "revision": schedule.revision.number if schedule.revision_id else None,
        "pending_retry": schedule.pending_retry, "warning": schedule.warning, "description": text,
    }
