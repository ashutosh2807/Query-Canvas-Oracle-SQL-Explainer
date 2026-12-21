import json
import os
from contextlib import nullcontext
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from organization.access import issue_assignment
from organization.models import Role, Section


class DataDeskJobTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.superuser = users.objects.create_superuser(username="station-admin")
        self.owner = users.objects.create_user(username="owner")
        self.other = users.objects.create_user(username="other")
        for account in (self.owner, self.other):
            issue_assignment(self.superuser, section=Section.FLOW, role=Role.ADMIN, user=account)
        self.client.force_login(self.owner)
        storage = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(
            ETL_ARTIFACT_ROOT=storage, DRIVE_STORAGE_ROOT=Path(storage) / "drive",
            DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        self.profiles = {
            "testing": {"dsn": "test-db.example.invalid/TEST", "user": "REPORTS", "password_env": "DATA_DESK_TEST_PASSWORD"},
        }
        self.enterContext(patch.dict(os.environ, {
            "ETL_ORACLE_PROFILES": json.dumps(self.profiles), "DATA_DESK_REPORT_PROFILES": "",
        }))

    def enqueue(self):
        return self.client.post(reverse("data_desk:jobs"), {
            "kind": "export", "profile": "testing", "config": {
                "name": "Daily report", "queries": [{"name": "daily", "sql": "select 1 from dual", "format": "csv"}],
            },
        }, content_type="application/json")

    def test_export_files_and_saved_workflows_are_owner_scoped(self):
        response = self.enqueue()
        self.assertEqual(response.status_code, 201, response.content)
        payload = response.json()
        self.assertEqual(payload["status"], "queued")
        saved = self.client.post(reverse("data_desk:workflows"), {
            "name": "Daily batch", "kind": "export", "profile": "testing", "config": payload["config"],
        }, content_type="application/json")
        self.assertEqual(saved.status_code, 201, saved.content)
        self.assertIn("config", self.client.get(saved.json()["url"]).json())
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("data_desk:job", args=[payload["id"]])).status_code, 404)
        self.assertEqual(self.client.get(saved.json()["url"]).status_code, 404)

    def test_cancelling_a_queued_job_leaves_no_work_to_claim(self):
        from data_desk.jobs import claim_next

        job = self.enqueue().json()
        response = self.client.post(job["cancel_url"])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["status"], "cancelled")
        self.assertIsNone(claim_next())

    def test_job_deletion_is_owner_scoped_and_removes_only_its_artifacts_after_commit(self):
        from data_desk.jobs import job_directory
        from data_desk.models import JobStatus, TransferJob

        job = TransferJob.objects.get(pk=self.enqueue().json()["id"])
        job.status = JobStatus.SUCCEEDED
        job.finished_at = timezone.now()
        job.save(update_fields=("status", "finished_at"))
        sibling = TransferJob.objects.get(pk=self.enqueue().json()["id"])
        report = job_directory(job.pk) / "reports" / "finance" / "daily.csv"
        report.parent.mkdir(parents=True)
        report.write_text("TOTAL\n1\n", encoding="utf-8")
        sibling_dir = job_directory(sibling.pk)
        sibling_dir.mkdir(parents=True)
        sibling_artifact = sibling_dir / "input.csv"
        sibling_artifact.write_text("CODE\n003\n", encoding="utf-8")

        url = reverse("data_desk:job", args=[job.pk])
        self.assertEqual(self.client.get(url).json()["delete_url"], url)
        self.client.force_login(self.other)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertTrue(TransferJob.objects.filter(pk=job.pk).exists())
        self.assertTrue(report.is_file())

        self.client.force_login(self.owner)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            response = self.client.delete(url)
            self.assertEqual(response.status_code, 204, response.content)
            self.assertFalse(TransferJob.objects.filter(pk=job.pk).exists())
            self.assertTrue(report.is_file())
        self.assertEqual(len(callbacks), 1)
        self.assertFalse(job_directory(job.pk).exists())
        self.assertTrue(sibling_artifact.is_file())
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_active_jobs_must_finish_or_be_cancelled_before_deletion(self):
        from data_desk.jobs import claim_next
        from data_desk.models import JobStatus, TransferJob

        job = self.enqueue().json()
        for status in (JobStatus.QUEUED, JobStatus.RUNNING):
            with self.subTest(status=status):
                if status == JobStatus.RUNNING:
                    self.assertEqual(str(claim_next()), job["id"])
                current = self.client.get(job["url"]).json()
                self.assertIsNone(current["delete_url"])
                with self.captureOnCommitCallbacks(execute=True) as callbacks:
                    response = self.client.delete(job["url"])
                self.assertEqual(response.status_code, 409, response.content)
                self.assertEqual(callbacks, [])
                self.assertEqual(TransferJob.objects.get(pk=job["id"]).status, status)

    def test_report_sql_is_validated_before_planning_saving_or_queueing(self):
        from data_desk.models import SavedWorkflow, TransferJob

        payload = {"kind": "export", "profile": "testing", "name": "Invalid report",
                   "config": {"queries": [{"name": "invalid", "sql": "COMMIT"}]}}
        for endpoint in ("plan", "workflows", "jobs"):
            with self.subTest(endpoint=endpoint):
                response = self.client.post(reverse(f"data_desk:{endpoint}"), payload, content_type="application/json")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn("SELECT", response.json()["error"])
        self.assertFalse(SavedWorkflow.objects.exists())
        self.assertFalse(TransferJob.objects.exists())

    def test_export_allowlist_uses_exact_profile_names(self):
        from data_desk.models import TransferJob

        with patch.dict(os.environ, {"DATA_DESK_REPORT_PROFILES": " TESTING, reporting "}):
            self.assertEqual(self.enqueue().status_code, 403)
            page = self.client.get(reverse("data_desk:index"))
            self.assertFalse(page.context["profiles"]["testing"]["report_allowed"])
        self.assertFalse(TransferJob.objects.exists())
        with patch.dict(os.environ, {"DATA_DESK_REPORT_PROFILES": " reporting , testing "}):
            self.assertEqual(self.enqueue().status_code, 201)

    def test_removed_report_profile_blocks_worker_connection_and_retry(self):
        from data_desk.jobs import claim_next, process_job
        from data_desk.models import TransferJob

        job = self.enqueue().json()
        with patch.dict(os.environ, {"DATA_DESK_REPORT_PROFILES": "reporting"}), patch(
            "data_desk.jobs.open_oracle",
        ) as connect:
            process_job(claim_next())
            connect.assert_not_called()
            result = self.client.get(job["url"]).json()
            self.assertEqual(result["status"], "failed")
            self.assertIn("enabled for Data Desk report exports", result["message"])
            self.assertEqual(self.client.post(result["retry_url"]).status_code, 403)
        self.assertEqual(TransferJob.objects.count(), 1)

    def test_retry_revalidates_stored_export_config_before_queueing(self):
        from data_desk.models import JobStatus, TransferJob

        job = self.enqueue().json()
        TransferJob.objects.filter(pk=job["id"]).update(status=JobStatus.FAILED, config={"queries": []})
        response = self.client.post(reverse("data_desk:retry", args=[job["id"]]))
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(TransferJob.objects.count(), 1)

    def test_can_save_source_only_import_and_load_target_columns_separately(self):
        saved = self.client.post(reverse("data_desk:workflows"), {
            "name": "Repeated worksheets", "kind": "import", "config": {"combine_sections": True, "header_row": 3},
        }, content_type="application/json")
        self.assertEqual(saved.status_code, 201, saved.content)
        self.assertEqual(saved.json()["profile"], "")
        session = Mock(profile=SimpleNamespace(call_timeout_ms=20000))
        metadata = [{"name": "CODE", "data_type": "VARCHAR2", "required": True}]
        with patch("data_desk.views.open_oracle", return_value=nullcontext(session)) as connection, patch(
            "data_desk.importing.inspect_target", return_value=metadata,
        ) as inspect:
            target = self.client.post(reverse("data_desk:target"), {"profile": "testing", "table": "REPORTS.STAGE"},
                                      content_type="application/json")
        self.assertEqual(target.json()["columns"], metadata)
        connection.assert_called_once_with("testing")
        inspect.assert_called_once_with(session, "REPORTS.STAGE")
        self.assertEqual(session.connection.call_timeout, 5000)

    def test_owner_can_download_export_save_to_drive_and_retry(self):
        from data_desk.jobs import claim_next, process_job
        from drive.models import Entry

        job = self.enqueue().json()

        def simulate_export(session, config, root, progress):
            self.assertEqual(config["queries"][0]["sql"], "select 1 from dual")
            progress(1, 2, "Writing report")
            target = root / "daily.csv"
            target.write_bytes(b"TOTAL\r\n1\r\n")
            return [target]

        with patch("data_desk.jobs.open_oracle", return_value=nullcontext(Mock())), patch(
            "data_desk.exporting.run_export", side_effect=simulate_export,
        ):
            process_job(claim_next())
        result = self.client.get(job["url"]).json()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["done"], result["total"])
        [file] = result["files"]
        self.assertEqual(file["filename"], "daily.csv")
        download = self.client.get(file["url"])
        self.assertEqual(b"".join(download.streaming_content), b"TOTAL\r\n1\r\n")
        save = self.client.post(file["save_url"], {}, content_type="application/json")
        self.assertEqual(save.status_code, 201, save.content)
        entry = Entry.objects.get(pk=save.json()["entry"]["id"])
        self.assertEqual(entry.name, "daily.csv")
        self.assertEqual(entry.owner_id, self.owner.pk)
        self.assertEqual(entry.parent.system_folder, "user_home")
        retry = self.client.post(result["retry_url"])
        self.assertEqual(retry.status_code, 201, retry.content)
        self.assertEqual(retry.json()["config"], result["config"])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(file["url"]).status_code, 404)
        self.assertEqual(self.client.post(file["save_url"], {}, content_type="application/json").status_code, 404)

    def test_connection_target_change_blocks_execution_and_retry(self):
        from data_desk.jobs import claim_next, process_job

        job = self.enqueue().json()
        self.assertNotIn("target_fingerprint", job)
        self.profiles["testing"]["dsn"] = "replacement-db.example.invalid/TEST"
        with patch.dict(os.environ, {"ETL_ORACLE_PROFILES": json.dumps(self.profiles)}), patch(
            "etl.oracle._open_profile",
        ) as connect:
            process_job(claim_next())
            result = self.client.get(job["url"]).json()
            self.assertEqual(result["status"], "failed")
            self.assertIn("Oracle connection target", result["message"])
            self.assertEqual(self.client.post(result["retry_url"]).status_code, 409)
        connect.assert_not_called()

    def test_older_queue_item_without_target_fails_closed(self):
        from data_desk.jobs import claim_next, process_job
        from data_desk.models import TransferJob

        job = self.enqueue().json()
        TransferJob.objects.filter(pk=job["id"]).update(target_fingerprint="")
        with patch("etl.oracle._open_profile") as connect:
            process_job(claim_next())
        connect.assert_not_called()
        result = self.client.get(job["url"]).json()
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["retry_url"])
        self.assertEqual(self.client.post(reverse("data_desk:retry", args=[result["id"]])).status_code, 409)

    def test_import_claims_serialize_connection_aliases_without_blocking_exports(self):
        from data_desk.jobs import claim_next, create_job
        from data_desk.models import TransferJob
        from etl.oracle import oracle_target_fingerprint

        self.profiles["alias"] = self.profiles["testing"].copy()
        self.profiles["separate"] = self.profiles["testing"] | {"dsn": "other-db.example.invalid/TEST"}

        def enqueue_import(profile, table):
            return create_job(TransferJob(
                owner=self.owner, name=table, kind="import", profile=profile,
                target_fingerprint=oracle_target_fingerprint(profile), config={"table": table},
            ))

        with patch.dict(os.environ, {"ETL_ORACLE_PROFILES": json.dumps(self.profiles)}):
            unqualified = enqueue_import("testing", "STAGE")
            qualified = enqueue_import("testing", "REPORTS.STAGE")
            alias = enqueue_import("alias", "REPORTS.STAGE")
            separate = enqueue_import("separate", "REPORTS.STAGE")
            export = self.enqueue().json()
        start = timezone.now() - timedelta(seconds=5)
        for index, item in enumerate((unqualified, qualified, alias, separate)):
            TransferJob.objects.filter(pk=item.pk).update(created_at=start + timedelta(seconds=index))
        self.assertEqual(claim_next(), unqualified.pk)
        self.assertEqual(claim_next(), separate.pk)
        self.assertEqual(str(claim_next()), export["id"])
        self.assertIsNone(claim_next())
        TransferJob.objects.filter(pk=unqualified.pk).update(status="succeeded")
        self.assertEqual(claim_next(), qualified.pk)
        self.assertIsNone(claim_next())
        TransferJob.objects.filter(pk=qualified.pk).update(status="succeeded")
        self.assertEqual(claim_next(), alias.pk)

    def test_import_queue_revalidates_source_and_does_not_repeat_a_completed_import(self):
        from data_desk.jobs import claim_next, process_job

        self.enterContext(patch.dict(os.environ, {"DATA_DESK_REPORT_PROFILES": "reporting"}))
        config = {
            "table": "REPORTS.STAGE", "mapping": {"CODE": "Code", "AMOUNT": "Amount", "REPORT_DATE": "Date"},
            "source_columns": ["Code", "Amount", "Date"],
        }

        def form(settings):
            return {
                "file": SimpleUploadedFile("data.csv", b"Code,Amount,Date\r\n00017,12.50,2026-12-16\r\n"),
                "config": json.dumps(settings),
            }

        with patch("data_desk.views.upload_scanner", return_value=("fake", "fake")), patch("data_desk.views.scan_upload"):
            preview = self.client.post(reverse("data_desk:preview"), form(config))
            self.assertEqual(preview.status_code, 200, preview.content)
            self.assertEqual(preview.json()["rows"], [["00017", "12.50", "2026-12-16"]])
            duplicate = dict(config, mapping={"CODE": "Code", "AMOUNT": "Code"})
            invalid = self.client.post(reverse("data_desk:jobs"), {"kind": "import", "profile": "testing", **form(duplicate)})
            self.assertEqual(invalid.status_code, 400, invalid.content)
            self.assertIsNone(claim_next())
            enqueue = self.client.post(reverse("data_desk:jobs"), {"kind": "import", "profile": "testing", **form(config)})
        self.assertEqual(enqueue.status_code, 201, enqueue.content)
        job = enqueue.json()
        session = Mock()
        metadata, writer = Mock(), Mock()
        metadata.fetchall.return_value = [
            ("CODE", "VARCHAR2", "N", None, None, 10, "B", 10, "N", None, "NO", "AL32UTF8"),
            ("AMOUNT", "NUMBER", "N", 7, 2, 0, None, 22, "N", None, "NO", "AL32UTF8"),
            ("REPORT_DATE", "DATE", "N", None, None, 0, None, 7, "N", None, "NO", "AL32UTF8"),
        ]
        writer.getbatcherrors.return_value = []
        writer.rowcount = 1
        session.operation.side_effect = lambda *_: nullcontext()
        session.connection.cursor.side_effect = [nullcontext(metadata), nullcontext(writer)]

        with patch("data_desk.jobs.open_oracle", return_value=nullcontext(session)):
            process_job(claim_next())
        writer.executemany.assert_called_once_with(
            'INSERT INTO "REPORTS"."STAGE" ("CODE", "AMOUNT", "REPORT_DATE") VALUES (:1, :2, :3)',
            [("00017", Decimal("12.50"), datetime(2026, 12, 16))],
            batcherrors=True,
        )
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        result = self.client.get(job["url"]).json()
        self.assertEqual((result["status"], result["message"]), ("succeeded", "Imported 1 row."))
        self.assertIsNone(result["retry_url"])
        self.assertEqual(self.client.post(reverse("data_desk:retry", args=[result["id"]])).status_code, 409)
