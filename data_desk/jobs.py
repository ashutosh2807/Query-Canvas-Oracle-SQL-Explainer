"""Queue state and private files for background Oracle transfers."""

import logging
import os
from datetime import timedelta
from pathlib import Path
from shutil import rmtree
from time import monotonic

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from etl.oracle import OracleOperationError, open_oracle
from organization.access import can_manage
from organization.models import Section

from .models import JobStatus, TransferJob, TransferKind


MAX_INPUT_BYTES = 64 * 1024 ** 2
MAX_OUTPUT_BYTES = 512 * 1024 ** 2
ARTIFACT_DAYS = 7
SOURCE_EXTENSIONS = frozenset({".xls", ".xlsm", ".xlsx", ".csv", ".tsv", ".txt"})
ACTIVE_STATUSES = (JobStatus.QUEUED, JobStatus.RUNNING)
log = logging.getLogger(__name__)


class TransferError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class TransferCancelled(Exception):
    pass


def allowed_report_profiles():
    configured = os.environ.get("DATA_DESK_REPORT_PROFILES", "").strip()
    if not configured:
        return None
    return frozenset(name.strip() for name in configured.split(",") if name.strip())


def require_report_profile(profile):
    allowed = allowed_report_profiles()
    if allowed is not None and profile not in allowed:
        raise TransferError("Choose an Oracle connection enabled for Data Desk report exports.", 403)


def job_directory(job_id):
    return Path(settings.ETL_ARTIFACT_ROOT).resolve() / "data-desk" / job_id.hex


def source_path(job):
    return job_directory(job.id) / ("input" + Path(job.source_filename).suffix.lower())


def output_path(job, name):
    root = (job_directory(job.id) / "reports").resolve()
    result = (root / name).resolve()
    if root not in result.parents:
        raise TransferError("The report path is invalid.", 404)
    return result


def write_input(chunks, directory, filename):
    suffix = Path(filename).suffix.lower()
    if suffix not in SOURCE_EXTENSIONS:
        raise TransferError("Choose an Excel, CSV, TSV, or TXT source file.", 415)
    size = 0
    path = directory / ("input" + suffix)
    with path.open("xb") as stream:
        for chunk in chunks:
            size += len(chunk)
            if size > MAX_INPUT_BYTES:
                raise TransferError("An import file can be up to 64 MiB.", 413)
            stream.write(chunk)
    if not size:
        raise TransferError("The source file is empty.")
    return path


@transaction.atomic
def create_job(job):
    # An account can enqueue a batch without monopolizing the shared queue.
    if TransferJob.objects.filter(owner=job.owner, status__in=ACTIVE_STATUSES).count() >= 20:
        raise TransferError("Your queue is full. Wait for a job to finish.", 409)
    job.save(force_insert=True)
    return job


@transaction.atomic
def claim_next():
    # The same table can be named with or without its schema. Imports using the
    # same connection or an alias of that connection share one execution slot.
    busy_profiles, busy_targets = set(), set()
    running_imports = TransferJob.objects.filter(kind=TransferKind.IMPORT, status=JobStatus.RUNNING)
    for profile, fingerprint in running_imports.values_list("profile", "target_fingerprint"):
        busy_profiles.add(profile)
        if fingerprint:
            busy_targets.add(fingerprint)
    queued = TransferJob.objects.filter(status=JobStatus.QUEUED).only(
        "id", "kind", "profile", "target_fingerprint",
    ).order_by("created_at", "id")
    for candidate in queued.iterator(chunk_size=64):
        if candidate.kind == TransferKind.IMPORT and (
            candidate.profile in busy_profiles or candidate.target_fingerprint in busy_targets
        ):
            continue
        now = timezone.now()
        if queued.filter(pk=candidate.pk).update(status=JobStatus.RUNNING, started_at=now, heartbeat_at=now,
                                                  message="Connecting to Oracle…"):
            return candidate.pk
    return None


def heartbeat(job_ids):
    if job_ids:
        TransferJob.objects.filter(pk__in=job_ids, status=JobStatus.RUNNING).update(heartbeat_at=timezone.now())


def prune_jobs(now):
    for job_id, kind in TransferJob.objects.filter(
        status=JobStatus.RUNNING, heartbeat_at__lt=now - timedelta(minutes=3),
    ).values_list("id", "kind"):
        is_import = kind == TransferKind.IMPORT
        if TransferJob.objects.filter(pk=job_id, status=JobStatus.RUNNING,
                                      heartbeat_at__lt=now - timedelta(minutes=3)).update(
            status=JobStatus.UNKNOWN if is_import else JobStatus.FAILED, finished_at=now,
            message="The worker stopped reporting. Verify any Oracle changes before repeating this import." if is_import
            else "The worker stopped before publishing the export.",
        ):
            rmtree(job_directory(job_id), ignore_errors=True)
    expired = TransferJob.objects.filter(finished_at__lt=now - timedelta(days=ARTIFACT_DAYS)).exclude(files=[])
    for job_id in expired.values_list("id", flat=True).iterator(chunk_size=64):
        expired.filter(pk=job_id).update(files=[])
        rmtree(job_directory(job_id), ignore_errors=True)


