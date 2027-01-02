"""Ordered job groups: a chain of workflows that runs one job after another.

A group run advances one item at a time. Each item queues an ordinary top-level
``FlowRun`` and waits for it, so a group reuses the worker's queue, resource
locking and cancellation without holding a worker slot while it waits. The
worker's maintenance loop calls ``advance`` on every tick; the state lives in
the database, so a restarted worker picks up where it stopped.
"""

from __future__ import annotations

import logging

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from organization.access import can_manage
from organization.models import Section

from .models import Flow, FlowRun, JobGroup, JobGroupItem, JobGroupRun, JobGroupRunItem
from .services import FlowServiceError, current_revision, enqueue, normalized_inputs

log = logging.getLogger(__name__)
ACTIVE = (FlowRun.Status.QUEUED, FlowRun.Status.RUNNING)
SETTLED_BAD = (FlowRun.Status.FAILED, FlowRun.Status.CANCELLED)


class GroupError(FlowServiceError):
    pass


def group_config(group):
    """The validated schedule configuration stored on a group (same shape as a job)."""
    from .scheduling import default_config

    stored = group.schedule if isinstance(group.schedule, dict) else {}
    config = default_config()
    config.update({key: stored[key] for key in (
        "time", "timezone", "report_offset", "rule", "day_rules", "holiday", "repeat", "retry",
    ) if key in stored})
    return config


def _flow(value):
    try:
        return Flow.objects.get(pk=str(value))
    except (Flow.DoesNotExist, ValueError, TypeError, AttributeError) as error:
        raise GroupError("Choose a published workflow for every job in the group.") from error


def _revision(flow):
    if not flow.revision_number:
        raise GroupError(f"{flow.name} has no published version.")
    return current_revision(flow)


def save_group(user, data, *, group=None, expected=None):
    """Create or edit a group and its ordered jobs from a JSON payload."""
    data = data if isinstance(data, dict) else {}
    name = (data.get("name") or "").strip() if isinstance(data.get("name"), str) else ""
    if not 1 <= len(name) <= 160:
        raise GroupError("Give the group a name up to 160 characters.")
    description = (data.get("description") or "").strip() if isinstance(data.get("description"), str) else ""
    if len(description) > 400:
        raise GroupError("Keep the description under 400 characters.")
    on_failure = data.get("on_failure") or JobGroup.Failure.STOP
    if on_failure not in JobGroup.Failure.values:
        raise GroupError("Choose whether a failed job stops the group.")
    priority = data.get("priority", 100)
    if isinstance(priority, bool) or not isinstance(priority, int) or not 1 <= priority <= 9999:
        raise GroupError("Priority must be between 1 and 9999.")
    raw_items = data.get("items", [])
    if not isinstance(raw_items, list) or len(raw_items) > 200:
        raise GroupError("A group can hold up to 200 jobs.")
    items, seen, position = [], set(), 0
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise GroupError("Each job entry must be an object.")
        flow = _flow(raw.get("flow"))
        if flow.pk in seen:
            raise GroupError(f"{flow.name} appears twice in this group.")
        seen.add(flow.pk)
        position += 1
        enabled = raw.get("enabled", True)
        if type(enabled) is not bool:
            raise GroupError("Choose whether each job runs with the group.")
        note = (raw.get("note") or "").strip() if isinstance(raw.get("note"), str) else ""
        if len(note) > 200:
            raise GroupError("Keep each job note under 200 characters.")
        inputs = raw.get("inputs") or {}
        if not isinstance(inputs, dict):
            raise GroupError("Job inputs must be an object.")
        items.append((flow, position, enabled, inputs, note))
    with transaction.atomic():
        if group:
            group = JobGroup.objects.select_for_update().get(pk=group.pk)
            if expected is not None and expected != group.updated_at.isoformat():
                raise GroupError("This group changed since you opened it. Reload before saving.")
        else:
            group = JobGroup(owner=user)
        if JobGroup.objects.exclude(pk=group.pk).filter(name__iexact=name).exists():
            raise GroupError("A group with this name already exists.")
        group.name, group.description, group.on_failure, group.priority = name, description, on_failure, priority
        group.edited_by = user
        group.save()
        old = {item.flow_id: item for item in group.items.all()}
        keep = set()
        for flow, position, enabled, inputs, note in items:
            revision = _revision(flow)
            try:
                normalized_inputs(revision, timezone.localdate(), inputs)
            except ValueError as error:
                raise GroupError(f"{flow.name}: {error}") from error
            item = old.get(flow.pk) or JobGroupItem(group=group, flow=flow)
            item.order, item.enabled, item.inputs, item.note = position, enabled, inputs, note
            item.save()
            keep.add(item.pk)
        for item in old.values():
            if item.pk not in keep:
                item.delete()
        if not any(item.enabled for item in group.items.all()):
            group.enabled = False
            group.next_occurrence_at = None
            group.save(update_fields=("enabled", "next_occurrence_at"))
    return group


