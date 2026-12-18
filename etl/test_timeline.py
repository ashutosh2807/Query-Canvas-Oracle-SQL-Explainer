from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from organization.access import issue_assignment
from organization.models import Role, Section

from .models import FlowRun, FlowStepRun
from .services import enqueue, publish


class RunTimelineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_superuser("timeline-admin")
        cls.member = get_user_model().objects.create_user("timeline-member")
        issue_assignment(cls.manager, section=Section.FLOW, role=Role.MEMBER, user=cls.member)
        cls.report_date = date(2026, 11, 24)
        cls.definition = {
            "parameters": [{"name": "p_repdt", "type": "date"}, {"name": "p_limit", "type": "number"}],
            "steps": [{"id": "summary", "kind": "select", "sql": "SELECT 1 FROM DUAL"}],
        }
        cls.revision = publish(cls.manager, "Daily balances", "figures", cls.definition)

    def setUp(self):
        self.client.force_login(self.manager)

    def make_run(self, status, *, revision=None, report_date=None, mode=FlowRun.Mode.EXECUTE):
        run = enqueue(
            revision or self.revision, report_date or self.report_date, {"p_limit": 427}, self.manager, mode=mode,
        )
        run.status = status
        run.save(update_fields=("status",))
        return run

    def timeline(self, **params):
        return self.client.get(reverse("flow_manager"), {"date": self.report_date.isoformat(), **params})

    def rerun(self, run, **data):
        with patch("etl.views.oracle_profiles", return_value={"figures": {"test_available": True}}):
            return self.client.post(f"/flow-manager/runs/{run.pk}/rerun/", data)

    def test_each_workflow_has_one_row_and_previous_attempts_open_in_history(self):
        older = self.make_run(FlowRun.Status.SUCCEEDED)
        next_revision = publish(self.manager, "Daily balances", "figures", self.definition | {
            "steps": [{"id": "summary", "kind": "select", "sql": "SELECT 2 FROM DUAL"}],
        }, flow=self.revision.flow)
        latest = self.make_run(FlowRun.Status.FAILED, revision=next_revision)
        FlowRun.objects.filter(pk=older.pk).update(created_at=latest.created_at - timedelta(seconds=1))
        FlowStepRun.objects.create(
            run=latest, path="summary", step_id="summary", kind="insert", title="Insert", status="succeeded",
            detail={"row_count": 0},
        )
        other_date = self.make_run(FlowRun.Status.SUCCEEDED, report_date=self.report_date - timedelta(days=1))
        other_flow = publish(self.manager, "Daily limits", "figures", self.definition)
        other = self.make_run(FlowRun.Status.RUNNING, revision=other_flow)

        response = self.timeline()
        self.assertContains(response, "Last run")
        self.assertContains(response, "0 rows affected", count=1)
        for run in (latest, other):
            self.assertContains(response, f'data-run="{run.pk}"', count=1)
        for run in (older, other_date):
            self.assertNotContains(response, f'data-run="{run.pk}"')
        history = self.timeline(attempts=self.revision.flow_id)
        self.assertContains(history, "Run history")
        for run in (older, latest):
            self.assertContains(history, reverse("etl:run", args=[run.pk]))
        for run in (other, other_date):
            self.assertNotContains(history, reverse("etl:run", args=[run.pk]))

    def test_equal_creation_times_use_the_same_tie_break_for_timeline_and_rerun(self):
        first = self.make_run(FlowRun.Status.SUCCEEDED)
        second = self.make_run(FlowRun.Status.SUCCEEDED)
        FlowRun.objects.filter(pk__in=(first.pk, second.pk)).update(created_at=first.created_at)
        older, latest = sorted((first, second), key=lambda run: run.pk)
        self.assertContains(self.timeline(), f'data-run="{latest.pk}"', count=1)
        self.assertEqual(self.rerun(older, confirm="1").status_code, 409)
        self.assertEqual(self.rerun(latest, confirm="1").status_code, 302)

    def test_rerun_preserves_pinned_version_inputs_report_date_and_mode(self):
        original = self.make_run(FlowRun.Status.SUCCEEDED, mode=FlowRun.Mode.TEST)
        publish(self.manager, "Daily balances", "figures", self.definition | {
            "steps": [{"id": "summary", "kind": "select", "sql": "SELECT 2 FROM DUAL"}],
        }, flow=self.revision.flow)
        url = f"/flow-manager/runs/{original.pk}/rerun/"
        self.assertContains(self.client.get(url), "Re-run Daily balances")
        self.assertEqual(self.rerun(original).status_code, 400)
        response = self.rerun(original, confirm="1")
        queued = FlowRun.objects.exclude(pk=original.pk).get()
        self.assertRedirects(response, reverse("etl:run", args=[queued.pk]), fetch_redirect_response=False)
        self.assertEqual(
            (queued.revision_id, queued.inputs, queued.report_date, queued.mode, queued.status),
            (original.revision_id, original.inputs, original.report_date, original.mode, FlowRun.Status.QUEUED),
        )
        self.assertEqual(self.rerun(original, confirm="1").status_code, 409)
        self.assertEqual(FlowRun.objects.count(), 2)

    def test_latest_version_action_keeps_report_date_and_queues_only_when_confirmed(self):
        previous = self.make_run(FlowRun.Status.SUCCEEDED)
        latest = publish(self.manager, "Daily balances", "figures", self.definition | {
            "steps": [{"id": "summary", "kind": "select", "sql": "SELECT 2 FROM DUAL"}],
        }, flow=self.revision.flow)
        designer_url = reverse("etl:designer", args=[latest.flow_id])
        launch = f"{designer_url}?run_date={self.report_date.isoformat()}"

        timeline = self.timeline()
        self.assertContains(timeline, f'href="{launch}"')
        self.assertContains(timeline, "Run latest v2")
        confirmation = self.client.get(reverse("etl:run_rerun", args=[previous.pk]))
        self.assertContains(confirmation, "This attempt repeats v1")
        self.assertContains(confirmation, f'href="{launch}"')
        self.assertEqual(FlowRun.objects.count(), 1)

        run_setup = self.client.get(launch)
        self.assertEqual(run_setup.context["editor_data"]["report_date"], self.report_date.isoformat())
        self.assertTrue(run_setup.context["editor_data"]["open_run"])
        self.assertEqual(FlowRun.objects.count(), 1)

        with patch("etl.views.oracle_profiles", return_value={"figures": {"test_available": True}}):
            queued = self.client.post(reverse("etl:run_create", args=[latest.flow_id]), {
                "revision": latest.number, "report_date": self.report_date.isoformat(),
                "inputs": {"p_limit": 500},
            }, content_type="application/json")
        self.assertEqual(queued.status_code, 202)
        run = FlowRun.objects.get(pk=queued.json()["id"])
        self.assertEqual((run.revision_id, run.report_date, run.inputs["p_limit"]), (latest.pk, self.report_date, 500))

    def test_unresolved_older_outcome_blocks_execute_rerun_until_reconciled(self):
        unresolved = self.make_run(FlowRun.Status.UNKNOWN)
        last = self.make_run(FlowRun.Status.FAILED)
        FlowRun.objects.filter(pk=unresolved.pk).update(created_at=last.created_at - timedelta(seconds=1))
        self.assertContains(self.rerun(last, confirm="1"), "Reconcile", status_code=409)
        unresolved.reconciled_at = timezone.now()
        unresolved.save(update_fields=("reconciled_at",))
        self.assertEqual(self.rerun(last, confirm="1").status_code, 302)

    def test_queued_run_cannot_be_repeated_and_members_cannot_enqueue(self):
        queued = self.make_run(FlowRun.Status.QUEUED)
        self.assertEqual(self.rerun(queued, confirm="1").status_code, 409)
        url = f"/flow-manager/runs/{queued.pk}/rerun/"
        self.client.force_login(self.member)
        self.assertNotContains(self.timeline(), url)
        self.assertEqual(self.rerun(queued, confirm="1").status_code, 403)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.manager)
        self.assertEqual(csrf_client.post(url, {"confirm": "1"}).status_code, 403)
