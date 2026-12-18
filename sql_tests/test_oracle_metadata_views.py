from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from etl.oracle import OracleOperationError
from organization.access import issue_assignment
from organization.models import Role, Section


class OracleMetadataAnalysisTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_superuser("metadata-manager")
        cls.member = get_user_model().objects.create_user("metadata-member")
        issue_assignment(cls.manager, section=Section.FLOW, role=Role.MEMBER, user=cls.member)

    def submit(self, sql, profile="", dialect="oracle"):
        return self.client.post(reverse("analyze_sql"), {
            "sql": sql, "dialect": dialect, "oracle_metadata_profile": profile,
        })

    @patch("views.oracle_profiles", return_value={"finance": {}})
    @patch("views.load_oracle_schema")
    def test_opt_in_expands_stars_from_multiple_schemas_and_retains_profile(self, lookup, profiles):
        self.client.force_login(self.manager)
        lookup.return_value = ({
            (None, "EMPLOYEES"): ["EMP_ID", "DEPT_ID"],
            ("HR", "DEPARTMENTS"): ["TITLE", "DEPT_ID"],
        }, [])
        sql = """
            WITH staff AS (SELECT e.* FROM employees e)
            SELECT staff.*, d.* FROM staff JOIN hr.departments d ON staff.dept_id = d.dept_id
        """
        offline = self.submit(sql)
        lookup.assert_not_called()
        graph = offline.context["result"]["analysis"]
        self.assertNotIn("oracle_metadata", graph)
        self.assertEqual(graph["relation_origins"]["employees"], "unverified")
        result = next(node for node in graph["nodes"] if node["type"] == "QUERY RESULT")
        self.assertIn("*", result["columns"])

        response = self.submit(sql, "finance")
        self.assertEqual(response.status_code, 200)
        lookup.assert_called_once_with("finance", ((None, "EMPLOYEES"), ("HR", "DEPARTMENTS")))
        self.assertEqual(response.context["oracle_metadata_profile"], "finance")
        self.assertNotContains(response, "oracle-metadata-status")
        self.assertNotEqual(response.context["board_key"], offline.context["board_key"])
        graph = response.context["result"]["analysis"]
        result = next(node for node in graph["nodes"] if node["type"] == "QUERY RESULT")
        self.assertEqual(result["columns"], ["EMP_ID", "DEPT_ID", "TITLE", "DEPT_ID"])
        self.assertEqual(graph["table_columns"]["hr.departments"], ["TITLE", "DEPT_ID"])
        self.assertEqual(self.submit(sql, "finance").context["board_key"], response.context["board_key"])
        lookup.return_value[0][("HR", "DEPARTMENTS")].append("ACTIVE")
        self.assertNotEqual(self.submit(sql, "finance").context["board_key"], response.context["board_key"])

    @patch("views.oracle_profiles", return_value={"finance": {}})
    @patch("views.load_oracle_schema")
    def test_lookup_failure_preserves_the_sql_only_graph(self, lookup, profiles):
        self.client.force_login(self.manager)
        lookup.side_effect = OracleOperationError(
            "Oracle connection failed (ORA-01017) because Oracle authentication failed.", code="ORA-01017",
        )
        with self.assertLogs("views", level="WARNING") as logged:
            response = self.submit("SELECT * FROM entries", "finance")
        self.assertIn("ORA-01017", logged.output[0])
        self.assertNotContains(response, "ORA-01017")
        self.assertNotContains(response, "oracle-metadata-status")
        self.assertEqual(response.context["result"]["error"], "")
        analysis = response.context["result"]["analysis"]
        self.assertEqual(analysis["oracle_metadata"], {"resolved": 0, "unresolved": ["entries"]})
        self.assertEqual(analysis["relation_origins"]["entries"], "metadata-unavailable")

    @patch("views.oracle_profiles", return_value={"finance": {}})
    @patch("views.load_oracle_schema")
    def test_catalog_names_and_order_are_preserved_on_write_targets(self, lookup, profiles):
        self.client.force_login(self.manager)
        lookup.return_value = ({("HR", "ENTRIES"): ["ID", "CODE"], (None, "OLD_ENTRIES"): ["ID"]}, [])
        response = self.submit("INSERT INTO hr.entries (id) SELECT t.id FROM old_entries t", "finance")
        self.assertEqual(response.context["result"]["error"], "")
        self.assertEqual(response.context["result"]["analysis"]["table_columns"]["hr.entries"], ["ID", "CODE"])

    @patch("views.oracle_profiles", return_value={"finance": {}})
    @patch("views.load_oracle_schema")
    def test_database_and_query_defined_objects_have_distinct_origins(self, lookup, profiles):
        self.client.force_login(self.manager)
        lookup.return_value = ({("HR", "EMPLOYEES"): ["EMP_ID", "DEPT_ID"]}, [("HR", "DEPARTMENTS")])
        response = self.submit("""
            WITH staff AS (SELECT e.* FROM hr.employees e)
            SELECT staff.*, d.dept_name
            FROM staff
            JOIN (SELECT dept_id, dept_name FROM hr.departments) d
              ON staff.dept_id = d.dept_id
        """, "finance")
        self.assertEqual(response.context["result"]["error"], "")
        analysis = response.context["result"]["analysis"]
        self.assertEqual(analysis["relation_origins"]["hr.employees"], "database")
        self.assertEqual(analysis["catalog_columns"]["hr.employees"], ["EMP_ID", "DEPT_ID"])
        self.assertEqual(analysis["relation_origins"]["hr.departments"], "metadata-unavailable")
        self.assertEqual(analysis["relation_origins"]["staff"], "query")
        nodes = {node["label"]: node for node in analysis["nodes"]}
        self.assertEqual(nodes["hr.employees"]["origin"], "database")
        self.assertEqual(nodes["hr.departments"]["origin"], "metadata-unavailable")
        self.assertEqual(nodes["staff"]["origin"], "query")
        self.assertEqual(nodes["QUERY RESULT"]["origin"], "query")
        self.assertEqual(analysis["oracle_metadata"]["unresolved"], ["hr.departments"])

    @patch("views.oracle_profiles", return_value={"finance": {}})
    @patch("views.load_oracle_schema")
    def test_guests_members_and_other_dialects_cannot_trigger_a_lookup(self, lookup, profiles):
        sql = "SELECT * FROM entries"
        self.assertNotIn("oracle_metadata", self.submit(sql, "finance").context["result"]["analysis"])
        self.client.force_login(self.member)
        self.assertNotIn("oracle_metadata", self.submit(sql, "finance").context["result"]["analysis"])
        self.client.force_login(self.manager)
        self.assertEqual(self.submit(sql, "finance", "postgres").context["result"]["error"], "")
        lookup.assert_not_called()

    @patch("views.oracle_profiles", return_value={"finance": {}})
    @patch("views.load_oracle_schema")
    def test_inaccessible_and_remote_sources_keep_partial_lineage(self, lookup, profiles):
        self.client.force_login(self.manager)
        lookup.return_value = ({(None, "ENTRIES"): ["ID", "AMOUNT"]}, [("HR", "PRIVATE_DATA")])
        response = self.submit(
            "SELECT e.*, r.*, d.dummy FROM entries e CROSS JOIN hr.private_data "
            "CROSS JOIN dual@remote r CROSS JOIN sys.dual d", "finance",
        )
        self.assertEqual(response.context["result"]["error"], "")
        self.assertNotContains(response, "oracle-metadata-status")
        self.assertNotContains(response, "Column metadata unavailable for")
        analysis = response.context["result"]["analysis"]
        self.assertEqual(analysis["oracle_metadata"], {"resolved": 1, "unresolved": ["hr.private_data", "dual@remote"]})
        origins = {node["label"]: node["origin"] for node in analysis["nodes"] if "origin" in node}
        self.assertEqual(origins["DUAL · one-row source"], "unverified")
        self.assertEqual(origins["dual@remote"], "metadata-unavailable")
        self.assertEqual(origins["entries"], "database")
        lookup.assert_called_once_with("finance", ((None, "ENTRIES"), ("HR", "PRIVATE_DATA"), ("SYS", "DUAL")))
