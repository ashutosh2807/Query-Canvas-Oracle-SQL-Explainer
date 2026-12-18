from contextlib import nullcontext
from datetime import date, datetime, time
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from organization.access import issue_assignment
from organization.models import Role, Section

from .models import FlowRun
from .services import enqueue, publish
from .worker import claim_next, process_run


class WalkthroughTests(TestCase):
    path = "/flow-manager/walkthrough/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser("walkthrough-admin")
        cls.member = users.create_user("walkthrough-member")
        issue_assignment(cls.admin, section=Section.FLOW, role=Role.MEMBER, user=cls.member)

    def test_walkthrough_uses_flow_manager_read_permissions(self):
        self.assertEqual(self.client.get(self.path).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("walkthrough-outsider"))
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.client.force_login(self.member)
        page = self.client.get(self.path)
        self.assertContains(page, "Flow Manager walkthrough")
        self.assertNotContains(page, 'href="/flow-manager/designer/new/"')
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.path), 'href="/flow-manager/designer/new/"')

    def test_read_only_example_returns_the_report_date(self):
        self.client.force_login(self.admin)
        page = self.client.get(self.path)
        self.assertEqual(page.status_code, 200)
        example_sql = page.context["report_date_sql"]
        self.assertContains(page, example_sql)
        revision = publish(self.admin, "Report date check", "fixture", {
            "parameters": [
                {"name": "p_repdt", "type": "date", "mode": "in"},
                {"name": "returned_date", "type": "date", "mode": "out"},
            ],
            "steps": [{"id": "read", "kind": "select", "sql": example_sql, "output": "returned_date"}],
        })
        report_date = date(2026, 11, 24)
        run = enqueue(revision, report_date, {}, self.admin)
        self.assertEqual(claim_next().id, run.id)

        session = Mock()
        session.execute_sql.return_value = datetime.combine(report_date, time.min)
        with patch("etl.worker.open_oracle", return_value=nullcontext(session)):
            process_run(run.id)

        run.refresh_from_db()
        session.execute_sql.assert_called_once_with(
            example_sql, {"p_repdt": report_date}, fetch_scalar=True, bind_types={"p_repdt": "date"},
        )
        self.assertEqual(run.status, FlowRun.Status.SUCCEEDED)
        self.assertEqual(run.outputs, {"returned_date": report_date.isoformat()})
