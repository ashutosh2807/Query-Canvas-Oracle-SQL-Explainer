"""Generated SQL must give the same evidence in procedure details and the database map."""

from types import SimpleNamespace
from unittest import TestCase

from oracle_procedure_lineage import analyze_procedure_workspace
from oracle_procedure_map import _Relations, _source_pages
from procedure_evidence_views import _matching_sql


def analyze(source):
    result = analyze_procedure_workspace([{"name": "refresh_summary.prc", "source": source}],
                                         schemas=["REPORTS"])
    routine, = result["routines"]
    generated = [step for step in routine["steps"] if step.get("dynamic") and step.get("sql")]
    return routine, generated, result["diagnostics"]


def scan(source):
    # Supply only the dictionary rows. An attempt to execute SQL has no connection.
    relations = _Relations(SimpleNamespace(_map_public_synonyms={}), "REPORTS")
    rows = [("REFRESH_SUMMARY", "PROCEDURE", line, text)
            for line, text in enumerate(source.splitlines(), 1)]
    pages = list(_source_pages("REPORTS", rows, relations))
    edges = [edge for page in pages for edge in page.get("edges", ())]
    evidence = {name: item for page in pages for _, name, item in page.get("statements", ())}
    return edges, evidence


class ProcedureDynamicSQLTests(TestCase):
    def test_generated_block_keeps_execution_order_outer_and_inner_conditions_and_evidence(self):
        source = """PROCEDURE refresh_summary(p_day DATE) AS
  v_job CLOB := q'[BEGIN
    INSERT INTO history(id) SELECT id FROM stage.events;
    IF :run_flag = 1 THEN
      INSERT INTO summary(id) SELECT id FROM history WHERE tag = 'detail only';
    END IF;
  END;]';
BEGIN
  IF p_day IS NOT NULL THEN
    EXECUTE IMMEDIATE v_job USING 1;
  END IF;
END;"""
        routine, steps, notes = analyze(source)
        self.assertEqual([s["writes"] for s in steps], [["REPORTS.HISTORY"], ["REPORTS.SUMMARY"]])
        self.assertEqual([s["source_tables"] for s in steps], [["STAGE.EVENTS"], ["REPORTS.HISTORY"]])
        self.assertEqual([s["line"] for s in steps], [10, 10])
        self.assertEqual([s["dynamic_sql"]["block_lines"] for s in steps], [[2], [4]])
        self.assertTrue(all(s["dynamic_sql"]["lines"] == [2] for s in steps))
        self.assertTrue(all(s["dynamic_sql"]["variants"] == 1 for s in steps))
        self.assertEqual([c["line"] for c in steps[1]["controls"]], [9, 10])
        self.assertEqual(steps[1]["controls"][1]["block_lines"], [3])
        self.assertFalse([n for n in notes if n["code"] == "dynamic_sql"])
        edges, evidence = scan(source)
        self.assertEqual(len(evidence), 2)
        self.assertNotIn("detail only", str(evidence))
        for (node, entry), step in zip(evidence.items(), steps):
            self.assertIn(["REPORTS", node, "STATEMENT", "REPORTS", step["writes"][0].split(".")[1],
                           "RELATION", "Writes"], edges)
            selected = _matching_sql(source, "PROCEDURE", 10, entry["statement_hash"])
            self.assertEqual(selected["sql"], step["text"])
            self.assertEqual(selected["dynamic_sql"], step["dynamic_sql"])

    def test_generated_declare_only_traces_body_and_its_nested_generated_sql(self):
        source = """PROCEDURE refresh_summary IS BEGIN
  EXECUTE IMMEDIATE q'~DECLARE
    v_sql VARCHAR2(300) := 'insert into report select id from stage.feed';
    PROCEDURE unused IS BEGIN DELETE FROM unrelated; END;
  BEGIN
    EXECUTE IMMEDIATE v_sql;
    EXECUTE IMMEDIATE 'BEGIN DELETE FROM expired; END;';
  END;~';
END;"""
        routine, steps, _ = analyze(source)
        self.assertEqual(routine["writes"], ["REPORTS.EXPIRED", "REPORTS.REPORT"])
        self.assertEqual(steps[0]["source_tables"], ["STAGE.FEED"])
        self.assertEqual(steps[1]["target_reads"], ["REPORTS.EXPIRED"])
        self.assertEqual([s["dynamic_sql"]["block_lines"] for s in steps], [[5], [6, 1]])
        self.assertTrue(all(s["line"] == 2 for s in steps))
        self.assertFalse(steps[0]["dynamic_sql"]["lines"])

    def test_partial_block_omits_unknown_identifier_and_keeps_known_reads(self):
        source = """PROCEDURE refresh_summary(p_suffix VARCHAR2) IS BEGIN
          EXECUTE IMMEDIATE 'begin insert into log_' || p_suffix || ' select id from stage.raw_data; end;';
        END;"""
        routine, steps, notes = analyze(source)
        self.assertEqual(routine["reads"], ["STAGE.RAW_DATA"])
        self.assertFalse(routine["writes"])
        self.assertEqual(steps[0]["dynamic_sql"]["unresolved"], ["P_SUFFIX"])
        self.assertTrue(any(n["code"] == "dynamic_sql" for n in notes))
        edges, _ = scan(source)
        self.assertFalse([e for e in edges if e[-1] == "Writes"])

    def test_generated_blocks_keep_parallel_branches_separate_from_adjacent_statements(self):
        source = """PROCEDURE refresh_summary IS v_job CLOB; BEGIN
          IF active THEN v_job := 'BEGIN DELETE FROM staging; INSERT INTO staging SELECT id FROM active_orders; END;';
          ELSE v_job := 'BEGIN INSERT INTO staging SELECT id FROM old_orders; END;'; END IF;
          EXECUTE IMMEDIATE v_job;
          UPDATE staging SET processed = 1;
        END;"""
        _, steps, _ = analyze(source)
        self.assertEqual([s["kind"] for s in steps], ["DELETE", "INSERT", "INSERT"])
        paths = [s["dynamic_sql"]["branch_path"] for s in steps]
        self.assertEqual(paths[0], paths[1])
        self.assertEqual(paths[0][0][0], paths[2][0][0])
        self.assertEqual([path[0][1:] for path in paths], [[1, 2], [1, 2], [2, 2]])

    def test_incomplete_block_and_runaway_nesting_do_not_invent_dependencies(self):
        nested = "BEGIN DELETE FROM too_deep; END;"
        for _ in range(6):
            nested = "BEGIN EXECUTE IMMEDIATE '" + nested.replace("'", "''") + "'; END;"
        for job in [nested, "BEGIN DELETE FROM incomplete;", "BEGIN NULL; END; BEGIN DELETE FROM extra; END;"]:
            source = f"PROCEDURE refresh_summary IS BEGIN EXECUTE IMMEDIATE q'~{job}~'; END;"
            routine, steps, notes = analyze(source)
            self.assertFalse(routine["writes"])
            self.assertFalse(steps)
            self.assertTrue(any(n["code"] == "dynamic_sql" and n["line"] == 1 for n in notes))
            if job == nested:
                self.assertIn("limit", notes[0]["message"])
                self.assertEqual(notes[0]["message"].count("Dynamic PL/SQL block"), 1)

    def test_sql_reaches_executor_via_multiple_package_helpers_even_with_a_cycle(self):
        source = """PACKAGE BODY report_tools IS
          PROCEDURE run_job(p_text CLOB) IS BEGIN EXECUTE IMMEDIATE p_text; END;
          PROCEDURE forward_job(p_query CLOB) IS BEGIN
            IF retry THEN forward_job(p_query); END IF;
            run_job(p_text => p_query);
          END;
          PROCEDURE build_job IS BEGIN
            forward_job('insert into report select id from stage.orders');
          END;
        END;"""
        result = analyze_procedure_workspace([{"name":"report_tools.pkb", "source":source}])
        executor = result["routines"][0]
        self.assertEqual(executor["reads"], ["STAGE.ORDERS"])
        self.assertEqual(executor["writes"], ["REPORT"])
        step, = [s for s in executor["steps"] if s.get("dynamic")]
        self.assertEqual(step["dynamic_sql"]["caller"], "REPORT_TOOLS.BUILD_JOB")
        self.assertEqual(step["dynamic_sql"]["lines"], [5, 8])
        edges, evidence = scan(source)
        self.assertEqual([e[1] for e in edges if e[-1] == "Reads"], ["ORDERS"])
        self.assertEqual(len(evidence), 1)

    def test_excessive_branching_never_invents_a_concrete_table(self):
        branches = "\n".join(
            f"IF flag_{i} THEN v_name := v_name || 'x'; ELSE v_name := v_name || 'y'; END IF;"
            for i in range(100))
        source = f"""PROCEDURE refresh_summary IS v_name VARCHAR2(500) := 'daily_';
        BEGIN
            {branches}
            EXECUTE IMMEDIATE 'INSERT INTO summary SELECT id FROM ' || v_name;
        END;"""
        routine, steps, notes = analyze(source)
        self.assertFalse(routine["reads"])
        self.assertEqual(routine["writes"], ["REPORTS.SUMMARY"])
        self.assertLessEqual(len(steps), 8)
        self.assertTrue(any("analysis limit" in note["message"] for note in notes))

    def test_same_package_wrapper_receives_named_or_positional_sql(self):
        source = """PACKAGE BODY load_reports AS
          PROCEDURE run_sql(p_text VARCHAR2) IS BEGIN EXECUTE IMMEDIATE p_text; END;
          PROCEDURE build_query IS v_sql CLOB;
          BEGIN
            v_sql := v_sql || 'insert into report select id from stage.orders';
            run_sql(p_text => v_sql);
            run_sql('insert into other select id from stage.payments');
          END;
        END;"""
        result = analyze_procedure_workspace([{"name": "load_reports.pkb", "source": source}])
        run, _ = result["routines"]
        generated = [s for s in run["steps"] if s.get("dynamic")]
        self.assertEqual([s["source_tables"] for s in generated], [["STAGE.ORDERS"], ["STAGE.PAYMENTS"]])
        self.assertEqual([s["dynamic_sql"]["call_line"] for s in generated], [6, 7])
        self.assertEqual(generated[0]["dynamic_sql"]["caller"], "LOAD_REPORTS.BUILD_QUERY")
        self.assertIn(5, generated[0]["dynamic_sql"]["lines"])
        edges, _ = scan(source)
        self.assertEqual([e[1] for e in edges if e[-1] == "Reads"], ["ORDERS", "PAYMENTS"])

    def test_commented_blocks_and_queries_in_helper_arguments_get_the_actual_statement_kind(self):
        source = """PACKAGE BODY report_tools IS
          PROCEDURE run_job(p_sql CLOB) IS BEGIN EXECUTE IMMEDIATE p_sql; END;
          PROCEDURE build_job IS BEGIN
            run_job('/* nightly */ BEGIN DELETE FROM expired; END;');
            run_job('-- daily
              INSERT INTO report SELECT id FROM stage.orders');
          END;
        END;"""
        result = analyze_procedure_workspace([{"name": "report_tools.pkb", "source": source}])
        executor = result["routines"][0]
        self.assertEqual(executor["writes"], ["EXPIRED", "REPORT"])
        steps = [s for s in executor["steps"] if s.get("dynamic")]
        self.assertEqual([s["kind"] for s in steps], ["DELETE", "INSERT"])
        self.assertFalse([s for s in executor["steps"] if s["kind"] == "DYNAMIC SQL"])
        edges, _ = scan(source)
        self.assertEqual([e[4] for e in edges if e[-1] == "Deletes"], ["EXPIRED"])
        self.assertEqual([e[4] for e in edges if e[-1] == "Writes"], ["REPORT"])

    def test_generated_package_call_links_to_actual_callee_but_never_calls_unused_locals(self):
        source = """PACKAGE BODY report_tools IS
          PROCEDURE populate IS BEGIN INSERT INTO report SELECT id FROM stage.orders; END;
          PROCEDURE run_job IS BEGIN
            EXECUTE IMMEDIATE 'BEGIN report_tools.populate(); END;';
          END;
        END;"""
        result = analyze_procedure_workspace([{"name": "report_tools.pkb", "source": source}])
        callee, caller = result["routines"]
        self.assertEqual(caller["transitive_writes"], ["REPORT"])
        self.assertEqual(caller["calls"][0]["target_id"], callee["id"])
        self.assertEqual(caller["calls"][0]["line"], 4)

    def test_same_line_repeated_generated_statements_have_different_evidence(self):
        source = """PROCEDURE refresh_summary IS BEGIN
          EXECUTE IMMEDIATE 'BEGIN DELETE FROM expired; DELETE FROM expired; END;';
        END;"""
        _, evidence = scan(source)
        self.assertEqual(len(evidence), 2)
        self.assertEqual(len({item["statement_hash"] for item in evidence.values()}), 2)
        self.assertEqual([item["dynamic_sql"].get("block_index") for item in evidence.values()], [1, 2])

    def test_case_choice_keeps_alternative_names(self):
        source = """PROCEDURE refresh_summary IS v_name VARCHAR2(50);
        BEGIN
            v_name := CASE WHEN day = 1 THEN 'first_day' WHEN day = 2 THEN 'second_day' ELSE 'other_day' END;
            EXECUTE IMMEDIATE 'SELECT id FROM ' || v_name;
        END;"""
        _, steps, _ = analyze(source)
        self.assertEqual([s["text"] for s in steps],
                         ["SELECT id FROM first_day", "SELECT id FROM second_day", "SELECT id FROM other_day"])

    def test_partial_names_including_owners_and_links_are_not_mistaken_for_known_tables(self):
        for expression in ("p_owner || '.orders'", "'stage.orders@' || p_link",
                           "'stage.orders_' || p_month", "p_name", "p_prefix || '_orders'"):
            with self.subTest(expression=expression):
                source = f"""PROCEDURE refresh_summary IS BEGIN
                     EXECUTE IMMEDIATE 'INSERT INTO report SELECT id FROM ' || {expression};
                END;"""
                routine, steps, notes = analyze(source)
                self.assertEqual(routine["reads"], [])
                self.assertEqual(routine["writes"], ["REPORTS.REPORT"])
                self.assertEqual(steps[0]["dynamic_sql"]["resolution"], "partial")
                self.assertIn("dynamic_sql", [d["code"] for d in notes])

    def test_trailing_filter_does_not_hide_known_tables(self):
        source = """PROCEDURE refresh_summary(p_filter VARCHAR2) IS BEGIN
            EXECUTE IMMEDIATE 'INSERT INTO summary SELECT id FROM stg.transactions WHERE 1 = 1 ' || p_filter;
        END;"""
        routine, steps, _ = analyze(source)
        self.assertEqual(routine["reads"], ["STG.TRANSACTIONS"])
        self.assertEqual(routine["writes"], ["REPORTS.SUMMARY"])
        self.assertEqual(steps[0]["dynamic_sql"]["unresolved"], ["P_FILTER"])
        edges, _ = scan(source)
        self.assertEqual([e[1] for e in edges if e[-1] == "Reads"], ["TRANSACTIONS"])

    def test_branch_values_are_correlated_and_shadowed_declarations_are_local(self):
        source = """PROCEDURE refresh_summary IS
             src VARCHAR2(64); tgt VARCHAR2(64);
        BEGIN
             IF do_current THEN src := 'raw_a'; tgt := 'report_a';
             ELSE src := 'raw_b'; tgt := 'report_b'; END IF;
             DECLARE src VARCHAR2(64) := 'internal_data';
             BEGIN EXECUTE IMMEDIATE 'DELETE FROM ' || src; END;
             EXECUTE IMMEDIATE 'INSERT INTO '||tgt||' SELECT id FROM '||src;
        END;"""
        _, steps, _ = analyze(source)
        self.assertEqual([s["text"] for s in steps], [
            "DELETE FROM internal_data", "INSERT INTO report_a SELECT id FROM raw_a",
            "INSERT INTO report_b SELECT id FROM raw_b"])

    def test_clob_and_constant_expressions_and_select_into(self):
        source = """PROCEDURE refresh_summary IS
            v_sql CLOB;
        BEGIN
            SELECT TO_CLOB('insert into totals(id) ') INTO v_sql FROM dual;
            DBMS_LOB.APPEND(v_sql, REPLACE('select id from #src', '#src', LOWER('STAGE.ORDERS')));
            EXECUTE IMMEDIATE v_sql;
            SELECT sql_text INTO v_sql FROM config;
            EXECUTE IMMEDIATE v_sql;
        END;"""
        _, steps, notes = analyze(source)
        self.assertEqual([s["text"] for s in steps], ["insert into totals(id) select id from stage.orders"])
        self.assertEqual([n["line"] for n in notes if n["code"] == "dynamic_sql"], [8])

    def test_declarations_appends_and_binds_preserve_sql_and_column_mapping(self):
        source = """PROCEDURE refresh_summary(p_day DATE) AS
  c_source CONSTANT VARCHAR2(30) := 'stage.daily';
  v_sql CLOB := 'INSERT INTO totals(id) ';
BEGIN
  v_sql := v_sql || 'SELECT id FROM ' || c_source;
  v_sql := v_sql || q'[ WHERE status = 'OK' AND repdt = :1]';
  EXECUTE IMMEDIATE v_sql USING p_day;
END;"""
        routine, steps, notes = analyze(source)
        self.assertEqual(notes, [])
        step, = steps
        self.assertEqual(step["line"], 7)
        self.assertEqual(step["text"], "INSERT INTO totals(id) SELECT id FROM stage.daily "
                                      "WHERE status = 'OK' AND repdt = :1")
        self.assertEqual(routine["reads"], ["STAGE.DAILY"])
        self.assertEqual(routine["writes"], ["REPORTS.TOTALS"])
        assignment, = step["write_details"][0]["assignments"]
        self.assertEqual(assignment["column"], "ID")
        self.assertEqual([name.upper() for name in assignment["sources"]], ["STAGE.DAILY.ID"])
        info = step["dynamic_sql"]
        self.assertEqual(info["resolution"], "resolved")
        self.assertEqual(info["expression"].upper(), "V_SQL")
        self.assertTrue({2, 3, 5, 6}.issubset(info["lines"]))

        edges, evidence = scan(source)
        (node, item), = evidence.items()
        self.assertIn(["STAGE", "DAILY", "RELATION", "REPORTS", node, "STATEMENT", "Reads"], edges)
        self.assertIn(["REPORTS", node, "STATEMENT", "REPORTS", "TOTALS", "RELATION", "Writes"], edges)
        self.assertTrue(item["dynamic"])
        self.assertEqual(item["dynamic_sql"]["resolution"], "resolved")
        self.assertEqual(item["dynamic_sql"]["lines"], info["lines"])
        self.assertNotIn("OK", str(item), "The map should fetch SQL literals only on explicit inspection.")
        selected = _matching_sql(source, "PROCEDURE", item["line"], item["statement_hash"])
        self.assertEqual(selected["sql"], step["text"])
        self.assertIsNone(_matching_sql(source.replace("stage.daily", "stage.other"), "PROCEDURE",
                                        item["line"], item["statement_hash"]))

    def test_cursor_and_parse_use_statement_expression_not_binding_arguments(self):
        for execution in (
            "OPEN rc FOR v_sql USING p_day",
            "DBMS_SQL.PARSE(c, v_sql, DBMS_SQL.NATIVE)",
            "SYS.DBMS_SQL.PARSE(statement => v_sql, c => c, language_flag => DBMS_SQL.NATIVE)",
        ):
            with self.subTest(execution=execution):
                sql = "SELECT id FROM stage.events WHERE repdt = :1"
                source = f"""PROCEDURE refresh_summary(p_day DATE) AS
  rc SYS_REFCURSOR;
  c INTEGER;
  v_sql VARCHAR2(500) DEFAULT '{sql}';
BEGIN
  {execution};
END;"""
                routine, steps, notes = analyze(source)
                step, = steps
                self.assertEqual(step["text"], sql)
                self.assertEqual(step["dynamic_sql"]["resolution"], "resolved")
                self.assertEqual(routine["reads"], ["STAGE.EVENTS"])
                self.assertFalse(routine["writes"])
                self.assertFalse([d for d in notes if d["code"] == "dynamic_sql"])

    def test_alternative_assignments_keep_distinct_source_paths_and_inspection_hashes(self):
        source = """PROCEDURE refresh_summary(p_active NUMBER) AS
  v_sql VARCHAR2(500);
BEGIN
  IF p_active = 1 THEN
    v_sql := 'INSERT INTO totals(id) SELECT id FROM current_rows';
  ELSE
    v_sql := 'INSERT INTO totals(id) SELECT id FROM archived_rows';
  END IF;
  EXECUTE IMMEDIATE v_sql;
END;"""
        _, steps, _ = analyze(source)
        self.assertCountEqual([s["source_tables"] for s in steps],
                              [["REPORTS.CURRENT_ROWS"], ["REPORTS.ARCHIVED_ROWS"]])
        self.assertEqual({(s["dynamic_sql"]["variant"], s["dynamic_sql"]["variants"]) for s in steps},
                         {(1, 2), (2, 2)})
        edges, evidence = scan(source)
        self.assertEqual(len(evidence), 2)
        self.assertEqual(len({item["statement_hash"] for item in evidence.values()}), 2)
        for node, item in evidence.items():
            self.assertEqual(item["line"], 9)
            read, = [e[1] for e in edges if e[4] == node and e[-1] == "Reads"]
            self.assertIn(["REPORTS", node, "STATEMENT", "REPORTS", "TOTALS", "RELATION", "Writes"], edges)
            selected = _matching_sql(source, "PROCEDURE", item["line"], item["statement_hash"])
            self.assertTrue(selected["sql"].upper().endswith(" FROM " + read))

    def test_runtime_predicate_keeps_proven_relations_and_marks_unknown_value(self):
        source = """PROCEDURE refresh_summary(p_id NUMBER) AS
  v_sql CLOB;
BEGIN
  v_sql := 'INSERT INTO totals(id) SELECT id FROM stage.daily WHERE id = ' || p_id;
  EXECUTE IMMEDIATE v_sql;
END;"""
        routine, steps, _ = analyze(source)
        step, = steps
        self.assertEqual(routine["reads"], ["STAGE.DAILY"])
        self.assertEqual(routine["writes"], ["REPORTS.TOTALS"])
        self.assertEqual(step["dynamic_sql"]["resolution"], "partial")
        self.assertIn("P_ID", str(step["dynamic_sql"]["unresolved"]).upper())
        self.assertIn(":qc_dynamic_1", step["text"].lower())
        edges, evidence = scan(source)
        item, = evidence.values()
        self.assertEqual(item["dynamic_sql"]["resolution"], "partial")
        self.assertEqual([e[1] for e in edges if e[-1] == "Reads"], ["DAILY"])
        self.assertEqual([e[4] for e in edges if e[-1] == "Writes"], ["TOTALS"])

    def test_unknown_object_name_never_becomes_a_table_or_a_prefix_table(self):
        source = """PROCEDURE refresh_summary(p_month VARCHAR2) AS
BEGIN
  EXECUTE IMMEDIATE 'INSERT INTO totals(id) SELECT id FROM stage.daily_' || p_month;
END;"""
        routine, steps, notes = analyze(source)
        self.assertFalse(routine["reads"])
        self.assertTrue(any(s["dynamic_sql"]["resolution"] == "partial" for s in steps)
                        or any(d["code"] == "dynamic_sql" for d in notes))
        edges, _ = scan(source)
        self.assertFalse([e for e in edges if e[-1] == "Reads"])

    def test_runtime_reassignment_invalidates_previous_sql(self):
        source = """PROCEDURE refresh_summary(p_sql CLOB) AS
  v_sql CLOB := 'DELETE FROM stale_target';
BEGIN
  v_sql := p_sql;
  EXECUTE IMMEDIATE v_sql;
END;"""
        routine, steps, notes = analyze(source)
        self.assertFalse(steps)
        self.assertFalse(routine["writes"])
        self.assertEqual([d["line"] for d in notes if d["code"] == "dynamic_sql"], [5])
        edges, evidence = scan(source)
        self.assertFalse(evidence)
        self.assertFalse([e for e in edges if e[-1] in {"Reads", "Writes", "Deletes"}])