def save_group_schedule(user, group, data, *, expected=None):
    """Validate and store a group's schedule; enabling computes the next run."""
    from .holidays import lookup
    from .scheduling import ScheduleError, next_occurrence, validate_config, validate_timezone

    data = data if isinstance(data, dict) else {}
    first = group.items.select_related("flow").order_by("order").first()
    try:
        config = validate_config(data, profile=first.flow.profile if first else "")
        timezone_name = validate_timezone(config["timezone"])
        enabled = data.get("enabled") is True
        if enabled and not group.items.filter(enabled=True).exists():
            raise ScheduleError("Add at least one enabled job before scheduling this group.")
    except ValueError as error:
        raise GroupError(str(error)) from error
    if expected is not None and str(expected) != str(group.updated_at.isoformat()):
        raise GroupError("This group changed since you opened it. Reload before saving.")
    holidays, _, warning = lookup(config["holiday"], first.flow.profile if first else "")
    occurrence, info = (None, {})
    if enabled:
        occurrence, info = next_occurrence(config, timezone.now(), holidays)
    group.schedule = {**config, "info": info, "warning": warning[:400]}
    group.enabled, group.next_occurrence_at, group.edited_by = enabled, occurrence, user
    group.save(update_fields=("schedule", "enabled", "next_occurrence_at", "edited_by", "updated_at"))
    return group


def start_group_run(group, user, *, report_date=None, inputs=None, trigger=JobGroupRun.Trigger.MANUAL,
                    scheduled_for=None, resume_from=None, commit=True):
    """Create a group run with a snapshot of its jobs, in order.

    ``resume_from`` (an item order) keeps only that job and the ones after it.
    """
    report_date = report_date or timezone.localdate()
    inputs = inputs if isinstance(inputs, dict) else {}
    items = list(group.items.select_related("flow").order_by("order"))
    if resume_from is not None:
        items = [item for item in items if item.order >= resume_from]
    if not items:
        raise GroupError("This group has no jobs to run.")
    if scheduled_for is not None:
        group_run, created = JobGroupRun.objects.get_or_create(
            group=group, scheduled_for=scheduled_for,
            defaults={"requested_by": user, "trigger": trigger, "report_date": report_date, "inputs": inputs},
        )
        if not created:
            return group_run
    else:
        if JobGroupRun.objects.filter(group=group, status__in=ACTIVE).exists():
            raise GroupError("This group is already running. Wait for it to finish or cancel it.")
        group_run = JobGroupRun.objects.create(
            group=group, requested_by=user, trigger=trigger, report_date=report_date, inputs=inputs,
        )
    for offset, item in enumerate(items, start=1):
        JobGroupRunItem.objects.create(
            group_run=group_run, item=item, flow=item.flow, title=item.flow.name, order=offset,
        )
    return group_run


def resume_group_run(previous, user, from_order=None):
    """Continue a finished group run from the first job that did not succeed."""
    if previous.status in ACTIVE:
        raise GroupError("This group is still running.")
    items = list(previous.items.order_by("order"))
    if from_order is None:
        failed = [item for item in items if item.status not in ("succeeded", "skipped")]
        if not failed:
            raise GroupError("Every job in this group run succeeded. Nothing to resume.")
        from_order = failed[0].order
    group = previous.group
    group_run = JobGroupRun.objects.create(
        group=group, requested_by=user, trigger=JobGroupRun.Trigger.RESUME, report_date=previous.report_date,
        inputs=previous.inputs, resumed_from=previous, resumed_at_order=from_order,
    )
    kept = [item for item in items if item.order >= from_order]
    for offset, item in enumerate(kept, start=1):
        JobGroupRunItem.objects.create(
            group_run=group_run, item=item.item, flow=item.flow, title=item.title, order=offset,
        )
    return group_run


