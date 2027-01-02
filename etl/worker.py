"""Run published ETL definitions outside Django request processes."""

from contextlib import nullcontext
import logging
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from organization.access import can_manage
from organization.models import Section

from .models import FlowArtifact, FlowRun, FlowStepRun, MetadataJob, FlowRevision
from .oracle import OracleConfigurationError, OracleOperationError, open_oracle
from .services import enqueue, pinned_revision, plan_retry, table_parts


log = logging.getLogger(__name__)
MAX_ARTIFACT_BYTES = 64 * 1024 ** 2


class RunCancelled(Exception):
    pass


class SubflowError(Exception):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


class ChildOutputs(dict):
    def __init__(self, run, *, reused):
        from .definition import coerce_value

        types = {item["name"]: item["type"] for item in run.revision.definition["parameters"]}
        super().__init__({
            key: value if isinstance(value, dict) else coerce_value(value, types[key], key)
            for key, value in run.outputs.items()
        })
        self.receipt = {
            "id": str(run.id), "flow": run.revision.name, "status": run.status, "reused": reused,
            "url": reverse("etl:run", args=[run.id]),
        }


def _conflicts(resources, active):
    for profile, table, mode in resources:
        for other_profile, other_table, other_mode in active:
            if (
                profile == other_profile
                and (table == other_table or "*" in (table, other_table))
                and "w" in (mode, other_mode)
            ):
                return True
    return False


@transaction.atomic
def claim_next():
    active = {mode: set() for mode in FlowRun.Mode.values}
    live = Q(status=FlowRun.Status.RUNNING) | Q(status=FlowRun.Status.UNKNOWN, reconciled_at__isnull=True)
    running = FlowRun.objects.filter(live, parent__isnull=True)
    for mode, resources in running.values_list("mode", "revision__resources"):
        active[mode].update(tuple(resource) for resource in resources)
    # Jobs with a lower overall order are claimed first; ties keep queue order.
    queued = FlowRun.objects.filter(parent__isnull=True, status=FlowRun.Status.QUEUED).order_by(
        "revision__flow__priority", "created_at", "id",
    ).values_list("id", "mode", "revision__resources")
    for run_id, mode, resources in queued.iterator(chunk_size=64):
        if _conflicts(resources, active[mode]):
            continue
        now = timezone.now()
        updated = FlowRun.objects.filter(pk=run_id, status=FlowRun.Status.QUEUED).update(
            status=FlowRun.Status.RUNNING, started_at=now, heartbeat_at=now,
        )
        if updated:
            return FlowRun.objects.get(pk=run_id)
    return None


def recover_stale(before):
    now = timezone.now()
    stale = FlowRun.objects.filter(status=FlowRun.Status.RUNNING, heartbeat_at__lt=before)
    with transaction.atomic():
        ids = list(stale.values_list("id", flat=True))
        stale.filter(id__in=ids).update(
            status=FlowRun.Status.UNKNOWN, finished_at=now,
            error="The worker stopped reporting. Reconcile Oracle changes before starting another run.",
        )
        FlowStepRun.objects.filter(run_id__in=ids, status="running").update(
            status="unknown", finished_at=now, detail={"error": "The worker stopped reporting."},
        )


def heartbeat(root_ids):
    if root_ids:
        FlowRun.objects.filter(
            Q(id__in=root_ids) | Q(root_id__in=root_ids), status=FlowRun.Status.RUNNING,
        ).update(heartbeat_at=timezone.now())


def claim_metadata():
    queued = MetadataJob.objects.filter(status=FlowRun.Status.QUEUED).order_by("created_at")
    job_id = queued.values_list("id", flat=True).first()
    if job_id and queued.filter(pk=job_id).update(status=FlowRun.Status.RUNNING):
        return job_id
    return None


def process_metadata(job_id):
    job = MetadataJob.objects.select_related("requested_by").get(pk=job_id)
    try:
        if not can_manage(job.requested_by, Section.FLOW):
            raise OracleConfigurationError("Your Flow Manager access has ended.")
        owner, table = table_parts(job.table)
        with open_oracle(job.profile) as db:
            columns = db.table_columns(owner, table)
        if not columns:
            raise OracleConfigurationError("No accessible columns were found for that table.")
    except (ValueError, OracleOperationError) as error:
        job.status, job.error = FlowRun.Status.FAILED, str(error)[:1200]
    except Exception:
        log.exception("Metadata lookup failed for job %s", job_id)
        job.status, job.error = FlowRun.Status.FAILED, "Could not load Oracle columns."
    else:
        job.status, job.columns = FlowRun.Status.SUCCEEDED, columns
    job.finished_at = timezone.now()
    job.save(update_fields=("status", "columns", "error", "finished_at"))


