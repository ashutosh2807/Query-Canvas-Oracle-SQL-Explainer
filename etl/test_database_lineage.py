from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from organization.access import issue_assignment
from organization.models import Role, Section

from .database_lineage import MAX_RELATIONSHIPS, PAGE_SIZE, browse_database
from .oracle import OracleOperationError
from .services import publish


class OracleDatabaseCatalogTests(SimpleTestCase):
    def setUp(self):
        profile = SimpleNamespace(test_only=False, call_timeout_ms=5000)
        self.session = MagicMock()
        self.session.operation.side_effect = lambda _: nullcontext()
        self.open_profile = self.enterContext(patch("etl.database_lineage._open_profile", return_value=nullcontext(self.session)))
        self.enterContext(patch("etl.database_lineage._load_profiles", return_value={"warehouse": profile}))
        self.cursor = self.session.connection.cursor.return_value.__enter__.return_value

    def test_pages_across_schemas_with_bound_literal_filters(self):
        self.cursor.fetchmany.side_effect = [
            [("APP", f"TABLE_{i}", "TABLE", "VALID") for i in range(PAGE_SIZE + 1)],
            [("APP", "APP"), ("REPORTS", "APP")],
        ]
        literal = "A%'_B"
        result = browse_database("warehouse", schema="App", search=literal, column="REPORT_DATE", kind="TABLE", page=2)
        self.assertEqual(len(result["objects"]), PAGE_SIZE)
        self.assertTrue(result["has_next"])
        self.assertEqual(result["objects"][0], {"owner": "APP", "name": "TABLE_0", "kind": "TABLE", "status": "VALID"})
        self.assertEqual(result["schemas"], ["APP", "REPORTS"])
        self.assertEqual(result["scope"], "App")
        statement, binds = self.cursor.execute.call_args_list[0].args
        self.assertTrue(statement.strip().startswith("SELECT"))
        self.assertIn("SYS.ALL_OBJECTS", statement)
        self.assertIn("SYS.ALL_TAB_COLUMNS", statement)
        self.assertNotIn(literal, statement)
        self.assertEqual(binds, {"schema": "App", "search": literal, "column_name": "REPORT_DATE",
                                 "filter_kind": "TABLE", "offset": PAGE_SIZE, "row_limit": PAGE_SIZE + 1})
        self.open_profile.assert_called_once()
        self.assertTrue(self.open_profile.call_args.kwargs["probe"])

    def test_object_details_require_visibility_and_show_columns_and_both_directions(self):
        selected = ("Repo App", "Daily Totals", "TABLE")
        current_row = (*selected, "VALID")
        more = [("APP", f"VIEW_{i}", "VIEW", None, "Oracle dependency") for i in range(MAX_RELATIONSHIPS + 1)]
        self.cursor.fetchmany.side_effect = [
            [current_row], [current_row],
            [("SRC", "LEDGER", "TABLE", "REMOTE", "Oracle dependency")], more,
            [("ACCOUNT_ID", "NUMBER", "N"), ("AS_OF", "DATE", "Y")], [("APP", "APP")],
        ]
        result = browse_database("warehouse", selected=selected, column="AS_OF")
        item = result["selected"]
        self.assertEqual(item["name"], "Daily Totals")
        self.assertEqual(item["upstream"][0]["link"], "REMOTE")
        self.assertEqual(len(item["downstream"]), MAX_RELATIONSHIPS)
        self.assertEqual(item["columns"], [
            {"name": "ACCOUNT_ID", "data_type": "NUMBER", "nullable": False},
            {"name": "AS_OF", "data_type": "DATE", "nullable": True},
        ])
        self.assertIn("downstream", item["warnings"][0])
        statements = [call.args for call in self.cursor.execute.call_args_list]
        for sql, binds in statements[1:4]:
            self.assertNotIn("Daily Totals", sql)
            self.assertEqual(binds, {"owner": "Repo App", "name": "Daily Totals", "kind": "TABLE"})
        column_sql, column_binds = next(
            (sql, binds) for sql, binds in statements if sql.lstrip().startswith("SELECT column_name")
        )
        self.assertIn("ORDER BY CASE", column_sql)
        self.assertEqual(column_binds["column_name"], "AS_OF")
        for view in ("SYS.ALL_DEPENDENCIES", "SYS.ALL_SYNONYMS", "SYS.ALL_CONSTRAINTS", "SYS.ALL_INDEXES", "SYS.ALL_TRIGGERS"):
            self.assertIn(view, statements[2][0])
            self.assertIn(view, statements[3][0])

        self.cursor.reset_mock()
        self.cursor.fetchmany.side_effect = [[], [], [("APP", "APP")]]
        self.assertIsNone(browse_database("warehouse", selected=selected)["selected"])
        self.assertEqual(self.cursor.execute.call_count, 3)
        self.assertIn("o.owner = SYS_CONTEXT", self.cursor.execute.call_args_list[0].args[0])

    def test_synonym_can_keep_its_target_when_downstream_lookup_times_out(self):
        selected = ("PUBLIC", "REPORT_ALIAS", "SYNONYM")
        current_row = (*selected, "VALID")
        self.cursor.fetchmany.side_effect = [
            [current_row], [current_row],
            [("APP", "REPORT", "VIEW", None, "Oracle dependency"),
             ("APP", "REPORT", None, None, "Synonym target")],
            OracleOperationError("Oracle data lineage lookup timed out."), [("APP", "APP")],
        ]
        item = browse_database("warehouse", schema="PUBLIC", selected=selected)["selected"]
        self.assertEqual(len(item["upstream"]), 1)
        self.assertEqual(item["upstream"][0]["relationship"], "Synonym target")
        self.assertEqual(item["upstream"][0]["kind"], "VIEW")
        self.assertEqual(item["downstream"], [])
        self.assertIn("downstream", item["warnings"][0])
        self.assertNotIn("JOIN SYS.ALL_OBJECTS", self.cursor.execute.call_args_list[2].args[0])


class DatabaseCatalogViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_superuser("catalog-admin")
        cls.member = get_user_model().objects.create_user("catalog-member")
        issue_assignment(cls.manager, section=Section.FLOW, role=Role.MEMBER, user=cls.member)
        publish(cls.manager, "Daily balances", "warehouse", {
            "steps": [{"id": "read", "kind": "select", "sql": "SELECT 1 FROM APP.LEDGER"}],
        })

    @patch("etl.views.browse_database")
    def test_members_keep_workflow_search_and_cannot_open_oracle(self, browse):
        self.client.force_login(self.member)
        url = reverse("etl:catalog")
        result = self.client.get(url, {"table": "ledger"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual([use.table for use in result.context["uses"]], ["APP.LEDGER"])
        self.assertFalse(result.context["catalog_can_browse"])
        self.assertEqual(self.client.get(url, {"mode": "database", "profile": "warehouse"}).status_code, 403)
        browse.assert_not_called()

    @patch("etl.views.oracle_profiles", return_value={"warehouse": {}})
    @patch("etl.views.browse_database")
    def test_links_keep_search_scope_and_stop_at_database_links(self, browse, _profiles):
        table = {"owner": "APP", "name": "Daily Totals", "kind": "TABLE", "status": "VALID"}
        local = {**table, "owner": "REPORTS", "name": "Summary", "kind": "VIEW", "relationship": "Oracle dependency"}
        remote = {**table, "owner": "REMOTE", "name": "Source", "link": "LINK",
                  "relationship": "Oracle dependency"}
        browse.return_value = {
            "objects": [table], "has_next": True,
            "selected": {**table, "upstream": [remote], "downstream": [local], "columns": [], "warnings": []},
        }
        self.client.force_login(self.manager)
        response = self.client.get(reverse("etl:catalog"), {"mode": "database", "schema": "APP", "q": "Daily",
                                  "column": "ID", "kind": "TABLE", "catalog_page": "2", "object_owner": "APP",
                                  "object_name": "Daily Totals", "object_kind": "TABLE"})
        self.assertEqual(response.status_code, 200)
        browse.assert_called_once_with("warehouse", search="Daily", schema="APP", kind="TABLE", column="ID",
                                       page=2, selected=("APP", "Daily Totals", "TABLE"))
        context = response.context
        self.assertEqual(context["catalog_object"]["label"], "APP.Daily Totals")
        self.assertEqual(context["catalog_object"]["upstream"][0]["label"], "REMOTE.Source@LINK")
        self.assertEqual(context["catalog_object"]["upstream"][0]["url"], "")
        link = context["catalog_object"]["downstream"][0]["url"]
        self.assertEqual(parse_qs(urlsplit(link).query)["object_owner"], ["REPORTS"])
        self.assertEqual(parse_qs(urlsplit(link).query)["column"], ["ID"])
        self.assertIn("catalog_page=1", context["catalog_previous"])
        self.assertIn("catalog_page=3", context["catalog_next"])

    @patch("etl.views.oracle_profiles", return_value={"warehouse": {}})
    @patch("etl.views.browse_database", side_effect=OracleOperationError("Oracle catalog lookup timed out."))
    def test_catalog_errors_keep_search_controls_available(self, browse, _profiles):
        self.client.force_login(self.manager)
        result = self.client.get(reverse("etl:catalog"), {"mode": "database", "q": "ledger"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.context["catalog_profile"], "warehouse")
        self.assertEqual(result.context["catalog_search"], "ledger")
        self.assertEqual(result.context["catalog_error"], "Oracle catalog lookup timed out.")
        self.assertTrue(browse.called)
