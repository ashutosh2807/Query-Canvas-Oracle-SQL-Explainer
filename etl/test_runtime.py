from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from .models import FlowRun, FlowSchedule
from .oracle import OracleOperationError
from .services import enqueue, publish, schedule_due
from .worker import claim_next, process_run, recover_stale


class OracleSession:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0
        self.affected_rows = 3

    def execute_sql(self, sql, bindings, *, fetch_scalar=False, **kwargs):
        if "FAIL_ME" in sql:
            raise OracleOperationError("Oracle execution failed for fixture.")
        return self.affected_rows

    def call_function(self, name, args, return_type, **kwargs):
        return b"PK\x03\x04fixture"

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class RuntimeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("etl-admin", password="example")
        self.day = date(2026, 11, 24)
        self.db = OracleSession()
        self.client.force_login(self.user)

    def publish(self, name="Import", steps=None, flow=None):
        definition = {
            "parameters": [
                {"name": "p_repdt", "type": "date", "mode": "in"},
                {"name": "total", "type": "number", "mode": "out"},
            ],
            "steps": steps or [
                {"id": "load", "kind": "update", "sql": "UPDATE load_target SET flag = 1 WHERE d = :d",
                 "binds": {"d": "p_repdt"}, "output": "total"},
            ],
        }
        return publish(self.user, name, "testprofile", definition, flow=flow)

    @contextmanager
    def connection(self, *args, **kwargs):
        yield self.db

    def finish(self, run):
        with patch("etl.worker.open_oracle", self.connection):
            process_run(run.id)
        run.refresh_from_db()
        return run

    def test_queued_run_pins_revision_and_writes_auditable_row_count(self):
        version = self.publish()
        run = enqueue(version, self.day, {}, self.user)
        self.publish(name="Import v2", flow=version.flow)
        self.assertEqual(claim_next().id, run.id)
        self.finish(run)
        self.assertEqual(run.status, FlowRun.Status.SUCCEEDED)
        self.assertEqual(run.revision_id, version.id)
        self.assertEqual(int(run.outputs["total"]), 3)
        self.assertEqual(run.steps.get().detail["row_count"], 3)
        self.assertEqual(self.db.commits, 1)

    def test_failed_run_rolls_back_and_keeps_step_details(self):
        version = self.publish(steps=[{"id": "load", "kind": "delete", "sql": "DELETE FROM FAIL_ME"}])
        run = enqueue(version, self.day, {}, self.user)
        claim_next()
        self.finish(run)
        self.assertEqual(run.status, FlowRun.Status.FAILED)
        self.assertEqual(run.steps.get().status, "failed")
        self.assertEqual(self.db.rollbacks, 1)
        self.assertEqual(self.db.commits, 0)

    def test_zero_affected_rows_are_a_visible_successful_result_by_default(self):
        self.db.affected_rows = 0
        run = self.finish_claimed(enqueue(self.publish(), self.day, {}, self.user))

        self.assertEqual(run.status, FlowRun.Status.SUCCEEDED)
        self.assertEqual(self.db.commits, 1)
        summary = self.client.get(f"/flow-manager/api/runs/{run.id}/?view=summary").json()
        self.assertEqual(summary["affected_rows"], 0)

    def test_required_rows_fail_before_autocommit_when_no_rows_match(self):
        self.db.affected_rows = 0
        version = self.publish(steps=[{
            "id": "load", "kind": "insert", "sql": "INSERT INTO destination SELECT 1 FROM dual",
            "require_rows": True, "autocommit": True,
        }])
        run = self.finish_claimed(enqueue(version, self.day, {}, self.user))

        self.assertEqual(run.status, FlowRun.Status.FAILED)
        self.assertIn("affected 0 rows", run.error)
        self.assertEqual(run.steps.get().detail["row_count"], 0)
        self.assertEqual(self.db.commits, 0)
        self.assertEqual(self.db.rollbacks, 1)

    def test_queue_allows_independent_targets_and_serializes_same_target(self):
        version = self.publish()
        independent = self.publish("Independent", [{"id": "other", "kind": "delete", "sql": "DELETE FROM other_target"}])
        one = enqueue(version, self.day, {}, self.user)
        repeated = enqueue(version, self.day, {}, self.user)
        other = enqueue(independent, self.day, {}, self.user)
        FlowRun.objects.filter(pk=one.pk).update(created_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(claim_next().id, one.id)
        self.assertEqual(claim_next().id, other.id)
        self.assertIsNone(claim_next())
        self.finish(one)
        self.assertEqual(claim_next().id, repeated.id)

    def test_daily_schedule_catches_up_and_deduplicates_business_date(self):
        version = self.publish()
        now = timezone.make_aware(datetime.combine(self.day, time(3)))
        schedule = FlowSchedule.objects.create(
            flow=version.flow, edited_by=self.user, time=time(1), timezone="Asia/Kolkata",
            enabled=True, report_offset=-1, next_occurrence_at=now - timedelta(hours=2),
        )
        self.assertEqual(schedule_due(now), 1)
        self.assertEqual(schedule_due(now), 0)
        run = FlowRun.objects.get(schedule=schedule)
        expected = timezone.localtime(now - timedelta(hours=2)).date() - timedelta(days=1)
        self.assertEqual(run.report_date, expected)

    def test_stale_execution_is_indeterminate(self):
        version = self.publish()
        run = enqueue(version, self.day, {}, self.user)
        claim_next()
        FlowRun.objects.filter(pk=run.pk).update(heartbeat_at=timezone.now() - timedelta(minutes=10))
        recover_stale(timezone.now() - timedelta(minutes=2))
        run.refresh_from_db()
        self.assertEqual(run.status, FlowRun.Status.UNKNOWN)
        self.assertIsNone(claim_next())

    def test_uncertain_run_blocks_conflicting_work_until_reconciled(self):
        version = self.publish()
        one = self.finish_claimed(enqueue(version, self.day, {}, self.user))
        FlowRun.objects.filter(pk=one.pk).update(status=FlowRun.Status.UNKNOWN)
        queued = enqueue(version, self.day, {}, self.user)
        self.assertIsNone(claim_next())
        response = self.client.post(
            f"/flow-manager/api/runs/{one.id}/reconcile/",
            {"note": "Checked the dated load in the target database."},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(claim_next().id, queued.id)

    def test_recent_designer_view_is_private_and_csrf_is_required(self):
        version = self.publish()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.get(f"/flow-manager/designer/{version.flow_id}/").status_code, 200)
        self.assertContains(self.client.get("/flow-manager/?tab=recent"), "Import")
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post("/flow-manager/api/flows/", {}, content_type="application/json").status_code, 403)
        self.client.force_login(get_user_model().objects.create_user("unassigned"))
        self.assertEqual(self.client.get("/flow-manager/?tab=recent").status_code, 403)

    def test_child_reuse_pins_version_and_records_the_link(self):
        child = self.publish("Child")
        parent = self.publish("Parent", [{
            "id": "call", "kind": "subflow", "flow": str(child.flow_id), "outputs": {"total": "total"},
        }])
        first = self.finish_claimed(enqueue(parent, self.day, {}, self.user))
        newer_child = self.publish("Child updated", flow=child.flow)
        second = self.finish_claimed(enqueue(parent, self.day, {}, self.user))
        self.assertEqual(first.children.get().revision_id, child.id)
        self.assertNotEqual(first.children.get().revision_id, newer_child.id)
        self.assertEqual(first.outputs, second.outputs)
        self.assertFalse(second.children.exists())
        self.assertTrue(second.steps.get().detail["child_run"]["reused"])
        self.assertEqual(second.steps.get().detail["child_run"]["id"], str(first.children.get().id))

    def test_function_blob_is_owned_by_an_access_controlled_run(self):
        revision = publish(self.user, "Spreadsheet", "testprofile", {
            "parameters": [{"name": "workbook", "type": "blob", "mode": "out"}],
            "steps": [{
                "id": "excel", "kind": "call_function", "target": "REPORTING.AS_XLSX.FUNCTION_NAME",
                "return_type": "blob", "output": "workbook", "filename": "report.xlsx",
            }],
        })
        with TemporaryDirectory() as directory:
            from pathlib import Path

            with self.settings(ETL_ARTIFACT_ROOT=Path(directory)):
                run = self.finish_claimed(enqueue(revision, self.day, {}, self.user))
                response = self.client.get(f"/flow-manager/api/runs/{run.id}/")
                artifact = response.json()["artifacts"][0]
                response = self.client.get(artifact["url"])
                self.assertIn('filename="report.xlsx"', response.headers["Content-Disposition"])
                self.assertEqual(b"".join(response.streaming_content), b"PK\x03\x04fixture")
                response.close()
                self.client.force_login(get_user_model().objects.create_user("no-files"))
                self.assertEqual(self.client.get(artifact["url"]).status_code, 403)

    def test_guided_insert_is_published_with_its_reads_and_writes(self):
        version = self.publish(steps=[{
            "id": "map", "kind": "insert", "table": 'REPORTING."Load.Results"',
            "source_select": "SELECT amount AS input_amount FROM source_table",
            "mappings": {"AMOUNT": "INPUT_AMOUNT"},
        }])
        self.assertIn('INSERT INTO "REPORTING"."Load.Results"', version.definition["steps"][0]["sql"])
        edges = {(edge["target"], edge["label"]) for edge in version.lineage["edges"]}
        self.assertIn(("table:SOURCE_TABLE", "reads"), edges)
        self.assertIn(("table:REPORTING.LOAD.RESULTS", "writes"), edges)
        page = self.client.get("/flow-manager/lineage/?table=source")
        self.assertContains(page, "SOURCE_TABLE")
        self.assertNotContains(page, "REPORTING.LOAD.RESULTS")

    def test_schedule_keeps_its_published_revision_through_later_publication(self):
        original = self.publish()
        now = timezone.make_aware(datetime.combine(self.day, time(9)))
        occurrence = now - timedelta(hours=1)
        schedule = FlowSchedule.objects.create(
            flow=original.flow, revision=original, edited_by=self.user, time=time(8), timezone="Asia/Kolkata",
            enabled=True, next_occurrence_at=occurrence,
        )
        self.publish(name="Draft promoted afterward", flow=original.flow)
        schedule_due(now)
        self.assertEqual(FlowRun.objects.get(schedule=schedule).revision_id, original.id)

    def finish_claimed(self, run):
        self.assertEqual(claim_next().id, run.id)
        return self.finish(run)