@transaction.atomic
def cancel_job(job):
    current = TransferJob.objects.select_for_update().filter(pk=job.pk).first()
    if current is None:
        raise TransferError("That item was not found.", 404)
    if current.status not in ACTIVE_STATUSES:
        raise TransferError("This transfer has already finished.", 409)
    if current.committing:
        raise TransferError("The transfer is finishing and can no longer be cancelled.", 409)
    current.cancel_requested = True
    current.message = "Cancellation requested."
    if current.status == JobStatus.QUEUED:
        current.status = JobStatus.CANCELLED
        current.finished_at = timezone.now()
        current.message = "Transfer cancelled."
        transaction.on_commit(lambda: rmtree(job_directory(current.id), ignore_errors=True))
    current.save(update_fields=("cancel_requested", "status", "finished_at", "message"))
    return current


@transaction.atomic
def delete_job(job):
    current = TransferJob.objects.select_for_update().filter(pk=job.pk, owner_id=job.owner_id).first()
    if current is None:
        raise TransferError("That item was not found.", 404)
    if current.status in ACTIVE_STATUSES:
        raise TransferError("Wait for this transfer to finish or cancel it before deleting it.", 409)
    directory = job_directory(current.pk)
    current.delete()
    transaction.on_commit(lambda: rmtree(directory, ignore_errors=True))


def _reserve_completion(job):
    # The queue may request cancellation until the final import commit or artifact publish.
    if not TransferJob.objects.filter(pk=job.pk, status=JobStatus.RUNNING, cancel_requested=False).update(committing=True):
        raise TransferCancelled


class ImportSession:
    def __init__(self, job, session):
        self.job = job
        self.session = session
        self.committed = False

    def __getattr__(self, name):
        return getattr(self.session, name)

    def commit(self):
        _reserve_completion(self.job)
        self.session.commit()
        self.committed = True


def _files_for_job(job, paths):
    root = (job_directory(job.id) / "reports").resolve()
    files = []
    total_bytes = 0
    for path in paths:
        path = (root / path).resolve()
        if root not in path.parents or not path.is_file():
            raise TransferError("An export finished without a valid report file.")
        size = path.stat().st_size
        total_bytes += size
        if total_bytes > MAX_OUTPUT_BYTES:
            raise TransferError("The total export exceeds 512 MiB. Split the batch into smaller jobs.")
        files.append({"name": path.relative_to(root).as_posix(), "size": size})
    return files


def process_job(job_id):
    from .exporting import run_export
    from .importing import run_import

    job = TransferJob.objects.select_related("owner").get(pk=job_id)
    if job.status != JobStatus.RUNNING:
        return
    directory = job_directory(job_id)
    written = []
    import_session = None
    last_progress = -1.0

    def progress(done, total, message):
        nonlocal last_progress
        now = monotonic()
        if now - last_progress < 0.3 and done != total:
            return
        if not TransferJob.objects.filter(pk=job_id, status=JobStatus.RUNNING, cancel_requested=False).update(
            done=max(0, int(done or 0)), total=max(0, int(total or 0)), message=str(message)[:800], heartbeat_at=timezone.now(),
        ):
            raise TransferCancelled
        last_progress = now
        if job.kind == TransferKind.EXPORT:
            size = sum(path.stat().st_size for path in (directory / "reports").rglob("*") if path.is_file())
            if size > MAX_OUTPUT_BYTES:
                raise TransferError("The total export exceeds 512 MiB. Split the batch into smaller jobs.")

    try:
        if not can_manage(job.owner, Section.FLOW):
            raise TransferError("The requester's Flow Manager access has ended.")
        if job.kind == TransferKind.EXPORT:
            require_report_profile(job.profile)
        progress(0, 0, "Connecting to Oracle…")
        with open_oracle(job.profile, expected_target=job.target_fingerprint) as session:
            if job.kind == TransferKind.IMPORT:
                import_session = ImportSession(job, session)
                count = run_import(import_session, source_path(job), job.source_filename, job.config, progress)
                message = f"Imported {count:,} {'row' if count == 1 else 'rows'}."
            else:
                output_directory = directory / "reports"
                output_directory.mkdir(parents=True, exist_ok=True)
                written = _files_for_job(job, run_export(session, job.config, output_directory, progress))
                if not written:
                    raise TransferError("The export produced no report files.")
                message = f"{len(written)} {'file' if len(written) == 1 else 'files'} ready to download."
        if job.kind == TransferKind.EXPORT:
            _reserve_completion(job)
        status = JobStatus.SUCCEEDED
    except TransferCancelled:
        status, message = JobStatus.CANCELLED, "Transfer cancelled."
    except (ValueError, OracleOperationError) as error:
        is_uncertain = job.kind == TransferKind.IMPORT and (getattr(error, "uncertain", False) or (import_session and import_session.committed))
        status = JobStatus.UNKNOWN if is_uncertain else JobStatus.FAILED
        message = "The Oracle outcome is uncertain. Verify any changes before repeating this import." if is_uncertain else str(error)[:800]
    except Exception:
        log.exception("Data Desk transfer %s failed", job_id)
        if job.kind == TransferKind.IMPORT and TransferJob.objects.filter(pk=job_id, committing=True).exists():
            status, message = JobStatus.UNKNOWN, "Verify any Oracle changes before repeating this import."
        else:
            status, message = JobStatus.FAILED, "Could not finish the transfer. Check the file or connection and try again."
    now = timezone.now()
    completed = status == JobStatus.SUCCEEDED
    TransferJob.objects.filter(pk=job_id, status=JobStatus.RUNNING).update(
        status=status, message=message, finished_at=now, files=written if completed else [],
        done=F("total") if completed else F("done"),
    )
    if status != JobStatus.SUCCEEDED or job.kind == TransferKind.IMPORT:
        rmtree(directory, ignore_errors=True)