class RunSession:
    def __init__(self, run, db):
        self.run = run
        self.db = db
        self.uncertain = False
        self.committed = 0

    def __getattr__(self, name):
        return getattr(self.db, name)

    def check_cancel(self):
        root = FlowRun.objects.filter(pk=self.run.root_id or self.run.pk).values("status", "cancel_requested").get()
        if root["status"] != FlowRun.Status.RUNNING or root["cancel_requested"]:
            raise RunCancelled("Cancellation requested. Open Oracle changes were rolled back.")

    def commit(self):
        self.check_cancel()
        self.uncertain = True
        self.db.commit()
        self.uncertain = False
        if self.run.mode == FlowRun.Mode.EXECUTE:
            self.committed += 1
            FlowRun.objects.filter(pk=self.run.pk).update(checkpoint_count=self.committed)

    def step_event(self, path, step, status, detail):
        now = timezone.now()
        values = {
            "step_id": step["id"], "kind": step["kind"], "title": step.get("title") or step["kind"],
            "status": status, "detail": detail,
        }
        if status == "running":
            self.check_cancel()
            values["started_at"] = now
        else:
            values["finished_at"] = now
        FlowStepRun.objects.update_or_create(run=self.run, path=path, defaults=values)

    def store_blob(self, data, filename):
        used = sum(self.run.artifacts.values_list("size", flat=True))
        if len(data) + used > MAX_ARTIFACT_BYTES:
            raise ValueError("The workflow exceeded its 64 MiB output file budget.")
        key = uuid4().hex
        settings.ETL_ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
        path = settings.ETL_ARTIFACT_ROOT / key
        try:
            with path.open("xb") as output:
                output.write(data)
            artifact = FlowArtifact.objects.create(
                run=self.run, filename=filename, size=len(data), storage_key=key,
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return {"artifact_id": str(artifact.id), "filename": artifact.filename, "size": artifact.size}

    def call_child(self, flow_id, inputs):
        self.check_cancel()
        number = self.run.revision.dependencies[str(flow_id)]
        revision = pinned_revision(flow_id, number)
        if FlowRun.objects.filter(
            flow_id=flow_id, mode=self.run.mode, status=FlowRun.Status.UNKNOWN, reconciled_at__isnull=True,
        ).exists():
            raise SubflowError(f"Review the uncertain outcome of {revision.name} before running it again.")
        previous = enqueue(
            revision, self.run.report_date, inputs, self.run.requested_by,
            mode=self.run.mode, parent=self.run, reuse=True,
        )
        reused = previous.parent_id != self.run.id or previous.status == FlowRun.Status.SUCCEEDED
        if not reused:
            shared = self.db if self.run.mode == FlowRun.Mode.TEST and self.run.revision.profile == revision.profile else None
            process_run(previous.id, shared_session=shared)
            previous.refresh_from_db()
        if previous.status != FlowRun.Status.SUCCEEDED:
            raise SubflowError(
                f"{revision.name} did not complete. {previous.error}", uncertain=previous.status == FlowRun.Status.UNKNOWN,
            )
        return ChildOutputs(previous, reused=reused)


def process_run(run_id, *, shared_session=None):
    from .engine import FlowExecutionError, execute_flow

    run = FlowRun.objects.select_related("revision", "requested_by").get(pk=run_id)
    if run.status != FlowRun.Status.RUNNING:
        return
    outputs, message = {}, ""
    status = FlowRun.Status.FAILED
    session = None
    try:
        if not can_manage(run.requested_by, Section.FLOW):
            raise OracleConfigurationError("The requester's Flow Manager access has ended.")
        connection = nullcontext(shared_session) if shared_session is not None else open_oracle(
            run.revision.profile, test=run.mode == FlowRun.Mode.TEST,
        )
        with connection as db:
            session = RunSession(run, db)
            try:
                session.check_cancel()
                outputs = execute_flow(
                    run.revision.definition, run.inputs, session, on_step=session.step_event,
                    run_subflow=session.call_child, store_blob=session.store_blob,
                )
                session.check_cancel()
                if run.mode == FlowRun.Mode.EXECUTE:
                    session.commit()
            except Exception:
                try:
                    db.rollback()
                except Exception:
                    session.uncertain = True
                    log.exception("Rollback failed for ETL run %s", run_id)
                raise
        status = FlowRun.Status.SUCCEEDED
    except Exception as error:
        uncertain = getattr(error, "uncertain", False) or bool(session and session.uncertain)
        if uncertain:
            status = FlowRun.Status.UNKNOWN
        elif isinstance(error, RunCancelled):
            status = FlowRun.Status.CANCELLED
        if isinstance(error, (ValueError, FlowExecutionError, OracleOperationError, RunCancelled, SubflowError)):
            message = str(error)[:1200]
        else:
            log.exception("ETL run %s failed", run_id)
            message = "Execution failed. See the step log for details."
        if session and session.committed:
            message += f" Earlier Oracle commits remain in effect ({session.committed})."
        if uncertain:
            message += " Reconcile Oracle changes before starting another run."

    finished = timezone.now()
    FlowRun.objects.filter(pk=run_id, status=FlowRun.Status.RUNNING).update(
        status=status, error=message, outputs=outputs if status == FlowRun.Status.SUCCEEDED else {},
        finished_at=finished, runtime_ms=int((finished - run.started_at).total_seconds() * 1000),
        failure=_failure_summary(run_id) if status == FlowRun.Status.FAILED else {},
    )
    if status != FlowRun.Status.SUCCEEDED:
        for artifact in run.artifacts.all():
            (settings.ETL_ARTIFACT_ROOT / artifact.storage_key).unlink(missing_ok=True)
            artifact.delete()
    if run.schedule_id:
        plan_retry(run_id)


def _failure_summary(run_id):
    """Point at the step that failed so a timeline row can say where a run stopped."""
    steps = list(FlowStepRun.objects.filter(run_id=run_id).order_by("pk"))
    position = next((index for index, step in enumerate(steps, start=1) if step.status == "failed"), None)
    if position is None:
        return {}
    step = steps[position - 1]
    error = step.detail.get("error") if isinstance(step.detail, dict) else ""
    # "Step 2 of 5" counts every step of the workflow, including the ones not reached.
    definition = FlowRevision.objects.filter(runs__pk=run_id).values_list("definition", flat=True).first()
    total = len(definition.get("steps") or []) if isinstance(definition, dict) else 0
    return {
        "step_id": step.step_id, "title": step.title, "path": step.path,
        "error": str(error or "The step failed.")[:1200], "index": position, "total": max(total, len(steps)),
    }


def artifact_data(artifact):
    return {
        "id": str(artifact.id), "filename": artifact.filename, "size": artifact.size,
        "url": reverse("etl:artifact", args=[artifact.id]),
    }
