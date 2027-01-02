from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError, close_old_connections
from django.utils import timezone

from bi.datasets import claim_dataset, heartbeat_datasets, process_dataset
from bi import pdf_exports, periods
from data_desk.jobs import claim_next as claim_transfer
from data_desk.jobs import heartbeat as heartbeat_transfers
from data_desk.jobs import process_job as process_transfer
from data_desk.jobs import prune_jobs

from ...connection_service import claim_probe, process_probe, schedule_probes
from ...groups import advance
from ...holidays import refresh_all
from ...models import FlowRun, JobGroupRun, MetadataJob
from ...oracle import OracleConfigurationError
from ...services import group_schedule_due, retry_due, schedule_due
from ...worker import claim_metadata, claim_next, heartbeat, process_metadata, process_run, recover_stale


def _process(handler, key):
    close_old_connections()
    try:
        handler(key)
    finally:
        close_old_connections()


class Command(BaseCommand):
    help = "Process Oracle workflows, metadata, connection checks, Data Desk transfers, BI datasets and PDF exports."

    def add_arguments(self, parser):
        parser.add_argument("--workers", type=int, default=4, help="Concurrent workflow and metadata jobs (default: 4).")
        parser.add_argument("--data-workers", type=int, default=3, help="Concurrent Data Desk transfers in the same process (default: 3).")
        parser.add_argument("--once", action="store_true", help="Dispatch and drain the current queues, then exit.")

    def handle(self, *args, **options):
        workers = options["workers"]
        data_workers = options["data_workers"]
        if not 1 <= workers <= 32:
            raise CommandError("Choose between 1 and 32 worker slots.")
        if not 1 <= data_workers <= 16:
            raise CommandError("Choose between 1 and 16 Data Desk workers.")
        self.stdout.write(f"ETL worker started with {workers} workflow slots and {data_workers} Data Desk transfer slots.")
        running = {}
        oracle_check = None
        maintenance_at = timezone.now()
        with (
            ThreadPoolExecutor(max_workers=workers, thread_name_prefix="oracle-etl") as pool,
            ThreadPoolExecutor(max_workers=data_workers, thread_name_prefix="data-desk") as transfers,
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="oracle-health") as monitoring,
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="bi-dataset") as datasets,
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="bi-period") as reports,
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="bi-pdf") as pdfs,
        ):
            try:
                while True:
                    active = {process_run: [], process_metadata: [], process_transfer: [], process_dataset: [],
                              periods.process: [], pdf_exports.process: []}
                    for future, (handler, job_id) in tuple(running.items()):
                        if future.done():
                            del running[future]
                            error = future.exception()
                            if error:
                                self.stderr.write(f"Worker job {job_id} stopped: {type(error).__name__}")
                            else:
                                active[handler].append(job_id)
                    try:
                        now = timezone.now()
                        heartbeat(active[process_run])
                        if now >= maintenance_at:
                            heartbeat_transfers(active[process_transfer])
                            heartbeat_datasets(active[process_dataset], now)
                            periods.maintenance(active[periods.process], now)
                            pdf_exports.maintenance(active[pdf_exports.process], now)
                            prune_jobs(now)
                            try:
                                schedule_probes(now)
                            except OracleConfigurationError:
                                pass  # Settings reports the configuration error.
                            try:
                                refresh_all(now=now)
                            except OperationalError:
                                raise
                            except Exception:
                                self.stderr.write("A holiday table could not be refreshed.")
                            schedule_due(now)
                            group_schedule_due(now)
                            retry_due(now)
                            recover_stale(now - timedelta(minutes=3))
                            MetadataJob.objects.filter(
                                status=FlowRun.Status.RUNNING, created_at__lt=now - timedelta(minutes=10),
                            ).exclude(pk__in=active[process_metadata]).update(
                                status=FlowRun.Status.FAILED, error="The metadata worker stopped reporting.",
                                finished_at=now,
                            )
                            maintenance_at = now + timedelta(seconds=15)
                        if oracle_check is not None and oracle_check.done():
                            if oracle_check.exception():
                                self.stderr.write("An Oracle connection check stopped before reporting.")
                            oracle_check = None
                        if oracle_check is None:
                            ticket = claim_probe()
                            if ticket:
                                oracle_check = monitoring.submit(_process, process_probe, ticket)
                        for _ in range(workers - len(active[process_run]) - len(active[process_metadata])):
                            job_id = claim_metadata()
                            if job_id:
                                running[pool.submit(_process, process_metadata, job_id)] = (process_metadata, job_id)
                                continue
                            run = claim_next()
                            if run is None:
                                break
                            running[pool.submit(_process, process_run, run.id)] = (process_run, run.id)
                        for _ in range(data_workers - len(active[process_transfer])):
                            job_id = claim_transfer()
                            if job_id is None:
                                break
                            running[transfers.submit(_process, process_transfer, job_id)] = (process_transfer, job_id)
                        if not active[process_dataset]:
                            job = claim_dataset()
                            if job:
                                running[datasets.submit(_process, process_dataset, job)] = (process_dataset, job)
                        if not active[periods.process]:
                            job = periods.claim()
                            if job:
                                running[reports.submit(_process, periods.process, job)] = (periods.process, job)
                        if not active[pdf_exports.process]:
                            job = pdf_exports.claim()
                            if job:
                                running[pdfs.submit(_process, pdf_exports.process, job)] = (pdf_exports.process, job)
                    except OperationalError as error:
                        if "locked" not in str(error).lower():
                            raise
                        sleep(0.2)
                        continue
                    # Job groups advance one job at a time between claim cycles.
                    advance(timezone.now())
                    if options["once"] and not running and oracle_check is None:
                        if not JobGroupRun.objects.filter(status__in=("queued", "running")).exists():
                            break
                    sleep(0.4 if running or oracle_check else 1)
            except KeyboardInterrupt:
                self.stdout.write("Finishing the current Oracle jobs before stopping.")