def _finish(group_run, status, message, now):
    group_run.status, group_run.error, group_run.finished_at = status, message, now
    group_run.save(update_fields=("status", "error", "finished_at"))


def _latest_run(item):
    return item.runs.order_by("-created_at").first()


def _settle(item, now):
    """Inspect the run behind a running item. Returns True when the item settled."""
    run = _latest_run(item)
    if run is None:
        item.status, item.error, item.finished_at = "failed", "No run was created for this job.", now
        item.save(update_fields=("status", "error", "finished_at"))
        return True
    if run.status == FlowRun.Status.SUCCEEDED:
        item.status, item.error, item.finished_at = "succeeded", "", now
    elif run.status in SETTLED_BAD:
        item.status, item.error, item.finished_at = "failed", run.error or run.get_status_display(), now
    elif run.status == FlowRun.Status.UNKNOWN:
        item.status, item.error = "unknown", f"{run.error} Open the run to record a reconciliation."
        item.finished_at = now
    else:
        return False
    item.save(update_fields=("status", "error", "finished_at"))
    return True


def step_group_run(group_run_id, now):
    """Move one group run forward by at most one job. Safe to call repeatedly."""
    with transaction.atomic():
        group_run = JobGroupRun.objects.select_for_update().select_related("group", "requested_by").get(
            pk=group_run_id,
        )
        if group_run.status not in ACTIVE:
            return
        items = list(group_run.items.all())
        if group_run.status == FlowRun.Status.QUEUED and any(item.status != "pending" for item in items):
            group_run.status, group_run.started_at = FlowRun.Status.RUNNING, group_run.started_at or now
            group_run.save(update_fields=("status", "started_at"))
        running = [item for item in items if item.status == "running"]
        if running:
            item = running[0]
            if not _settle(item, now):
                return
            group_run.status, group_run.started_at = FlowRun.Status.RUNNING, group_run.started_at or now
            if item.status in ("failed", "unknown"):
                remaining = [other for other in items if other.status == "pending"]
                if item.status == "unknown" or group_run.group.on_failure == JobGroup.Failure.STOP:
                    JobGroupRunItem.objects.filter(pk__in=[other.pk for other in remaining]).update(
                        status="skipped", finished_at=now,
                    )
                    group_run.error = f"{item.title} failed. " + (
                        "Reconcile the run before resuming this group." if item.status == "unknown"
                        else "Later jobs were skipped."
                    )
                    _finish(group_run, FlowRun.Status.FAILED, group_run.error, now)
                    return
                # Continue with the next job; the group still reports the failure at the end.
        pending = [item for item in items if item.status == "pending"]
        if not pending:
            failed = [item for item in items if item.status in ("failed", "unknown")]
            if failed:
                _finish(group_run, FlowRun.Status.FAILED,
                        f"{failed[0].title} failed. {failed[0].error}", now)
            else:
                _finish(group_run, FlowRun.Status.SUCCEEDED, "", now)
            return
        if group_run.status == FlowRun.Status.QUEUED:
            group_run.status, group_run.started_at = FlowRun.Status.RUNNING, now
            group_run.save(update_fields=("status", "started_at"))
        item = pending[0]
        revision = _revision(item.flow)
        requester = group_run.requested_by or group_run.group.owner
        if not can_manage(requester, Section.FLOW):
            JobGroupRunItem.objects.filter(pk=item.pk).update(
                status="skipped", finished_at=now, error="The requester's Flow Manager access has ended.",
            )
            _finish(group_run, FlowRun.Status.FAILED,
                   "The requester's Flow Manager access has ended. Resume this group as an administrator.", now)
            return
        inputs = {**group_run.inputs, **(item.item.inputs if item.item else {})}
        try:
            run = enqueue(revision, group_run.report_date, inputs, requester)
        except ValueError as error:
            item.status, item.error, item.finished_at = "failed", str(error)[:1200], now
            item.save(update_fields=("status", "error", "finished_at"))
            return
        run.group_item = item
        run.save(update_fields=("group_item",))
        item.status, item.started_at, item.finished_at, item.error = "running", now, None, ""
        item.save(update_fields=("status", "started_at", "finished_at", "error"))


