from unittest import TestCase

from oracle_model import analyze_oracle_sql
from oracle_procedure_lineage import analyze_procedure_workspace
from oracle_procedure_parser import parse_procedure_source


class ProcedureWriteLineageTests(TestCase):
    def test_chained_methods_and_package_collections_do_not_resolve_to_routines(self):
        report = analyze_procedure_workspace([
            {"name":"cache.pkb", "source": """PACKAGE BODY cache IS
                FUNCTION get_number(p NUMBER) RETURN NUMBER IS BEGIN RETURN p; END;
                PROCEDURE clear IS BEGIN objects.delete; HTP.PRINT(objects.get(1).get_number()); END;
            END;"""},
            {"name":"cache.pks", "source":"PACKAGE cache IS objects object_list; END;"},
        ])
        calls = next(r["calls"] for r in report["routines"] if r["name"] == "CLEAR")
        self.assertEqual({call["name"]:call["resolution"] for call in calls}, {
            "OBJECTS.DELETE": "member", "HTP.PRINT": "oracle", "OBJECTS.GET": "member", "GET_NUMBER": "member"})
        self.assertFalse(report["diagnostics"])

    def test_cursor_inputs_are_not_inferred_from_ambiguous_or_shadowed_rows(self):
        report = analyze_procedure_workspace([{"name":"load.sql", "source": """
        PACKAGE BODY p AS
          PROCEDURE put(r master%rowtype) IS BEGIN INSERT INTO job(name) VALUES(r.name); END;
          PROCEDURE run IS BEGIN
            FOR r IN (SELECT * FROM master) LOOP
              FOR r IN (SELECT * FROM second_source) LOOP put(r); END LOOP;
            END LOOP;
            FOR r IN (SELECT * FROM master JOIN other USING(id)) LOOP put(r); END LOOP;
          END;
        END;"""}])
        self.assertEqual(report["routines"][0]["reads"], [])

    def test_oracle_columns_expand_stars_and_pair_implicit_targets_in_the_correct_schema(self):
        report = analyze_procedure_workspace([{"name":"p.sql", "owner":"B", "source": """
        PROCEDURE copy_row AS BEGIN
          SELECT * FROM src;
          INSERT INTO dest VALUES (1,2);
          INSERT INTO dest VALUES (1);
        END;"""}], schemas=["A", "B"], catalog_columns={
            "A": {"SRC":["NOT_THIS_FIELD"]}, "B":{"SRC":["Z", "AMOUNT"], "DEST":["Z_ID", "AMOUNT"]}})
        read, complete, mismatch = report["routines"][0]["steps"]
        self.assertEqual([f["output"] for f in read["column_lineage"]], ["Z", "AMOUNT"])
        assignments = complete["write_details"][0]["assignments"]
        self.assertEqual([a["column"] for a in assignments], ["Z_ID", "AMOUNT"])
        self.assertEqual(mismatch["write_details"][0]["assignments"][0]["column"], "")

    def test_supplied_packages_and_local_methods_are_not_missing_procedures(self):
        report = analyze_procedure_workspace([{"name":"p.sql", "source": """
        PROCEDURE p(payload CLOB, doc JSON_TYPE) AS BEGIN
          DBMS_LOB.TRIM(payload, 0);
          doc.reset();
          RAISE_APPLICATION_ERROR(-20001, 'No data');
          unknown_pkg.work();
        END;"""}])
        self.assertEqual([call["resolution"] for call in report["routines"][0]["calls"]],
                         ["oracle", "member", "oracle", "external"])
        self.assertEqual(len(report["diagnostics"]), 1)

    def test_positional_binds_and_record_attributes_are_not_missing_tables(self):
        result = analyze_oracle_sql(
            "SELECT s.src, ':2' AS msg, :12 AS offset_value FROM dual WHERE s.src_len > :1",
            plsql_variables={"S"},
        )
        self.assertTrue(result["success"], result.get("error"))
        self.assertEqual(result["bind_variables"], [":1", ":12"])
        self.assertFalse(result["warnings"])
        self.assertEqual(result["column_lineage"][0]["base_sources"][0]["kind"], "plsql_variable")
        shadow = analyze_oracle_sql("SELECT s.id FROM samples s", plsql_variables={"S"})
        self.assertEqual(shadow["column_lineage"][0]["base_sources"][0]["label"], "samples.id")

    def test_cursor_record_passed_between_routines_is_evidence_for_values(self):
        report = analyze_procedure_workspace([{"name":"load.sql", "source": """
        PACKAGE BODY loads AS
          PROCEDURE save_row(p_row IN master%ROWTYPE) IS BEGIN
            INSERT INTO results (id, amount, note) VALUES (p_row.id, NVL(p_row.amount, 0), 'p_row.other');
          END;
          PROCEDURE pass_row(item master%ROWTYPE) IS BEGIN save_row(p_row => item); END;
          PROCEDURE run_job IS BEGIN
            FOR r IN (SELECT * FROM master WHERE active=1) LOOP
              pass_row(r);
            END LOOP;
          END;
          PROCEDURE no_caller(p_row master%ROWTYPE) IS BEGIN
            INSERT INTO other_results(id) VALUES (p_row.id);
          END;
        END;"""}])
        save, relay, run, other = report["routines"]
        insert = save["steps"][0]
        self.assertEqual(insert["source_tables"], ["MASTER"])
        self.assertEqual(insert["record_inputs"][0]["lines"], [8, 9, 6])
        fields = insert["write_details"][0]["assignments"]
        self.assertEqual([f["sources"] for f in fields], [["MASTER.ID"], ["MASTER.AMOUNT"], []])
        self.assertEqual(other["steps"][0]["source_tables"], [])

    def test_write_evidence_distinguishes_value_columns_from_filters_and_conditions(self):
        report = analyze_procedure_workspace([{"name": "cash.sql", "source": """
PROCEDURE update_cash(p_repdt DATE) AS BEGIN
    IF p_repdt IS NULL THEN UPDATE cash SET amount = 0;
    ELSIF p_repdt > SYSDATE THEN
        UPDATE cash SET amount = (SELECT SUM(amount) FROM raw_cash WHERE day = p_repdt);
    ELSE UPDATE cash SET amount = amount + 1, at_day = p_repdt;
    END IF;
    MERGE INTO totals t USING (
        SELECT cust, SUM(amt) AS total FROM balances WHERE dt=p_repdt GROUP BY cust
    ) b ON (t.cust=b.cust)
    WHEN MATCHED THEN UPDATE SET t.amount=b.total
    WHEN NOT MATCHED THEN INSERT (cust,amount) VALUES (b.cust,b.total);
END;"""}])
        first, alternate, last, merge = [s for s in report["routines"][0]["steps"] if s["writes"]]
        self.assertNotIn("skipped", first["controls"][0])
        self.assertEqual([(c["kind"], c.get("skipped", False)) for c in last["controls"]],
                         [("IF", True), ("ELSIF", True), ("ELSE", False)])
        self.assertEqual(alternate["write_details"][0]["assignments"][0]["sources"], ["raw_cash.amount"])
        self.assertEqual(last["write_details"][0]["assignments"][1]["sources"], [])
        self.assertNotIn("controls", merge)
        matched, unmatched = merge["write_details"]
        self.assertEqual((matched["branch"], matched["action"]), ("Matched", "UPDATE"))
        self.assertIn("dt = p_repdt", matched["condition"])
        self.assertEqual(matched["assignments"][0], {
            "column": "AMOUNT", "expression": "b.total", "sources": ["balances.amt"], "derivation": "SUM(amt)",
        })
        self.assertEqual((unmatched["branch"], unmatched["action"]), ("Not matched", "INSERT"))
        self.assertEqual([v["column"] for v in unmatched["assignments"]], ["CUST", "AMOUNT"])

    def test_single_schema_catalog_defaults_owner_and_supports_quoted_calls(self):
        files = [
            {"name": "COPY.prc", "source":
             "PROCEDURE copy_day AS BEGIN INSERT INTO daily SELECT id FROM stage; END;"},
            {"name": "RUN.prc", "source": 'PROCEDURE run_all AS BEGIN "REPORTS"."COPY_DAY"(); END;'},
        ]
        report = analyze_procedure_workspace(files, home_schema="REPORTS", schemas=["REPORTS"])
        writer, caller = report["routines"]
        self.assertEqual(writer["qualified_name"], "REPORTS.COPY_DAY")
        self.assertEqual(caller["calls"][0]["target_id"], writer["id"])
        self.assertEqual(caller["transitive_reads"], ["REPORTS.STAGE"])
        self.assertEqual(caller["transitive_writes"], ["REPORTS.DAILY"])
        pasted = analyze_procedure_workspace(files, home_schema="REPORTS")
        self.assertEqual(pasted["routines"][0]["qualified_name"], "COPY_DAY")

    def test_catalog_keeps_same_named_routines_and_local_calls_in_their_own_schemas(self):
        report = analyze_procedure_workspace([
            {"owner": "REPORTS", "name": "REPORTS.BATCH.pks", "source":
             "PACKAGE batch AS PROCEDURE populate; END;"},
            {"owner": "REPORTS", "name": "REPORTS.BATCH.pkb", "source": """
PACKAGE BODY batch AS
    PROCEDURE populate AS BEGIN INSERT INTO daily SELECT id FROM stage; END;
    PROCEDURE run_all AS BEGIN
        populate();
        ledger.batch.populate();
        only_in_ledger();
    END;
END;"""},
            {"owner": "LEDGER", "name": "LEDGER.BATCH.pkb", "source": """
CREATE PACKAGE BODY "LEDGER".batch AS
    PROCEDURE populate AS BEGIN INSERT INTO daily SELECT id FROM stage; END;
END;"""},
            {"owner": "LEDGER", "name": "LEDGER.ONLY_IN_LEDGER.prc", "source":
             "PROCEDURE only_in_ledger AS BEGIN DELETE FROM stale; END;"},
        ], home_schema="REPORTS", schemas=["REPORTS", "LEDGER"])
        self.assertEqual(report["schemas"], ["REPORTS", "LEDGER"])
        definitions = {row["qualified_name"]: row for row in report["routines"] if not row["declaration_only"]}
        local = definitions["REPORTS.BATCH.POPULATE"]
        remote = definitions["LEDGER.BATCH.POPULATE"]
        self.assertEqual([loc["file_name"] for loc in local["locations"]], ["REPORTS.BATCH.pkb", "REPORTS.BATCH.pks"])
        self.assertEqual(len(remote["locations"]), 1)
        self.assertEqual(local["writes"], ["REPORTS.DAILY"])
        self.assertEqual(remote["writes"], ["LEDGER.DAILY"])
        caller = definitions["REPORTS.BATCH.RUN_ALL"]
        self.assertEqual([call.get("target_id") for call in caller["calls"]], [local["id"], remote["id"], None])
        self.assertEqual(caller["calls"][-1]["resolution"], "external")
        self.assertEqual(caller["transitive_reads"], ["LEDGER.STAGE", "REPORTS.STAGE"])
        self.assertEqual(caller["transitive_writes"], ["LEDGER.DAILY", "REPORTS.DAILY"])

    def test_catalog_scopes_views_dependencies_and_synonyms_per_selected_schema(self):
        report = analyze_procedure_workspace([
            {"name": "LEDGER.LOAD.prc", "owner": "LEDGER", "source":
             "PROCEDURE load_data AS BEGIN INSERT INTO destination SELECT id FROM raw_alias; END;"},
        ], home_schema="REPORTS", schemas=["REPORTS", "LEDGER"], catalog_objects=[
            ("REPORTS", "DAILY", "TABLE"), ("LEDGER", "DAILY", "TABLE"),
        ], private_synonyms=[
            ("DESTINATION", "REPORTS", "DAILY", None, "LEDGER"),
            ("RAW_ALIAS", "LEDGER", "DAILY", None, "LEDGER"),
            ("RAW_ALIAS", "EXTERNAL", "DAILY", None, "PUBLIC"),
            ("DAILY", "EXTERNAL", "OTHER", None, "EXTERNAL"),
        ], catalog_definitions=[
            ("DAILY_VIEW", "VIEW", "SELECT id FROM raw_alias", "REPORTS"),
            ("DAILY_VIEW", "VIEW", "SELECT id FROM raw_alias", "LEDGER"),
        ], catalog_dependencies=[
            ("DAILY_VIEW", "VIEW", "LEDGER", "DAILY", "TABLE", None, "LEDGER"),
            ("SNAPSHOT", "MATERIALIZED VIEW", "REPORTS", "DAILY_VIEW", "VIEW", None, "LEDGER"),
        ])
        objects = {row["name"]: row for row in report["tables"]}
        self.assertEqual(objects["REPORTS.DAILY_VIEW"]["object_dependencies"], [
            {"name": "PUBLIC.RAW_ALIAS", "kind": "view", "source": "definition"},
        ])
        self.assertEqual(objects["LEDGER.DAILY_VIEW"]["object_dependencies"], [
            {"name": "LEDGER.RAW_ALIAS", "kind": "view", "source": "definition"},
        ])
        self.assertEqual(objects["LEDGER.SNAPSHOT"]["object_dependencies"], [
            {"name": "REPORTS.DAILY_VIEW", "kind": "materialized_view", "source": "catalog"},
        ])
        write, = objects["REPORTS.DAILY"]["write_steps"]
        self.assertEqual(write["via_synonyms"], ["LEDGER.DESTINATION"])
        self.assertEqual(write["sources"], ["LEDGER.RAW_ALIAS"])
        self.assertEqual(objects["EXTERNAL.DAILY"]["object_dependencies"], [])
        self.assertNotIn("EXTERNAL.OTHER", objects)

    def test_quoted_owner_from_catalog_is_scoped_like_an_explicit_quoted_owner(self):
        report = analyze_procedure_workspace([
            {"name": "Ops.West.LOAD.prc", "owner": "Ops.West", "source":
             'PROCEDURE reload AS BEGIN INSERT INTO output_data SELECT id FROM input_data; END;'},
            {"name": "HQ.RUN.prc", "owner": "HQ", "source":
             'PROCEDURE run_all AS BEGIN "Ops.West".reload(); END;'},
        ], home_schema="HQ", schemas=["HQ", "Ops.West"], catalog_definitions=[
            ("V", "VIEW", "SELECT id FROM output_data", "Ops.West"),
        ])
        reload, caller = report["routines"]
        self.assertEqual(reload["qualified_name"], '"Ops.West".RELOAD')
        self.assertEqual(caller["transitive_writes"], ['"Ops.West".OUTPUT_DATA'])
        objects = {row["name"]: row for row in report["tables"]}
        self.assertEqual(objects['"Ops.West".V']["object_dependencies"][0]["name"], '"Ops.West".OUTPUT_DATA')

    def test_catalog_traces_relation_types_and_synonyms_to_their_sources(self):
        report = analyze_procedure_workspace([{"name": "loads.prc", "source": """
CREATE PROCEDURE reload_summary AS
BEGIN
    INSERT INTO summary_alias SELECT id FROM remote_alias;
    INSERT INTO snapshots SELECT id FROM archive_view;
    INSERT INTO public_log SELECT id FROM remote_accounts;
END;
/"""}], home_schema="TRREPS", catalog_objects=[
            ("TRREPS", "EMPTY_TABLE", "TABLE"), ("TRREPS", "SUMMARY", "TABLE"),
            ("TRREPS", "SNAPSHOTS", "TABLE"), ("TRREPS", "ARCHIVE_VIEW", "VIEW"),
            ("TRREPS", "SNAPSHOTS", "MATERIALIZED VIEW"), ("TRREPS", "PUBLIC_LOG", "TABLE"),
        ], private_synonyms=[
            ("SUMMARY_ALIAS", "TRREPS", "SUMMARY", None, "TRREPS"),
            ("REMOTE_ALIAS", "PUBLIC", "REMOTE_ACCOUNTS", None, "TRREPS"),
            ("REMOTE_ACCOUNTS", "FINANCE", "ACCOUNTS", "EXPORT_LINK", "PUBLIC"),
            ("UNRELATED", "FINANCE", "OTHER_TABLE", None, "PUBLIC"),
        ], catalog_definitions=[
            ("ARCHIVE_VIEW", "VIEW", "SELECT id FROM summary_alias"),
        ], catalog_dependencies=[
            ("ARCHIVE_VIEW", "VIEW", "TRREPS", "SUMMARY", "TABLE", None),
            ("SNAPSHOTS", "MATERIALIZED VIEW", "TRREPS", "ARCHIVE_VIEW", "VIEW", None),
        ])
        objects = {item["name"]: item for item in report["tables"]}
        self.assertEqual(objects["TRREPS.SUMMARY"]["write_steps"][0]["sources"], ["TRREPS.REMOTE_ALIAS"])
        self.assertEqual(objects["TRREPS.SUMMARY"]["write_steps"][0]["via_synonyms"], ["TRREPS.SUMMARY_ALIAS"])
        self.assertEqual(objects["TRREPS.PUBLIC_LOG"]["write_steps"][0]["sources"], ["PUBLIC.REMOTE_ACCOUNTS"])
        self.assertEqual(objects["TRREPS.ARCHIVE_VIEW"]["object_dependencies"], [
            {"name": "TRREPS.SUMMARY_ALIAS", "kind": "view", "source": "definition"},
        ])
        self.assertEqual(objects["TRREPS.SNAPSHOTS"]["object_type"], "MATERIALIZED VIEW")
        self.assertEqual(objects["TRREPS.SNAPSHOTS"]["object_dependencies"], [
            {"name": "TRREPS.ARCHIVE_VIEW", "kind": "materialized_view", "source": "catalog"},
        ])
        self.assertEqual(objects["TRREPS.REMOTE_ALIAS"]["object_dependencies"], [
            {"name": "PUBLIC.REMOTE_ACCOUNTS", "kind": "synonym", "source": "catalog"},
        ])
        self.assertEqual(objects["PUBLIC.REMOTE_ACCOUNTS"]["object_dependencies"], [
            {"name": "FINANCE.ACCOUNTS@EXPORT_LINK", "kind": "synonym", "source": "catalog"},
        ])
        self.assertEqual(objects["TRREPS.EMPTY_TABLE"]["write_steps"], [])
        self.assertNotIn("PUBLIC.UNRELATED", objects)

    def test_foreign_synonyms_and_database_links_stop_at_visible_reference(self):
        report = analyze_procedure_workspace([], home_schema="TRREPS", private_synonyms=[
            ("LOCAL_ALIAS", "FINANCE", "FOREIGN_ALIAS", None, "TRREPS"),
            ("FOREIGN_ALIAS", "TRREPS", "HIDDEN_FROM_SCOPE", None, "FINANCE"),
        ], catalog_definitions=[
            ("REMOTE_VIEW", "VIEW", "SELECT id FROM raw_source@warehouse_link"),
        ], catalog_dependencies=[
            ("REMOTE_VIEW", "VIEW", "TRREPS", "RAW_SOURCE", "TABLE", "WAREHOUSE_LINK"),
        ])
        objects = {item["name"]: item for item in report["tables"]}
        self.assertEqual(objects["TRREPS.LOCAL_ALIAS"]["object_dependencies"], [
            {"name": "FINANCE.FOREIGN_ALIAS", "kind": "synonym", "source": "catalog"},
        ])
        self.assertEqual(objects["FINANCE.FOREIGN_ALIAS"]["object_dependencies"], [])
        self.assertEqual(objects["TRREPS.REMOTE_VIEW"]["object_dependencies"], [
            {"name": "TRREPS.RAW_SOURCE@WAREHOUSE_LINK", "kind": "view", "source": "definition"},
        ])

    def test_block_variables_only_reach_sql_in_their_scope(self):
        parsed = parse_procedure_source("""CREATE PROCEDURE run_job(p_repdt DATE) AS
BEGIN
  DECLARE
    cutoff DATE := p_repdt;
  BEGIN
    SELECT cutoff INTO p_repdt FROM dates;
  END;
  SELECT cutoff INTO p_repdt FROM dates;
END;
/""")
        first, second = parsed["units"][0]["routines"][0]["statements"]
        self.assertEqual(first["plsql_variables"], ("P_REPDT", "CUTOFF"))
        self.assertEqual(second["plsql_variables"], ("P_REPDT",))

    def test_known_columns_take_precedence_over_plsql_variables(self):
        sql = "SELECT p_repdt FROM balances b"
        without_catalog = analyze_oracle_sql(sql, plsql_variables={"P_REPDT"})
        plsql_value, = without_catalog["column_lineage"][0]["base_sources"]
        self.assertEqual(plsql_value["kind"], "plsql_variable")
        with_catalog = analyze_oracle_sql(sql, plsql_variables={"P_REPDT"}, oracle_catalog={(None, "BALANCES"): ["P_REPDT"]})
        self.assertEqual([node["label"] for node in with_catalog["column_lineage"][0]["base_sources"]], ["balances.P_REPDT"])

    def test_sequence_pseudocolumns_do_not_override_table_aliases(self):
        report = analyze_oracle_sql("SELECT app.cf_seq.CURRVAL, cf_seq.NEXTVAL, t.nextval FROM sequence_log t")
        self.assertTrue(report["success"], report)
        self.assertFalse(report["warnings"])
        sequences = {node["label"].upper() for node in report["graph"]["nodes"] if node["kind"] == "oracle_sequence"}
        self.assertEqual(sequences, {"APP.CF_SEQ.CURRVAL", "CF_SEQ.NEXTVAL"})
        self.assertEqual([node["label"] for node in report["column_lineage"][2]["base_sources"]], ["sequence_log.nextval"])

    def test_multitable_insert_preserves_the_source_and_database_link_for_every_target(self):
        source = '''CREATE PROCEDURE "TRREPS".refresh_pair AS
BEGIN
  INSERT ALL INTO stage_a (id) VALUES (id) INTO "stage.b" (id) VALUES (id)
  SELECT id FROM remote_stage@reports.world;
END;
/'''
        report = analyze_procedure_workspace([{"name": "pair.prc", "source": source}], home_schema="TRREPS")
        tables = {table["name"]: table for table in report["tables"]}
        for name in ("TRREPS.STAGE_A", 'TRREPS."stage.b"'):
            write, = tables[name]["write_steps"]
            self.assertEqual(write["sources"], ["TRREPS.REMOTE_STAGE@REPORTS.WORLD"])
            self.assertTrue(write["populates"])

    def test_unused_cte_tables_are_not_reported_as_statement_inputs(self):
        source = """BEGIN
  INSERT INTO summary_table (id)
  WITH unused AS (SELECT id FROM ignored_source),
       base_records AS (SELECT id FROM actual_source),
       selected_records AS (SELECT id FROM base_records)
  SELECT id FROM selected_records WHERE id IN (SELECT id FROM condition_source);
END;
/"""
        report = analyze_procedure_workspace([{"name": "example.sql", "source": source}])
        target = next(table for table in report["tables"] if table["name"] == "SUMMARY_TABLE")
        self.assertEqual(target["write_steps"][0]["sources"], ["ACTUAL_SOURCE", "CONDITION_SOURCE"])
        self.assertNotIn("IGNORED_SOURCE", [table["name"] for table in report["tables"]])

    def test_writes_link_to_their_own_input_tables_and_source_locations(self):
        source = """CREATE PACKAGE BODY report_jobs AS
  PROCEDURE populate_report IS
    ready NUMBER;
  BEGIN
    SELECT COUNT(*) INTO ready FROM import_status;
    DELETE FROM report_summary WHERE report_date IN (SELECT closing_date FROM calendar_days);
    INSERT INTO report_summary (account_id) SELECT id FROM bank_accounts;
    INSERT INTO report_summary (account_id) SELECT id FROM remote_accounts;
    /
    MERGE INTO report_summary t USING (SELECT account_id FROM report_summary) s
      ON (t.account_id = s.account_id)
      WHEN MATCHED THEN UPDATE SET t.reviewed = 1;
    INSERT INTO report_history (account_id) SELECT account_id FROM report_summary;
  END populate_report;
END report_jobs;
/
CREATE PROCEDURE next_task AS BEGIN NULL; END;
/"""
        report = analyze_procedure_workspace([{"id": "body", "name": "report_jobs.pkb", "source": source}])
        routine, next_task = report["routines"]
        self.assertEqual(routine["qualified_name"], "REPORT_JOBS.POPULATE_REPORT")
        self.assertEqual(next_task["qualified_name"], "NEXT_TASK")
        self.assertTrue(any(row["line"] == 9 and "Ignored a standalone /" in row["message"]
                            for row in report["diagnostics"]))
        target = next(table for table in report["tables"] if table["name"] == "REPORT_SUMMARY")

        def evidence(step):
            return routine["steps"][step["step_index"]]

        self.assertEqual([(evidence(step)["line"], evidence(step)["kind"], step["sources"],
                           step["filter_sources"], step["reads_target"]) for step in target["write_steps"]], [
            (6, "DELETE", [], ["CALENDAR_DAYS"], True),
            (7, "INSERT", ["BANK_ACCOUNTS"], [], False),
            (8, "INSERT", ["REMOTE_ACCOUNTS"], [], False),
            (10, "MERGE", ["REPORT_SUMMARY"], [], True),
        ])
        self.assertEqual([(evidence(step)["line"], step["existing_rows"], step["explicit"])
                          for step in target["read_steps"]], [(6, True, False), (10, True, True), (13, False, True)])

    def test_slash_ends_incomplete_block_before_a_different_create(self):
        source = """CREATE PROCEDURE unfinished AS
BEGIN
  INSERT INTO first_table SELECT id FROM first_source;
/
CREATE PROCEDURE second_task AS
BEGIN
  INSERT INTO second_table SELECT id FROM second_source;
END second_task;
/"""
        report = analyze_procedure_workspace([{"name": "two.prc", "source": source}])
        self.assertEqual([(routine["qualified_name"], routine["writes"]) for routine in report["routines"]],
                         [("UNFINISHED", ["FIRST_TABLE"]), ("SECOND_TASK", ["SECOND_TABLE"])])
        self.assertTrue(any(row["line"] == 4 and "Incomplete block" in row["message"]
                            for row in report["diagnostics"]))
