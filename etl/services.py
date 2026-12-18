"""Publication, data dependencies, and dated scheduling for executable flows."""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from organization.access import can_manage
from organization.models import Section

from .models import Flow, FlowRevision, FlowRun, FlowSchedule, FlowTableUse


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
            node(key, f"{child.name} · v{child.number}", "subflow")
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


def next_occurrence(clock, zone_name, after):
    zone = ZoneInfo(zone_name)
    local = after.astimezone(zone)
    candidate = datetime.combine(local.date(), clock, tzinfo=zone)
    if candidate.timestamp() <= after.timestamp():
        candidate = datetime.combine(local.date() + timedelta(days=1), clock, tzinfo=zone)
    return candidate.astimezone(UTC)


def schedule_due(now=None, *, limit=100):
    """Publish missed occurrences in order, retaining their original report dates."""
    now = now or timezone.now()
    count = 0
    due = FlowSchedule.objects.filter(enabled=True, next_occurrence_at__lte=now).order_by("next_occurrence_at")
    for schedule_id in due.values_list("pk", flat=True)[:limit]:
        while count < limit:
            with transaction.atomic():
                schedule = FlowSchedule.objects.select_related("flow", "edited_by", "revision").get(pk=schedule_id)
                occurrence = schedule.next_occurrence_at
                if not schedule.enabled or occurrence is None or occurrence > now:
                    break
                following = next_occurrence(schedule.time, schedule.timezone, occurrence)
                if not FlowSchedule.objects.filter(
                    pk=schedule.pk, next_occurrence_at=occurrence, enabled=True,
                ).update(next_occurrence_at=following):
                    break
                revision = schedule.revision or current_revision(schedule.flow)
                report_date = occurrence.astimezone(ZoneInfo(schedule.timezone)).date() + timedelta(
                    days=schedule.report_offset
                )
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


def schedule_defaults():
    return {"enabled": False, "time": "06:00", "timezone": settings.TIME_ZONE, "report_offset": 0, "inputs": {}}
