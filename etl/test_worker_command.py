"""Exercise the worker entry point against fresh, on-disk SQLite state."""

import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import MagicMock, patch


class WorkerCommandTests(TestCase):
    def test_worker_drains_workflows_and_data_desk_transfers_together(self):
        with TemporaryDirectory(prefix="querycanvas-etl-") as directory:
            path = Path(directory)
            system_keys = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG")
            env = {key: os.environ[key] for key in system_keys if key in os.environ}
            env.update({
                "DATABASE_URL": (path / "worker.sqlite3").as_uri().replace("file:", "sqlite:", 1),
                "DJANGO_SETTINGS_MODULE": "querycanvas.settings",
                "DRIVE_STORAGE_ROOT": str(path / "drive"),
                "DRIVE_RECOVERY_ROOT": str(path / "recovery"),
                "ETL_ARTIFACT_ROOT": str(path / "artifacts"),
                "PYTHONIOENCODING": "utf-8",
                "SECRET_KEY": "isolated-worker-test-key",
            })
            worker = subprocess.run(
                [sys.executable, "-c", "from etl.test_worker_command import exercise_worker; exercise_worker()"],
                cwd=Path(__file__).resolve().parent.parent,
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
            self.assertEqual(worker.returncode, 0, worker.stdout + worker.stderr)
            self.assertIn("Workflows and Data Desk transfer completed", worker.stdout)


def exercise_worker():
    """Seed a temporary database and launch the real worker with a test driver."""
    import django
    from django.contrib.auth import get_user_model
    from django.core.management import call_command, execute_from_command_line
    from django.utils import timezone

    with patch("dotenv.load_dotenv", return_value=False):
        django.setup()
    from data_desk.jobs import create_job, output_path
    from data_desk.models import JobStatus, TransferJob, TransferKind

    from .models import FlowRun, FlowSchedule
    from .connection_service import connection_states, save_connection
    from .oracle import oracle_target_fingerprint
    from .services import enqueue, publish

    call_command("migrate", interactive=False, verbosity=0)
    user = get_user_model().objects.create_superuser("worker-test")
    save_connection(user, {
        "name": "health-fixture", "dsn": "not-a-real-host:1521/TEST", "username": "PROBE_TEST",
        "password": "synthetic-credential", "test_only": False, "routines": [], "test_profile": "",
    })

    def flow(title, table):
        return publish(user, title, "mock-oracle", {
            "parameters": [
                {"name": "p_repdt", "type": "date", "mode": "in"},
                {"name": "result", "type": "number", "mode": "out"},
            ],
            "steps": [{
                "id": "update", "kind": "update", "sql": f"UPDATE {table} SET READY = 1 WHERE DAY = :p_repdt",
                "output": "result",
            }],
        })

    scheduled_at = timezone.localtime(timezone.now()).replace(microsecond=0) - timedelta(minutes=2)
    scheduled_date = scheduled_at.date() - timedelta(days=1)
    manual_date = date(2026, 11, 24)
    manual = enqueue(flow("Manual", "SOURCE_ONE"), manual_date, {}, user)
    scheduled_flow = flow("Scheduled", "SOURCE_TWO")
    schedule = FlowSchedule.objects.create(
        flow=scheduled_flow.flow, edited_by=user, time=scheduled_at.time(), timezone="Asia/Kolkata",
        enabled=True, report_offset=-1, next_occurrence_at=scheduled_at,
    )
    target = oracle_target_fingerprint("health-fixture")
    report_sql = "SELECT 11 AS COUNTED FROM DUAL"
    transfer = create_job(TransferJob(
        owner=user, name="Worker export", kind=TransferKind.EXPORT, profile="health-fixture",
        target_fingerprint=target, config={"queries": [{"name": "report", "sql": report_sql, "format": "csv"}]},
    ))

    # All three jobs must start even when workflow slots are occupied.
    started = Barrier(3, timeout=12)

    class OracleSession:
        def execute_sql(self, sql, bindings, **kwargs):
            expected = manual_date if "SOURCE_ONE" in sql else scheduled_date
            assert bindings == {"p_repdt": expected}, bindings
            started.wait()
            return 7

        def commit(self):
            pass

        def rollback(self):
            pass

    @contextmanager
    def connection(profile, *, test):
        assert profile == "mock-oracle" and not test
        yield OracleSession()

    @contextmanager
    def transfer_connection(profile, *, expected_target):
        assert profile == "health-fixture" and expected_target == target
        session = MagicMock()
        report_cursor = session.connection.cursor.return_value.__enter__.return_value
        report_cursor.description = [("COUNTED",)]
        report_cursor.fetchmany.side_effect = [[(11,)], []]

        def execute(sql, binds=None, **kwargs):
            if sql == "SET TRANSACTION READ ONLY":
                return
            assert sql == report_sql and binds == {}, (sql, binds)
            started.wait()

        report_cursor.execute.side_effect = execute
        yield session

    driver = MagicMock(Error=RuntimeError)
    cursor = driver.connect.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (1,)
    with (
        patch("etl.worker.open_oracle", connection),
        patch("data_desk.jobs.open_oracle", transfer_connection),
        patch("etl.oracle.import_module", return_value=driver),
    ):
        execute_from_command_line(["manage.py", "run_etl_worker", "--workers", "2", "--data-workers", "1", "--once"])

    assert connection_states()["health-fixture"]["status"] == "live"
    assert cursor.execute.call_args.args == ("SELECT 1 FROM DUAL", {})
    manual.refresh_from_db()
    scheduled = FlowRun.objects.get(schedule=schedule)
    assert scheduled.report_date == scheduled_date, scheduled.report_date
    assert scheduled.scheduled_for == scheduled_at, scheduled.scheduled_for
    for run in (manual, scheduled):
        assert run.status == FlowRun.Status.SUCCEEDED, (run.status, run.error)
        assert run.steps.get().detail["row_count"] == 7
        assert int(run.outputs["result"]) == 7
    transfer.refresh_from_db()
    assert transfer.status == JobStatus.SUCCEEDED, (transfer.status, transfer.message)
    assert [record["name"] for record in transfer.files] == ["report.csv"], transfer.files
    assert output_path(transfer, "report.csv").read_text(encoding="utf-8-sig").splitlines() == ["COUNTED", "11"]
    print("Workflows and Data Desk transfer completed")
