"""Exercise the Procedure Workbench against the real parser and Drive APIs."""

import json
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from etl.oracle import OracleOperationError
from organization.access import issue_assignment, revoke_assignment
from organization.models import Role, Section
from procedure_views import MAX_SOURCE_BYTES, MAX_WORKSPACE_FILES


PACKAGE_SPEC = """CREATE OR REPLACE PACKAGE warehouse.refresh_jobs AS
    PROCEDURE copy_balances;
END refresh_jobs;
/"""

PACKAGE_BODY = """CREATE OR REPLACE PACKAGE BODY warehouse.refresh_jobs AS
    PROCEDURE copy_balances IS
    BEGIN
        INSERT INTO warehouse.daily_balances (account_id)
        SELECT account_id FROM staging.incoming_balances;
    END copy_balances;
END refresh_jobs;
/"""

CALLER = """CREATE OR REPLACE PROCEDURE warehouse.refresh_all AS
BEGIN
    warehouse.refresh_jobs.copy_balances;
END refresh_all;
/"""

CATALOG_ENV = {"ETL_ORACLE_PROFILES": json.dumps({"reports": {
    "dsn": "fixture.example.invalid:1521/TEST", "user": "REPORTS", "password_env": "QC_CATALOG_TEST_SECRET",
}}), "QC_CATALOG_TEST_SECRET": "fixture-credential"}


class ProcedureWorkbenchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.superadmin = users.objects.create_superuser("procedure-superadmin")
        cls.query_admin = users.objects.create_user("procedure-query-admin")
        cls.flow_admin = users.objects.create_user("procedure-flow-admin")
        cls.member = users.objects.create_user("procedure-member")
        cls.other_admin = users.objects.create_user("procedure-bi-admin")
        for person, section, role in (
            (cls.query_admin, Section.QUERY, Role.ADMIN),
            (cls.flow_admin, Section.FLOW, Role.ADMIN),
            (cls.member, Section.FLOW, Role.MEMBER),
            (cls.other_admin, Section.BI, Role.ADMIN),
        ):
            issue_assignment(cls.superadmin, section=section, role=role, user=person)

    def post_sources(self, files, client=None):
        return (client or self.client).post(
            reverse("procedure_analyze"), {"files": files}, content_type="application/json",
        )

    def scan_catalog(self, *, refresh=False, client=None, schemas=("TRREPS",)):
        return (client or self.client).post(reverse("procedure_analyze"), {
            "oracle_profile": "reports", "refresh_catalog": refresh, "schemas": schemas,
        }, content_type="application/json")

    @patch.dict("os.environ", CATALOG_ENV)
    @patch("procedure_views.list_oracle_schemas", create=True)
    def test_schema_picker_only_discovers_owners_for_flow_admins(self, discover):
        discover.return_value = {"schemas": ["REPORTS", "STAGING"], "current_schema": "REPORTS"}
        endpoint = reverse("procedure_schemas")
        self.client.force_login(self.query_admin)
        self.assertNotContains(self.client.get(reverse("procedure_workbench")), 'id="procedureChooseSchemas"')
        self.assertEqual(self.client.get(endpoint, {"oracle_profile": "reports"}).status_code, 403)
        discover.assert_not_called()
        self.client.force_login(self.flow_admin)
        self.assertContains(self.client.get(reverse("procedure_workbench")), 'id="procedureChooseSchemas"')
        self.assertEqual(self.client.get(endpoint).status_code, 400)
        response = self.client.get(endpoint, {"oracle_profile": "reports"})
        self.assertEqual(response.json(), discover.return_value)
        self.assertIn("no-store", response["Cache-Control"])
        discover.assert_called_once_with("reports")
        discover.side_effect = OracleOperationError("Oracle connection unavailable.")
        self.assertEqual(self.client.get(endpoint, {"oracle_profile": "reports"}).status_code, 502)

    @patch.dict("os.environ", CATALOG_ENV)
    @patch("procedure_views.load_oracle_procedure_catalog")
    def test_catalog_requires_an_explicit_schema_selection(self, load):
        self.client.force_login(self.superadmin)
        for bad in (None, [], "TEST", ["", "TEST"], ["PUBLIC"], ["a\0b"], [1], [{}], ["X" * 129]):
            with self.subTest(selection=bad):
                self.assertEqual(self.scan_catalog(schemas=bad).status_code, 400)
        self.assertEqual(self.client.post(reverse("procedure_analyze"), {"oracle_profile": "reports"},
                                          content_type="application/json").status_code, 400)
        load.assert_not_called()

    def test_schema_scope_accepts_the_entire_discovery_list(self):
        from procedure_views import _selected_schemas
        owners = [f"OWNER_{i}" for i in range(1250)]
        self.assertEqual(_selected_schemas(owners + ["OWNER_0"]), owners)

    @patch.dict("os.environ", CATALOG_ENV)
    @patch("procedure_views.load_oracle_procedure_catalog")
    def test_chosen_schema_sets_have_independent_snapshots_and_connected_lineage(self, load):
        self.client.force_login(self.superadmin)
        def catalog(name, owners, *, profile):
            return {"files": [
                {"id": f"catalog:{owner}", "owner": owner, "name": f"{owner}.load.prc", "source":
                 "PROCEDURE load_data AS BEGIN INSERT INTO totals SELECT id FROM "
                 + ("staging.totals" if owner == "REPORTS" else "raw_data") + "; END;"}
                for owner in owners
            ], "warnings": [], "objects": [(owner, "TOTALS", "TABLE") for owner in owners]}
        load.side_effect = catalog
        reports = self.scan_catalog(schemas=["REPORTS"]).json()
        self.assertEqual(reports["schemas"], ["REPORTS"])
        self.assertEqual(reports["home_schema"], "REPORTS")
        both = self.scan_catalog(schemas=["STAGING", "REPORTS"]).json()
        self.assertFalse(both["catalog"]["cached"])
        self.assertCountEqual(both["schemas"], ["REPORTS", "STAGING"])
        tables = {t["name"]: t for t in both["tables"]}
        self.assertEqual(tables["REPORTS.TOTALS"]["write_steps"][0]["sources"], ["STAGING.TOTALS"])
        self.assertEqual(tables["STAGING.TOTALS"]["write_steps"][0]["sources"], ["STAGING.RAW_DATA"])
        self.assertTrue(self.scan_catalog(schemas=["REPORTS", "STAGING"]).json()["catalog"]["cached"])
        self.assertFalse(self.scan_catalog(schemas=["STAGING"], refresh=True).json()["catalog"]["cached"])
        self.assertTrue(self.scan_catalog(schemas=["REPORTS"]).json()["catalog"]["cached"])
        self.assertEqual(load.call_count, 3)

    def test_selected_schemas_scope_open_source_files_without_oracle_lookup(self):
        self.client.force_login(self.query_admin)
        payload = {"files": [{"name": "load.sql", "source":
            "PROCEDURE load_data AS BEGIN INSERT INTO totals SELECT id FROM stage.daily; END;"}],
            "schemas": ["REPORTS", "STAGE"]}
        result = self.client.post(reverse("procedure_analyze"), payload, content_type="application/json").json()
        self.assertEqual(result["schemas"], ["REPORTS", "STAGE"])
        self.assertEqual(result["routines"][0]["writes"], ["REPORTS.TOTALS"])

    @patch.dict("os.environ", CATALOG_ENV)
    @patch("procedure_views.load_oracle_procedure_catalog")
    def test_catalog_reuses_snapshot_across_new_requests_until_explicit_refresh(self, load):
        first = [{"id": "catalog:1", "name": "TRREPS.REFRESH_ONE.prc", "source": CALLER}]
        next_files = [{"id": "catalog:1", "name": "TRREPS.REFRESH_TWO.prc", "source": CALLER}]
        load.side_effect = [{"files": files, "warnings": [], "synonyms": []} for files in (first, next_files)]
        self.client.force_login(self.flow_admin)
        original = self.scan_catalog()
        self.assertEqual(original.status_code, 200, original.content)
        expected = original.json()["catalog"]
        self.assertFalse(expected["cached"])
        self.assertEqual(expected["files"], first)
        self.assertTrue(expected["loaded_at"])

        reopened = Client()
        reopened.force_login(self.flow_admin)
        with patch("procedure_views.analyze_procedure_workspace", side_effect=AssertionError("reparsed cached sources")):
            repeat = self.scan_catalog(client=reopened).json()
        self.assertEqual(repeat["catalog"], {**expected, "cached": True})
        self.assertEqual(repeat["routines"], original.json()["routines"])
        load.assert_called_once()
        refreshed = self.scan_catalog(refresh=True, client=reopened).json()["catalog"]
        self.assertFalse(refreshed["cached"])
        self.assertEqual(refreshed["files"], next_files)
        self.assertEqual(load.call_count, 2)
        self.assertEqual(self.scan_catalog().json()["catalog"], {**refreshed, "cached": True})

    @patch.dict("os.environ", CATALOG_ENV)
    @patch("procedure_views.load_oracle_procedure_catalog")
    def test_catalog_cache_is_private_and_ignores_an_old_connection_identity(self, load):
        def catalog(label):
            return {"files": [{"id": "catalog:1", "name": f"{label}.prc", "source": CALLER}], "warnings": [], "synonyms": []}

        load.side_effect = [catalog("TRREPS.MANAGER"), catalog("TRREPS.SUPERADMIN"),
                            OracleOperationError("Oracle catalog read failed.")]
        self.client.force_login(self.flow_admin)
        self.assertFalse(self.scan_catalog().json()["catalog"]["cached"])
        self.client.force_login(self.superadmin)
        response = self.scan_catalog().json()["catalog"]
        self.assertFalse(response["cached"])
        self.assertEqual(response["files"][0]["name"], "TRREPS.SUPERADMIN.prc")
        self.client.force_login(self.flow_admin)
        with patch.dict("os.environ", {"QC_CATALOG_TEST_SECRET": "rotated-fixture-credential"}):
            response = self.scan_catalog()
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("catalog", response.json())

    @patch.dict("os.environ", CATALOG_ENV)
    @patch("procedure_views.load_oracle_procedure_catalog")
    def test_failed_refresh_keeps_previous_catalog_and_timestamp(self, load):
        load.side_effect = [{"files": [], "warnings": [], "synonyms": []}, OracleOperationError("Oracle catalog read failed.")]
        self.client.force_login(self.flow_admin)
        first = self.scan_catalog().json()["catalog"]
        refreshed = self.scan_catalog(refresh=True)
        self.assertEqual(refreshed.status_code, 200, refreshed.content)
        details = refreshed.json()["catalog"]
        self.assertEqual(details, {**first, "cached": True, "refresh_error": "Oracle catalog read failed."})
        self.assertEqual(self.scan_catalog().json()["catalog"], {**first, "cached": True})
        self.assertEqual(load.call_count, 2)

    @patch.dict("os.environ", CATALOG_ENV)
    @patch("procedure_views.load_oracle_procedure_catalog")
    def test_incomplete_refresh_retains_the_previous_snapshot(self, load):
        load.side_effect = [
            {"files": [{"id": "catalog:1", "name": "TRREPS.REFRESH_ONE.prc", "source": CALLER}],
             "warnings": [], "synonyms": []},
            {"files": [], "warnings": ["Oracle object lookup failed."], "synonyms": [],
             "errors": ["Oracle object lookup failed."]},
        ]
        self.client.force_login(self.flow_admin)
        first = self.scan_catalog().json()["catalog"]
        refreshed = self.scan_catalog(refresh=True).json()["catalog"]
        self.assertEqual(refreshed, {**first, "cached": True, "refresh_error": "Oracle object lookup failed."})
        self.assertEqual(self.scan_catalog().json()["catalog"], {**first, "cached": True})

    @patch.dict("os.environ", CATALOG_ENV)
    @patch("procedure_views.load_oracle_procedure_catalog")
    def test_catalog_with_only_lookup_errors_can_be_retried_without_refresh(self, load):
        error = "Oracle data object lookup could not finish."
        load.side_effect = [
            {"files": [], "warnings": [error], "objects": [], "errors": [error]},
            {"files": [], "warnings": [], "objects": [("TRREPS", "BALANCES", "TABLE")]},
        ]
        self.client.force_login(self.flow_admin)
        failed = self.scan_catalog()
        self.assertEqual(failed.status_code, 502, failed.content)
        self.assertEqual(failed.json()["error"], error)
        retried = self.scan_catalog().json()
        self.assertFalse(retried["catalog"]["cached"])
        self.assertEqual(retried["tables"][0]["name"], "TRREPS.BALANCES")

    def test_login_and_section_admin_permissions_apply_to_navigation_and_api(self):
        page = reverse("procedure_workbench")
        sample = [{"name": "caller.sql", "source": CALLER}]
        self.assertRedirects(self.client.get(page), f"{reverse('login')}?next={page}", fetch_redirect_response=False)
        self.assertEqual(self.post_sources(sample).status_code, 302)
        for account in (self.member, self.other_admin):
            with self.subTest(account=account.username):
                self.client.force_login(account)
                self.assertNotContains(self.client.get(reverse("dashboard")), f'href="{page}"')
                self.assertEqual(self.client.get(page).status_code, 403)
                self.assertEqual(self.post_sources(sample).status_code, 403)
        for account in (self.query_admin, self.flow_admin, self.superadmin):
            with self.subTest(account=account.username):
                self.client.force_login(account)
                self.assertContains(self.client.get(reverse("dashboard")), f'href="{page}"')
                self.assertContains(self.client.get(page), "Oracle Procedure Workbench")
                self.assertEqual(self.post_sources(sample).status_code, 200)

        revoked = self.query_admin.section_assignments.get(section=Section.QUERY)
        revoke_assignment(self.superadmin, revoked)
        self.client.force_login(self.query_admin)
        self.assertEqual(self.post_sources(sample).status_code, 403)

    def test_csrf_and_request_validation(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.query_admin)
        sample = [{"name": "caller.sql", "source": CALLER}]
        self.assertEqual(self.post_sources(sample, client=strict).status_code, 403)
        page = strict.get(reverse("procedure_workbench"))
        self.assertEqual(page.status_code, 200)
        authorized = strict.post(reverse("procedure_analyze"), {"files": sample}, content_type="application/json",
                                 headers={"X-CSRFToken": strict.cookies["csrftoken"].value})
        self.assertEqual(authorized.status_code, 200)

        self.client.force_login(self.query_admin)
        endpoint = reverse("procedure_analyze")
        self.assertEqual(self.client.get(endpoint).status_code, 405)
        self.assertEqual(self.client.post(endpoint, {}).status_code, 415)
        self.assertEqual(self.client.post(endpoint, "{", content_type="application/json").status_code, 400)
        self.assertEqual(self.post_sources([]).status_code, 400)
        self.assertEqual(self.post_sources([dict(sample[0], id="duplicate")] * 2).status_code, 400)
        self.assertEqual(self.post_sources(sample * (MAX_WORKSPACE_FILES + 1)).status_code, 413)
        self.assertEqual(self.post_sources([dict(sample[0], source="x" * (MAX_SOURCE_BYTES + 1))]).status_code, 413)
        self.assertEqual(self.post_sources([dict(sample[0], source="x" * MAX_SOURCE_BYTES)] * 5).status_code, 413)

    def test_workspace_links_specification_implementation_and_caller_to_tables(self):
        self.client.force_login(self.flow_admin)
        response = self.post_sources([
            {"id": "spec", "name": "refresh_jobs.pks", "source": PACKAGE_SPEC},
            {"id": "body", "name": "refresh_jobs.pkb", "source": PACKAGE_BODY},
            {"id": "caller", "name": "refresh_all.prc", "source": CALLER},
        ])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        graph = response.json()
        routines = {item["qualified_name"]: item for item in graph["routines"] if not item["declaration_only"]}
        implementation = routines["WAREHOUSE.REFRESH_JOBS.COPY_BALANCES"]
        caller = routines["WAREHOUSE.REFRESH_ALL"]
        self.assertEqual({(location["file_id"], location["line"]) for location in implementation["locations"]},
                         {("spec", 2), ("body", 2)})
        self.assertEqual([(step["kind"], step["line"]) for step in implementation["steps"]], [("INSERT", 4)])
        self.assertEqual(implementation["reads"], ["STAGING.INCOMING_BALANCES"])
        self.assertEqual(implementation["writes"], ["WAREHOUSE.DAILY_BALANCES"])
        self.assertEqual(caller["calls"][0]["target_id"], implementation["id"])
        self.assertEqual(caller["transitive_reads"], implementation["reads"])
        self.assertEqual(caller["transitive_writes"], implementation["writes"])
        table = next(item for item in graph["tables"] if item["name"] == "WAREHOUSE.DAILY_BALANCES")
        self.assertEqual((table["written_by"], table["written_via"]), ([implementation["id"]], [caller["id"]]))

    @patch.dict("os.environ", CATALOG_ENV)
    def test_catalog_uses_flow_admin_permission_and_indexes_cross_file_writes(self):
        files = [
            {"id": "catalog:1", "name": "TRREPS.REFRESH_SUMMARY.prc", "source": """PROCEDURE refresh_summary AS
BEGIN
    INSERT INTO DAILY_SUMMARY SELECT id FROM TRREPS.STAGE_ACCOUNTS;
END;"""},
            {"id": "catalog:2", "name": "TRREPS.REFRESH_STAGE.prc", "source": """PROCEDURE refresh_stage AS
BEGIN
    INSERT INTO STAGE_ACCOUNTS SELECT id FROM ACCOUNT_INPUT;
END;"""},
        ]
        endpoint = reverse("procedure_analyze")
        payload = {"oracle_profile": "reports", "schemas": ["TRREPS"]}
        synonyms = [("ACCOUNT_INPUT", "FINANCE", "ACCOUNT_INPUT", None)]
        with patch("procedure_views.load_oracle_procedure_catalog", return_value={
            "files": files, "warnings": [], "synonyms": synonyms,
        }) as load:
            self.client.force_login(self.query_admin)
            self.assertEqual(self.client.post(endpoint, payload, content_type="application/json").status_code, 403)
            load.assert_not_called()
            self.client.force_login(self.flow_admin)
            response = self.client.post(endpoint, payload, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(load.call_args.args, ("reports", ["TRREPS"]))
        graph = response.json()
        self.assertEqual(graph["catalog"]["files"], files)
        self.assertEqual(graph["home_schema"], "TRREPS")
        tables = {item["name"]: item for item in graph["tables"]}
        self.assertEqual(tables["TRREPS.DAILY_SUMMARY"]["write_steps"][0]["sources"], ["TRREPS.STAGE_ACCOUNTS"])
        self.assertEqual(tables["TRREPS.STAGE_ACCOUNTS"]["write_steps"][0]["sources"], ["TRREPS.ACCOUNT_INPUT"])
        self.assertEqual(tables["TRREPS.ACCOUNT_INPUT"]["object_dependencies"], [
            {"name": "FINANCE.ACCOUNT_INPUT", "kind": "synonym", "source": "catalog"},
        ])
        self.assertTrue(tables["TRREPS.DAILY_SUMMARY"]["write_steps"][0]["populates"])
        self.assertEqual(graph["routines"][1]["steps"][0]["line"], 3)

    def test_package_body_is_saved_and_edited_in_drive_with_original_revision(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(
            DRIVE_STORAGE_ROOT=root, DRIVE_RECOVERY_ROOT=self.enterContext(TemporaryDirectory()),
        ))
        self.client.force_login(self.query_admin)
        created = self.client.post(reverse("drive:entries"), {
            "name": "refresh_jobs.pkb", "kind": "sql", "dialect": "oracle", "content": PACKAGE_BODY,
        }, content_type="application/json")
        self.assertEqual(created.status_code, 201, created.content)
        entry = created.json()
        self.assertEqual(entry["name"], "refresh_jobs.pkb")
        self.assertContains(self.client.get(reverse("procedure_workbench"), {"file": entry["id"]}),
                            f'data-drive-file="{entry["id"]}"')

        revised = PACKAGE_BODY.replace("staging.incoming_balances", "staging.latest_balances")
        update = self.client.patch(reverse("drive:item", args=[entry["id"]]),
                                   {"expected_updated_at": entry["updated_at"], "content": revised},
                                   content_type="application/json")
        self.assertEqual(update.status_code, 200, update.content)
        current = self.client.get(reverse("drive:text", args=[entry["id"]])).json()
        self.assertEqual(current["content"], revised)
        versions = self.client.get(reverse("drive:versions", args=[entry["id"]])).json()["versions"]
        self.assertEqual([version["number"] for version in versions], [2, 1])
        original = self.client.get(reverse("drive:version", args=[entry["id"], versions[1]["id"]])).json()
        self.assertEqual(original["content"], PACKAGE_BODY)

    def test_incomplete_source_and_runtime_sql_report_diagnostics_at_their_lines(self):
        self.client.force_login(self.query_admin)
        response = self.post_sources([
            {"id": "broken", "name": "broken.pkb", "source": "CREATE PACKAGE BODY broken AS\n/* incomplete comment"},
            {"id": "runtime", "name": "runtime.prc", "source": """CREATE PROCEDURE app.run_job(p_query IN VARCHAR2) IS
    row_count NUMBER;
BEGIN
    row_count := 0;
    EXECUTE IMMEDIATE p_query;
    EXECUTE IMMEDIATE 'UPDATE app.jobs SET finished = 1';
END;
/"""},
        ])
        self.assertEqual(response.status_code, 200)
        graph = response.json()
        self.assertTrue(any(item["file_id"] == "broken" and item["line"] == 2
                            and "Unterminated block comment" in item["message"] for item in graph["diagnostics"]))
        self.assertTrue(any(item["file_id"] == "runtime" and item["line"] == 5
                            and "assembled at runtime" in item["message"] for item in graph["diagnostics"]))
        routine, = graph["routines"]
        self.assertEqual(routine["writes"], ["APP.JOBS"])
        self.assertTrue(any(step["kind"] == "ASSIGN" and step["line"] == 4 for step in routine["steps"]))

    def test_oracle_supplied_calls_and_legacy_join_markers_are_not_missing_definitions(self):
        self.client.force_login(self.query_admin)
        response = self.post_sources([{"name": "refresh.prc", "source": """CREATE PROCEDURE trreps.refresh_data AS
    n NUMBER;
    fh UTL_FILE.FILE_TYPE;
BEGIN
    DBMS_OUTPUT.PUT_LINE('start');
    "SYS"."DBMS_OUTPUT".PUT_LINE('finish');
    SYS.UTL_FILE.FFLUSH(fh);
    TRREPS.DBMS_OUTPUT.PUT_LINE('custom');
    DBMS_OUTPUT.UNKNOWN_CALL;
    SELECT COUNT(*) INTO n FROM source_table a, other_table b
    WHERE a.id = b.id( + ) AND audit_pkg.map_id(+a.id) > 0;
END;
/"""}])
        self.assertEqual(response.status_code, 200, response.content)
        analysis = response.json()
        routine, = analysis["routines"]
        self.assertEqual({call["name"]: call["resolution"] for call in routine["calls"]}, {
            "DBMS_OUTPUT.PUT_LINE": "oracle", '"SYS"."DBMS_OUTPUT".PUT_LINE': "oracle",
            "SYS.UTL_FILE.FFLUSH": "oracle", "TRREPS.DBMS_OUTPUT.PUT_LINE": "external",
            "DBMS_OUTPUT.UNKNOWN_CALL": "external", "AUDIT_PKG.MAP_ID": "external",
        })
        self.assertEqual([item["line"] for item in analysis["diagnostics"] if "definition for this call" in item["message"]],
                         [8, 9, 11])
        self.assertEqual(routine["reads"], ["TRREPS.OTHER_TABLE", "TRREPS.SOURCE_TABLE"])
        self.assertTrue(any(step["line"] == 5 and step["calls"] == ["DBMS_OUTPUT.PUT_LINE"] for step in routine["steps"]))

    def test_loaded_local_package_matches_before_oracle_supplied_names(self):
        self.client.force_login(self.query_admin)
        response = self.post_sources([
            {"name": "custom.pkb", "source": """CREATE PACKAGE BODY app.dbms_output IS
    PROCEDURE put_line(s VARCHAR2) IS BEGIN NULL; END;
END;
/"""},
            {"name": "refresh.prc", "source": """CREATE PROCEDURE app.refresh_data AS
BEGIN
    DBMS_OUTPUT.PUT_LINE('local');
END;
/"""},
        ])
        self.assertEqual(response.status_code, 200, response.content)
        implementation, caller = response.json()["routines"]
        call, = caller["calls"]
        self.assertEqual((call["resolution"], call["target_id"]), ("resolved", implementation["id"]))

    def test_diagnostics_keep_metadata_notes_and_procedure_warnings_distinct(self):
        self.client.force_login(self.query_admin)
        response = self.post_sources([{"name": "report.prc", "source": """CREATE PROCEDURE trreps.refresh_data(p_repdt DATE) IS
    cutoff DATE := p_repdt;
BEGIN
    INSERT INTO result_table SELECT cf_seq.NEXTVAL, a.* FROM source_table a, dates d
    WHERE a.id = d.id AND a.report_date = p_repdt AND d.calendar_date <= cutoff AND status = 'OPEN';
    EXECUTE IMMEDIATE 'SELECT p_repdt FROM source_table a, dates d';
    missing_job;
END;
/"""}])
        self.assertEqual(response.status_code, 200, response.content)
        analysis = response.json()
        diagnostics = analysis["diagnostics"]
        self.assertCountEqual([(entry["line"], entry["severity"], entry["code"]) for entry in diagnostics], [
            (4, "info", "unexpanded_star"), (4, "info", "ambiguous_column"),
            (6, "info", "ambiguous_column"), (7, "warning", "call_external"),
        ])
        routine, = analysis["routines"]
        insert = next(step for step in routine["steps"] if step["kind"] == "INSERT")
        self.assertEqual(insert["source_tables"], ["TRREPS.DATES", "TRREPS.SOURCE_TABLE"])
        self.assertNotIn("warning", insert)
        self.assertCountEqual(insert["notes"], [item["message"] for item in diagnostics if item["line"] == 4])
        self.assertTrue(any("p_repdt" in item["message"] for item in diagnostics if item["line"] == 6))