def advance(now=None):
    """Called by the worker: give every active group run a chance to move."""
    now = now or timezone.now()
    # Active groups share the worker; a lower group order gets its next job queued first.
    ids = list(JobGroupRun.objects.filter(status__in=ACTIVE).order_by("group__priority", "created_at").values_list("pk", flat=True))
    for group_run_id in ids:
        try:
            step_group_run(group_run_id, now)
        except Exception:  # one broken group run must not stall the others
            log.exception("Job group run %s could not advance", group_run_id)


def cancel_group_run(group_run, user):
    """Cancel the active job and skip the rest of the group."""
    now = timezone.now()
    with transaction.atomic():
        group_run = JobGroupRun.objects.select_for_update().get(pk=group_run.pk)
        if group_run.status not in ACTIVE:
            raise GroupError("This group run already finished.")
        for item in group_run.items.filter(status="running"):
            run = _latest_run(item)
            if run is not None:
                if not FlowRun.objects.filter(pk=run.pk, status=FlowRun.Status.QUEUED).update(
                    status=FlowRun.Status.CANCELLED, cancel_requested=True, finished_at=now,
                ):
                    FlowRun.objects.filter(pk=run.pk, status=FlowRun.Status.RUNNING).update(cancel_requested=True)
            item.status, item.finished_at = "cancelled", now
            item.save(update_fields=("status", "finished_at"))
        group_run.items.filter(status="pending").update(status="skipped", finished_at=now)
        _finish(group_run, FlowRun.Status.CANCELLED, f"Cancelled by {user.get_username()}.", now)
    return group_run


def group_data(group, *, include_items=True):
    config = group_config(group)
    from .scheduling import describe

    try:
        text = describe(config)
    except Exception:
        text = ""
    data = {
        "id": str(group.pk), "name": group.name, "description": group.description,
        "on_failure": group.on_failure, "priority": group.priority, "enabled": group.enabled,
        "schedule": config, "description_text": text, "next_occurrence_at": group.next_occurrence_at,
        "next_info": (group.schedule or {}).get("info") or {}, "warning": (group.schedule or {}).get("warning") or "",
        "updated_at": group.updated_at.isoformat(),
    }
    if include_items:
        group_items = list(group.items.select_related("flow").order_by("order"))
        latest = {}
        runs = FlowRun.objects.filter(
            flow_id__in=[item.flow_id for item in group_items], parent__isnull=True,
        ).order_by("flow_id", "-created_at").values_list("flow_id", "status", "finished_at", "attempt")
        for flow_id, status, finished_at, attempt in runs:
            latest.setdefault(flow_id, {"status": status, "finished_at": finished_at, "attempt": attempt})
        data["items"] = [
            {"id": str(item.pk), "flow_id": str(item.flow_id), "name": item.flow.name, "order": item.order,
             "enabled": item.enabled, "inputs": item.inputs, "note": item.note,
             "revision": item.flow.revision_number, "last_run": latest.get(item.flow_id)}
            for item in group_items
        ]
    return data


def group_run_data(group_run):
    items = []
    for item in group_run.items.select_related("flow").order_by("order"):
        run = _latest_run(item)
        items.append({
            "order": item.order, "title": item.title, "flow_id": str(item.flow_id), "status": item.status,
            "error": item.error, "started_at": item.started_at, "finished_at": item.finished_at,
            "run": {"id": str(run.pk), "url": reverse("etl:run", args=[run.pk]), "status": run.status,
                    "attempt": run.attempt} if run else None,
        })
    active = group_run.status in ACTIVE
    resume_from = next((item["order"] for item in items if item["status"] not in ("succeeded", "skipped")), None)
    return {
        "id": str(group_run.pk), "group_id": str(group_run.group_id), "group_name": group_run.group.name,
        "trigger": group_run.trigger, "report_date": group_run.report_date, "scheduled_for": group_run.scheduled_for,
        "status": group_run.status, "status_label": group_run.get_status_display(), "error": group_run.error,
        "created_at": group_run.created_at, "started_at": group_run.started_at, "finished_at": group_run.finished_at,
        "inputs": group_run.inputs, "items": items, "active": active,
        "can_resume": not active and resume_from is not None, "resume_from": resume_from,
        "resumed_from": str(group_run.resumed_from_id) if group_run.resumed_from_id else None,
    }
