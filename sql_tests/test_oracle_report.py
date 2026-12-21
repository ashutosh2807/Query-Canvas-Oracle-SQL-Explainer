import sys
import unittest
from pathlib import Path

from oracle_model import analyze_oracle_sql
from sql_analyzer import analyze_sql


class OracleReportTests(unittest.TestCase):
    def test_index_definition_shows_key_inputs_without_a_table_write(self):
        statement = "CREATE UNIQUE INDEX ix_daily ON hr.events (code, TRUNC(event_time), UPPER(label) DESC);"
        report = analyze_sql(statement, oracle_schema_lookup=lambda refs: {
            ("HR", "EVENTS"): ["CODE", "EVENT_TIME", "LABEL", "ID"],
        })
        self.assertEqual(report["source_tables"], ["hr.events"])
        self.assertEqual(report["target_tables"], [])
        table, index = report["nodes"]
        self.assertEqual(table["used_columns"], ["CODE", "EVENT_TIME", "LABEL"])
        self.assertEqual(index["label"], "CREATE UNIQUE INDEX · ix_daily")
        self.assertEqual([ref["column"] for ref in index["column_inputs"]], table["used_columns"])
        self.assertIn("TRUNC(event_time)", index["detail"])
        self.assertIn("UPPER(label) DESC", index["detail"])
        self.assertEqual([(edge["from"], edge["to"]) for edge in report["edges"]], [(table["id"], index["id"])])

    def test_index_in_script_can_share_a_source_with_a_select(self):
        report = analyze_sql('CREATE INDEX i ON t ("MixedCase"); SELECT id FROM t')
        self.assertEqual(report["statement_count"], 2)
        self.assertEqual(report["source_tables"], ["t"])
        self.assertEqual(report["table_columns"]["t"], ["id", "MixedCase"])
        self.assertEqual(report["target_tables"], [])
        self.assertIn("CREATE INDEX", report["operations"])

    def test_join_relationships_use_predicate_endpoints(self):
        report = analyze_sql(
            "SELECT c.id FROM a JOIN b ON a.id = b.a_id JOIN c ON b.id = c.b_id"
        )
        self.assertEqual(
            [(edge["from"], edge["to"]) for edge in report["relationships"]],
            [("a", "b"), ("b", "c")],
        )

    def test_cte_joins_keep_their_own_entities(self):
        report = analyze_sql(
            "WITH x AS (SELECT a.id FROM a JOIN b ON a.id=b.id) "
            "SELECT x.id FROM x JOIN c ON x.id=c.id"
        )
        self.assertEqual(
            [(edge["from"], edge["to"], edge["relationship_kind"]) for edge in report["relationships"]],
            [("a", "b", "predicate"), ("x", "c", "predicate")],
        )
        self.assertEqual(report["relation_kinds"]["x"], "cte")
        self.assertEqual(next(node["type"] for node in report["nodes"] if node["label"] == "x"), "CTE")

    def test_inline_views_and_result_are_not_labeled_ctes(self):
        report = analyze_sql("""
            SELECT * FROM (
                SELECT TO_CHAR(a.repdt, 'DD-MM-YYYY') repdt,
                    CASE WHEN b.approved_by IS NULL THEN 'MRMD APPROVAL PENDING'
                        ELSE 'MRMD APPROVED (' || b.approved_by || ')' END mrmd_approval,
                    b.approved_by mrmd_approvedby, approved_on mrmd_approvedon,
                    CASE WHEN c.checked_by IS NULL THEN 'GMUK APPROVAL PENDING'
                        ELSE 'GMUK APPROVED (' || c.checked_by || ')' END gmuk_approval,
                    c.checked_by gmuk_approvedby, c.checked_on gmuk_approvedon
                FROM
                    (SELECT TO_DATE('23-Nov-2026') repdt FROM dual) a,
                    (SELECT * FROM gpbma WHERE report_date = TO_DATE('23-Nov-2026')) b,
                    (SELECT * FROM NOSTGPB WHERE report_date = TO_DATE('23-Nov-2026')) c
                WHERE a.repdt = b.report_date(+) AND a.repdt = c.report_date(+)
            ) WHERE mrmd_approval LIKE '%APPROVED%' AND gmuk_approval LIKE '%APPROVED%'
        """)
        cards = {node["label"]: node for node in report["nodes"]}
        for label in ("a", "b", "c", "subquery_1"):
            self.assertEqual(cards[label]["type"], "INLINE VIEW")
            self.assertEqual(cards[label]["shape"], "cte")
        self.assertEqual(cards["QUERY RESULT"]["type"], "QUERY RESULT")
        self.assertNotIn("CTE", {node["type"] for node in report["nodes"]})
        self.assertEqual(
            [(edge["from"], edge["to"], edge["join"]) for edge in report["relationships"]],
            [("a", "b", "LEGACY LEFT OUTER"), ("a", "c", "LEGACY LEFT OUTER")],
        )

    def test_generic_analyzer_distinguishes_inline_views_from_with_ctes(self):
        report = analyze_sql(
            "WITH one AS (SELECT 1 AS id) SELECT d.id FROM (SELECT id FROM one) d", "postgres",
        )
        self.assertEqual(
            [node["type"] for node in report["nodes"] if node.get("shape") == "cte"],
            ["CTE", "INLINE VIEW"],
        )

    def test_oracle_query_sources_have_specific_display_types(self):
        report = analyze_sql("SELECT d.n FROM dual CROSS APPLY (SELECT 1 n FROM dual) d")
        self.assertIn(("d", "LATERAL INLINE VIEW"), [(node["label"], node["type"]) for node in report["nodes"]])
        self.assertIn("ROW SOURCE", {node["type"] for node in report["nodes"]})
        report = analyze_sql("DELETE FROM t WHERE id = 1")
        self.assertIn("EXISTING ROWS", {node["type"] for node in report["nodes"]})

    def test_case_subqueries_feed_the_case_branch_that_consumes_them(self):
        report = analyze_sql("""
            SELECT CASE
                WHEN EXISTS (SELECT 1 FROM approvals a WHERE a.id = t.id)
                THEN (SELECT MAX(p.status) FROM passes p WHERE p.id = t.id)
                ELSE (SELECT MAX(f.status) FROM fallbacks f WHERE f.id = t.id)
            END decision, (SELECT MAX(p.status) FROM passes p) other_status
            FROM transactions t
        """)
        case, = [node for node in report["nodes"] if node["label"].startswith("CASE ·")]
        self.assertIn("WHEN 1", case["detail"])
        self.assertIn("THEN 1", case["detail"])
        self.assertIn("ELSE", case["detail"])
        edges = [edge for edge in report["edges"] if edge["type"] == "SUBQUERY"]
        self.assertEqual(
            {edge["label"] for edge in edges if edge["to"] == case["id"]},
            {"decision · WHEN 1 (EXISTS)", "decision · THEN 1", "decision · ELSE"},
        )
        project, = [node for node in report["nodes"] if node["label"] == "PROJECT · 2 field(s)"]
        self.assertEqual([edge["label"] for edge in edges if edge["to"] == project["id"]], ["scalar subquery"])

    def test_case_used_as_filter_keeps_the_filter_as_its_consumer(self):
        report = analyze_sql("""
            SELECT t.id FROM transactions t WHERE
                CASE WHEN t.flag = 1 THEN (SELECT MAX(a.id) FROM approvals a)
                    ELSE 0 END = t.id
        """)
        filter_node, = [node for node in report["nodes"] if node["label"] == "FILTER · WHERE"]
        subquery_edge, = [edge for edge in report["edges"] if edge["type"] == "SUBQUERY"]
        self.assertEqual((subquery_edge["to"], subquery_edge["label"]), (filter_node["id"], "CASE · THEN 1"))

    def test_nested_case_subqueries_keep_the_outer_and_inner_branches(self):
        report = analyze_sql("""
            SELECT CASE (SELECT MAX(a.code) FROM approvals a)
                WHEN 1 THEN CASE WHEN t.flag = 1 THEN 0
                    ELSE (SELECT MAX(p.code) FROM passes p) END
                ELSE 2 END decision FROM transactions t
        """)
        labels = [edge["label"] for edge in report["edges"] if edge["type"] == "SUBQUERY"]
        self.assertEqual(labels, ["decision · CASE operand", "decision · THEN 1 → ELSE"])

    def test_case_using_inline_view_columns_shows_branches_without_subquery_edges(self):
        report = analyze_sql("""
            SELECT CASE WHEN b.approved_by IS NULL THEN 'MRMD APPROVAL PENDING'
                ELSE 'MRMD APPROVED' END mrmd_approval
            FROM (SELECT approved_by FROM gpbma) b
        """)
        case, = [node for node in report["nodes"] if node["label"].startswith("CASE ·")]
        for text in ("mrmd_approval", "b.approved_by IS NULL", "MRMD APPROVAL PENDING", "ELSE"):
            self.assertIn(text, case["detail"])
        self.assertFalse([edge for edge in report["edges"] if edge["type"] == "SUBQUERY"])

    def test_select_list_calculations_and_direct_columns_feed_project_in_parallel(self):
        report = analyze_sql("""
            SELECT TO_CHAR(a.repdt, 'DD-MM-YYYY') repdt,
                CASE WHEN b.approved_by IS NULL THEN 'PENDING' ELSE 'APPROVED' END mrmd_approval,
                b.approved_by mrmd_approvedby, b.approved_on mrmd_approvedon,
                CASE WHEN c.checked_by IS NULL THEN 'PENDING' ELSE 'APPROVED' END gmuk_approval,
                c.checked_by gmuk_approvedby, c.checked_on gmuk_approvedon
            FROM reporting_dates a
            LEFT JOIN gpbma b ON a.repdt = b.report_date
            LEFT JOIN nostgpb c ON a.repdt = c.report_date
        """)
        by_label = {node["label"]: node for node in report["nodes"]}
        siblings = [
            by_label["CASE · 2 expression(s)"], by_label["COMPUTE · 1 expression(s)"],
            by_label["COLUMNS · 4 field(s)"],
        ]
        self.assertEqual(len({node["projection_group"] for node in siblings}), 1)
        self.assertIn("repdt", siblings[1]["detail"])
        self.assertNotIn("mrmd_approval", siblings[1]["detail"])
        self.assertIn("mrmd_approvedby", siblings[2]["detail"])
        edges = {(edge["from"], edge["to"]) for edge in report["edges"]}
        project = by_label["PROJECT · 7 field(s)"]["id"]
        upstream = [node for node in report["nodes"] if node["label"] == "JOIN · LEFT"][-1]["id"]
        for node in siblings:
            self.assertIn((upstream, node["id"]), edges)
            self.assertIn((node["id"], project), edges)
            self.assertFalse(any((node["id"], sibling["id"]) in edges for sibling in siblings))
        self.assertEqual(by_label["QUERY RESULT"]["columns"], [
            "repdt", "mrmd_approval", "mrmd_approvedby", "mrmd_approvedon",
            "gmuk_approval", "gmuk_approvedby", "gmuk_approvedon",
        ])

    def test_select_list_without_a_prior_operation_wires_inputs_to_its_branches(self):
        report = analyze_sql("SELECT id, amount * rate AS total, CASE WHEN amount > 0 THEN 'Y' END flag FROM entries")
        table, = [node["id"] for node in report["nodes"] if node["label"] == "entries"]
        siblings = [node["id"] for node in report["nodes"] if node.get("projection_group")]
        self.assertEqual(len(siblings), 3)
        self.assertEqual({edge["to"] for edge in report["edges"] if edge["from"] == table}, set(siblings))

    def test_project_fields_keep_column_names_separate_from_expressions(self):
        report = analyze_sql("""
            SELECT t.id "ID: original", CAST(t.amount AS NUMBER) AS amount,
                'Approval: ' || :status AS message
            FROM entries t
        """)
        project, = [node for node in report["nodes"] if node["label"] == "PROJECT · 3 field(s)"]
        self.assertEqual([{
            "name": field["name"], "expression": field["expression"]
        } for field in project["projection_fields"]], [
            {"name": "ID: original", "expression": "t.id"},
            {"name": "amount", "expression": "CAST(t.amount AS NUMBER)"},
            {"name": "message", "expression": "'Approval: ' || :status"},
        ])

    def test_oracle_successors_explain_used_columns_and_base_table_lineage(self):
        sql = """
            WITH staff AS (
                SELECT e.emp_id, e.department_id, e.salary + 1 AS adjusted
                FROM hr.employees e
                WHERE e.active = 'Y'
            )
            SELECT staff.emp_id, staff.adjusted FROM staff
        """
        catalog = {("HR", "EMPLOYEES"): ["EMP_ID", "DEPARTMENT_ID", "SALARY", "ACTIVE", "JOB_TITLE"]}
        report = analyze_sql(sql, oracle_schema_lookup=lambda _references: catalog)
        by_label = {node["label"]: node for node in report["nodes"]}

        employee_table = by_label["hr.employees"]
        self.assertEqual(set(employee_table["used_columns"]), {"EMP_ID", "DEPARTMENT_ID", "SALARY", "ACTIVE"})
        self.assertIn("JOB_TITLE", employee_table["catalog_columns"])

        where = by_label["FILTER · WHERE"]
        self.assertEqual(where["column_inputs"], [
            {"table": "hr.employees", "alias": "e", "column": "ACTIVE", "label": "hr.employees.ACTIVE"}
        ])

        cte_project = by_label["PROJECT · 3 field(s)"]
        self.assertEqual(cte_project["projection_fields"][0]["sources"], [
            {"table": "hr.employees", "alias": "e", "column": "EMP_ID", "label": "hr.employees.EMP_ID"}
        ])
        self.assertEqual(cte_project["projection_fields"][2]["sources"], [
            {"table": "hr.employees", "alias": "e", "column": "SALARY", "label": "hr.employees.SALARY"}
        ])

        final_project = by_label["PROJECT · 2 field(s)"]
        self.assertEqual(final_project["projection_fields"][1]["sources"][0]["label"], "hr.employees.SALARY")
        result = by_label["QUERY RESULT"]
        self.assertEqual(result["column_mappings"][1]["sources"][0]["label"], "hr.employees.SALARY")

    def test_oracle_derived_columns_mark_only_downstream_references(self):
        report = analyze_sql("""
            WITH staff AS (SELECT emp_id, department_id, active, unused FROM employees)
            SELECT v.emp_id FROM
                (SELECT s.emp_id, s.active FROM staff s GROUP BY s.emp_id, s.active, s.department_id) v;
            WITH staff AS (SELECT emp_id, department_id FROM employees)
            SELECT staff.department_id FROM staff
        """)
        by_label = {node["label"]: node for node in report["nodes"]}
        self.assertEqual(by_label["staff"]["used_columns"], ["active", "department_id", "emp_id"])
        self.assertIn("unused", by_label["staff"]["columns"])
        self.assertEqual(by_label["v"]["used_columns"], ["emp_id"])
        self.assertEqual(by_label["staff (2)"]["used_columns"], ["department_id"])

    def test_oracle_derived_star_marks_known_columns_and_count_star_does_not(self):
        for selection, expected in (("SELECT staff.* FROM staff", ["emp_id", "salary"]),
                                    ("SELECT * FROM staff CROSS JOIN unknown", ["emp_id", "salary"]),
                                    ("SELECT COUNT(*) FROM staff", [])):
            with self.subTest(selection=selection):
                report = analyze_sql(f"WITH staff AS (SELECT emp_id, salary FROM employees) {selection}")
                staff = next(node for node in report["nodes"] if node["label"] == "staff")
                self.assertEqual(staff["used_columns"], expected)

    def test_oracle_project_adds_scalar_subquery_columns_to_direct_sources(self):
        report = analyze_sql("""
            SELECT t.amount + (SELECT MAX(a.adjustment) FROM adjustments a) AS total
            FROM transactions t
        """)
        project = next(node for node in report["nodes"]
                       if any(field["name"] == "total" for field in node.get("projection_fields", [])))
        expected = {"transactions.amount", "adjustments.adjustment"}
        self.assertEqual({source["label"] for source in project["projection_fields"][0]["sources"]}, expected)
        self.assertEqual({source["label"] for source in project["column_inputs"]}, expected)

    def test_oracle_catalog_star_marks_every_expanded_table_column_as_used(self):
        catalog = {("HR", "EMPLOYEES"): ["EMP_ID", "DEPARTMENT_ID", "SALARY"]}
        report = analyze_sql(
            "SELECT e.* FROM hr.employees e",
            oracle_schema_lookup=lambda _references: catalog,
        )
        by_label = {node["label"]: node for node in report["nodes"]}
        employee_table = by_label["hr.employees"]
        self.assertEqual(employee_table["used_columns"], ["DEPARTMENT_ID", "EMP_ID", "SALARY"])
        result = by_label["QUERY RESULT"]
        self.assertEqual([mapping["output"] for mapping in result["column_mappings"]], catalog[("HR", "EMPLOYEES")])
        self.assertTrue(all(mapping["sources"][0]["table"] == "hr.employees" for mapping in result["column_mappings"]))

    def test_chained_using_keeps_composite_left_operand(self):
        report = analyze_sql("SELECT a.x FROM a JOIN b USING (id) JOIN c USING (id)")
        first, second = report["relationships"]
        self.assertEqual((first["from"], first["to"], first["label"]), ("a", "b", "USING (id)"))
        self.assertEqual((second["to"], second["label"], second["relationship_kind"]), ("c", "USING (id)", "structural"))
        self.assertEqual(report["relation_kinds"][second["from"]], "join_operand")
        self.assertEqual(second["from_members"], ["a", "b"])
        self.assertEqual(report["table_columns"], {"a": ["id", "x"], "b": ["id"], "c": ["id"], second["from"]: []})

    def test_using_with_resolved_left_column_keeps_exact_endpoint(self):
        report = analyze_sql(
            "WITH x AS (SELECT a.unrelated FROM a), y AS (SELECT b.id FROM b) "
            "SELECT x.unrelated FROM x CROSS JOIN y JOIN c USING (id)"
        )
        self.assertEqual(
            [(edge["from"], edge["to"], edge["relationship_kind"]) for edge in report["relationships"]],
            [("x", "y", "structural"), ("y", "c", "predicate")],
        )

    def test_using_with_partially_resolved_columns_preserves_both_inputs(self):
        report = analyze_sql(
            "WITH x AS (SELECT a.id, a.code FROM a), y AS (SELECT b.id FROM b) "
            "SELECT * FROM x JOIN y USING (id) JOIN c USING (id, code)"
        )
        _, predicate, structural = report["relationships"]
        self.assertEqual((predicate["from"], predicate["to"], predicate["label"]), ("x", "c", "USING (code)"))
        self.assertEqual((structural["to"], structural["label"], structural["from_members"]),
                         ("c", "USING (id)", ["x", "y"]))

    def test_join_comparing_multiple_left_sources_uses_the_combined_input(self):
        report = analyze_sql("SELECT x.id FROM a x CROSS JOIN b y LEFT JOIN c z ON COALESCE(x.id, y.id) = z.id")
        cross, left = report["relationships"]
        self.assertEqual((cross["from"], cross["to"], cross["label"]), ("a", "b", "CROSS JOIN"))
        self.assertEqual((left["to"], left["label"], left["relationship_kind"]),
                         ("c", "COALESCE(x.id, y.id) = z.id", "structural"))
        self.assertEqual(report["relation_details"][left["from"]]["members"],
                         [{"name": "a", "alias": "x"}, {"name": "b", "alias": "y"}])

    def test_combined_join_inputs_are_scoped(self):
        report = analyze_sql(
            "SELECT a.id FROM a CROSS JOIN b NATURAL LEFT JOIN c "
            "UNION ALL SELECT a.id FROM d a CROSS JOIN e b NATURAL LEFT JOIN f"
        )
        first, second = [edge for edge in report["relationships"] if edge["join"] == "NATURAL LEFT"]
        self.assertNotEqual(first["from"], second["from"])
        self.assertEqual(first["from_members"], ["a", "b"])
        self.assertEqual(second["from_members"], ["d", "e"])
        self.assertNotEqual(report["relation_details"][first["from"]]["query_id"],
                            report["relation_details"][second["from"]]["query_id"])

    def test_explicit_structural_joins_expose_known_inputs(self):
        for clause, join_type in [
            ("CROSS JOIN b", "CROSS"),
            ("NATURAL LEFT JOIN b", "NATURAL LEFT"),
            ("LEFT JOIN b ON b.enabled=1", "LEFT"),
        ]:
            with self.subTest(clause=clause):
                report = analyze_sql(f"SELECT a.id FROM a {clause}")
                edge, = report["relationships"]
                self.assertEqual((edge["from"], edge["to"], edge["join"]), ("a", "b", join_type))
                self.assertEqual(edge["relationship_kind"], "structural")

    def test_self_joins_preserve_source_roles(self):
        for sql in (
            "SELECT a.id FROM employees a JOIN employees b ON a.manager_id=b.id",
            "SELECT a.id FROM employees a, employees b WHERE a.manager_id=b.id(+)",
        ):
            with self.subTest(sql=sql):
                edge, = analyze_sql(sql)["relationships"]
                self.assertEqual((edge["from"], edge["to"]), ("employees", "employees"))
                self.assertEqual((edge["from_alias"], edge["to_alias"]), ("a", "b"))
                self.assertEqual(edge["relationship_kind"], "predicate")

    def test_ambiguous_where_reference_stays_unresolved(self):
        report = analyze_sql("SELECT a.id FROM a, b WHERE flag = 1")
        self.assertEqual(report["relationships"], [])
        self.assertEqual(report["table_columns"], {"a": ["id"], "b": []})
        self.assertEqual(report["unqualified_columns"], ["flag"])
        self.assertIn("JOIN · CROSS", [node["label"] for node in report["nodes"]])

    def test_bind_only_cte_is_a_parameter_input_for_oracle_report_filters(self):
        report = analyze_sql(
            """
            WITH reprole AS (
                SELECT :p_input1 roleid, :p_input2 brcd FROM dual
            )
            SELECT a.branch_code, b.office_code
            FROM CELCPTY a, bmst b, reprole c
            WHERE a.report_date = :report_date
              AND a.branch_code = b.office_code(+)
              AND a.rtmu_code LIKE CASE c.roleid WHEN 1 THEN '1%' ELSE '%' END
              AND a.branch_code BETWEEN
                  CASE WHEN c.brcd = 0 THEN 1 ELSE c.brcd END
                  AND CASE WHEN c.brcd = 0 THEN 9999 ELSE c.brcd END
            ORDER BY a.branch_code
            """
        )
        node_labels = [node["label"] for node in report["nodes"]]
        self.assertIn("JOIN · LEGACY LEFT OUTER", node_labels)
        self.assertIn("Query inputs · reprole", node_labels)
        inputs = next(node for node in report["nodes"] if node["label"] == "Query inputs · reprole")
        self.assertEqual(inputs["detail"], "Values supplied to the query.\nbrcd, roleid")
        self.assertNotIn("JOIN · CROSS", node_labels)
        self.assertIn("SORT · ORDER BY", node_labels)
        self.assertEqual(
            [node["detail"] for node in report["nodes"] if node["label"] == "FILTER · WHERE"],
            [
                "a.report_date = :report_date",
                "a.rtmu_code LIKE CASE c.roleid WHEN 1 THEN '1%' ELSE '%' END",
                "a.branch_code BETWEEN CASE WHEN c.brcd = 0 THEN 1 ELSE c.brcd END "
                "AND CASE WHEN c.brcd = 0 THEN 9999 ELSE c.brcd END",
            ],
        )
        self.assertEqual(
            [(edge["from"], edge["to"], edge["join"]) for edge in report["relationships"]],
            [("CELCPTY", "bmst", "LEGACY LEFT OUTER")],
        )
        nodes = {node["id"]: node["label"] for node in report["nodes"]}
        links = {(nodes[edge["from"]], nodes[edge["to"]], edge["label"]) for edge in report["edges"]}
        self.assertIn(("reprole", "Query inputs · reprole", "supplies values"), links)
        self.assertIn(("JOIN · LEGACY LEFT OUTER", "Query inputs · reprole", "then"), links)

    def test_parameter_source_listed_first_leaves_real_comma_product_visible(self):
        report = analyze_sql(
            "WITH reprole AS (SELECT :p_input1 roleid FROM SYS.DUAL) "
            "SELECT a.id, b.code FROM reprole c, A a, B b WHERE c.roleid LIKE 'T%'"
        )
        labels = [node["label"] for node in report["nodes"]]
        self.assertIn("Query inputs · reprole", labels)
        self.assertEqual(labels.count("JOIN · CROSS"), 1)

    def test_ctes_with_unproven_row_count_remain_relational_sources(self):
        for sql in (
            "WITH reprole AS (SELECT :p_input1 roleid FROM dual WHERE 1 = 0) SELECT a.id FROM A a, reprole c",
            "WITH reprole AS (SELECT :p_input1 roleid FROM dual UNION ALL SELECT :p_input2 FROM dual) "
            "SELECT a.id FROM A a, reprole c",
            "WITH dual AS (SELECT id FROM B), reprole AS (SELECT :p_input1 roleid FROM dual) "
            "SELECT a.id FROM A a, reprole c",
        ):
            with self.subTest(sql=sql):
                labels = [node["label"] for node in analyze_sql(sql)["nodes"]]
                self.assertIn("JOIN · CROSS", labels)
                self.assertNotIn("Query inputs · reprole", labels)

    def test_explicit_cross_join_keeps_bind_only_cte_as_join_input(self):
        report = analyze_sql(
            "WITH reprole AS (SELECT :p_input1 roleid FROM dual) "
            "SELECT a.id FROM CELCPTY a CROSS JOIN reprole c"
        )
        node_labels = [node["label"] for node in report["nodes"]]
        self.assertIn("JOIN · CROSS", node_labels)
        self.assertNotIn("Query inputs · reprole", node_labels)
        edge, = report["relationships"]
        self.assertEqual(
            (edge["from"], edge["to"], edge["join"], edge["relationship_kind"]),
            ("CELCPTY", "reprole", "CROSS", "structural"),
        )

    def test_dual_inline_rows_preserve_outer_join(self):
        report = analyze_sql(
            "SELECT e.id FROM (SELECT 1 id FROM dual UNION ALL SELECT 2 id FROM dual) e, "
            "(SELECT 1 id FROM sys.dual) d WHERE e.id = d.id(+)"
        )
        self.assertEqual(report["source_tables"], ["d", "e"])
        self.assertEqual(report["table_columns"], {"d": ["id"], "e": ["id"]})
        self.assertEqual(len(report["relationships"]), 1)
        self.assertIn("LEFT OUTER", report["relationships"][0]["join"])
        self.assertIn("INLINE DATA · 2 ROWS", [node["label"] for node in report["nodes"]])

    def test_subqueries_link_to_their_own_consumer(self):
        report = analyze_sql(
            "SELECT (SELECT MAX(b.y) FROM b WHERE b.id = a.id) v FROM a "
            "WHERE a.id > 1 AND EXISTS (SELECT 1 FROM c WHERE c.id = a.id) "
            "AND a.id NOT IN (SELECT d.id FROM d)"
        )
        nodes = {node["id"]: node for node in report["nodes"]}
        consumers = {
            edge["label"]: nodes[edge["to"]]
            for edge in report["edges"]
            if edge["type"] == "SUBQUERY"
        }
        self.assertTrue(consumers["scalar subquery"]["label"].startswith("PROJECT"))
        self.assertIn("EXISTS", consumers["EXISTS"]["detail"])
        self.assertIn("NOT", consumers["NOT IN"]["detail"])

    def test_dual_folding_keeps_cardinality_changing_operations(self):
        for sql, operation in [
            ("SELECT 1 FROM dual CONNECT BY LEVEL < 4", "HIERARCHY"),
            ("SELECT 1 FROM dual FETCH FIRST 0 ROWS ONLY", "ROW LIMIT"),
            ("SELECT 1 FROM dual MINUS SELECT 1 FROM dual", "SET"),
        ]:
            with self.subTest(sql=sql):
                self.assertIn(operation, analyze_sql(sql)["operations"])

    def test_set_sort_and_limit_remain_after_set_operation(self):
        report = analyze_sql(
            "SELECT id FROM a UNION ALL SELECT id FROM b ORDER BY id FETCH FIRST 2 ROWS ONLY"
        )
        nodes = {node["id"]: node["label"] for node in report["nodes"]}
        links = {(nodes[edge["from"]], nodes[edge["to"]]) for edge in report["edges"]}
        self.assertIn(("SET · UNION ALL", "SORT · ORDER BY"), links)
        self.assertIn(("SORT · ORDER BY", "ROW LIMIT"), links)

    def test_flat_union_preserves_every_input_with_one_set_operation(self):
        branch_count = 180
        report = analyze_sql(" UNION ALL ".join(
            f"SELECT id FROM source_{index}" for index in range(branch_count)
        ))
        set_node, = [node for node in report["nodes"] if node["label"] == "SET · UNION ALL"]
        set_inputs = [edge for edge in report["edges"] if edge["to"] == set_node["id"]]
        self.assertEqual(len(set_inputs), branch_count)
        self.assertEqual(len(report["column_lineage"][0]["base_sources"]), branch_count)

    def test_mixed_set_operations_keep_their_boundaries(self):
        report = analyze_sql(
            "SELECT id FROM alpha UNION ALL SELECT id FROM beta "
            "UNION SELECT id FROM gamma UNION ALL SELECT id FROM delta"
        )
        nodes = {node["id"]: node["label"] for node in report["nodes"]}
        set_links = [
            (nodes[edge["from"]], nodes[edge["to"]])
            for edge in report["edges"] if edge["label"] == "set input"
        ]
        self.assertIn(("SET · UNION ALL", "SET · UNION"), set_links)
        self.assertIn(("SET · UNION", "SET · UNION ALL"), set_links)

    def test_large_literal_union_stays_compact_before_sort_and_limit(self):
        sql = " UNION ALL ".join(f"SELECT {index} id FROM dual" for index in range(200))
        report = analyze_sql(sql + " ORDER BY id FETCH FIRST 10 ROWS ONLY")
        self.assertLess(len(report["nodes"]), 8)
        self.assertIn("INLINE DATA · 199 ROWS", [node["label"] for node in report["nodes"]])
        self.assertIn("SORT", report["operations"])
        self.assertIn("ROW LIMIT", report["operations"])

    def test_large_flat_filters_preserve_every_predicate_in_order(self):
        term_count = 1100
        report = analyze_sql("SELECT id FROM records WHERE " + " AND ".join(
            f"status_code <> {index}" for index in range(term_count)
        ))
        filters = [node for node in report["nodes"] if node["label"] == "FILTER · WHERE"]
        self.assertEqual(len(filters), term_count)
        self.assertEqual(filters[0]["detail"], "status_code <> 0")
        self.assertEqual(filters[-1]["detail"], f"status_code <> {term_count - 1}")

    def test_deep_case_keeps_its_sources_and_does_not_change_the_parent_stack(self):
        depth = 180
        sql = (
            "SELECT " + "CASE WHEN flag = :status THEN " * depth + "amount"
            + " ELSE fallback END" * depth + " AS payout FROM payroll"
        )
        recursion_limit = sys.getrecursionlimit()
        result = analyze_oracle_sql(sql, include_ast=True, include_lineage_paths=False)
        self.assertEqual(sys.getrecursionlimit(), recursion_limit)
        self.assertTrue(result["success"], result.get("error"))
        case, = result["query_blocks"][0]["case_expressions"]
        self.assertEqual(case["nested_case_count"], depth - 1)
        self.assertEqual(result["bind_variables"], [":status"])
        self.assertTrue(result["ast"])
        field, = result["column_lineage"]
        self.assertEqual(
            {item["label"] for item in field["base_sources"]},
            {"payroll.flag", "payroll.amount", "payroll.fallback"},
        )
        self.assertIn("CASE", analyze_sql(sql)["operations"])

    def test_excessively_deep_case_returns_a_diagnostic(self):
        sql = (
            "SELECT " + "CASE WHEN flag = 1 THEN " * 900 + "amount"
            + " ELSE 0 END" * 900 + " AS payout FROM payroll"
        )
        result = analyze_oracle_sql(sql, include_lineage_paths=False)
        self.assertFalse(result["success"])
        self.assertIn("depth of nesting", result["error"])

    def test_deep_scalar_calls_keep_bind_and_column_lineage(self):
        sql = (
            "SELECT " + "COALESCE(" * 210 + "amount"
            + ", :fallback)" * 210 + " AS payout FROM payroll"
        )
        report = analyze_sql(sql)
        self.assertEqual(report["bind_variables"], [":fallback"])
        self.assertEqual(
            [item["label"] for item in report["column_lineage"][0]["base_sources"]],
            ["payroll.amount"],
        )

    def test_browser_lineage_uses_reachable_sources_without_enumerating_paths(self):
        definitions = ["base AS (SELECT id FROM records)"]
        previous = "base"
        for index in range(16):
            name = f"layer_{index}"
            definitions.append(f"{name} AS (SELECT id FROM {previous} UNION ALL SELECT id FROM {previous})")
            previous = name
        report = analyze_sql("WITH " + ", ".join(definitions) + f" SELECT id FROM {previous}")
        field, = report["column_lineage"]
        self.assertEqual([source["label"] for source in field["base_sources"]], ["records.id"])
        self.assertNotIn("paths", field)
        direct = analyze_oracle_sql("SELECT id FROM first_source UNION ALL SELECT id FROM second_source")
        self.assertTrue(direct["success"])
        self.assertEqual(len(direct["column_lineage"][0]["paths"]), 2)

    def test_window_functions_and_rownum_are_not_table_columns_or_grouping(self):
        report = analyze_sql(
            "SELECT DISTINCT dept, LAST_VALUE(salary) OVER (PARTITION BY dept ORDER BY salary) "
            "AS last_salary FROM employee WHERE ROWNUM <= 10"
        )
        self.assertIn("WINDOW", report["operations"])
        self.assertIn("DISTINCT", report["operations"])
        self.assertNotIn("AGGREGATE", report["operations"])
        self.assertEqual(report["table_columns"]["employee"], ["dept", "salary"])
        self.assertIn("FILTER · ROWNUM", [node["label"] for node in report["nodes"]])

    def test_write_and_query_statements_share_the_model(self):
        directory = Path(__file__).parent
        sql = (directory / "test1.sql").read_text(encoding="utf-8")
        sql += "\n" + (directory / "test2.sql").read_text(encoding="utf-8")
        report = analyze_sql(sql)
        self.assertEqual(report["statement_count"], 2)
        self.assertEqual(report["target_tables"], ["final_report", "master_orders"])
        self.assertIn("INSERT", report["operations"])
        self.assertIn("MERGE", report["operations"])
        self.assertIn("MERGE MATCH", [edge["join"] for edge in report["relationships"]])

    def test_pivot_is_on_the_source_path(self):
        report = analyze_sql(
            "SELECT * FROM (SELECT employee, month, sales FROM employee_sales) "
            "PIVOT (SUM(sales) FOR month IN ('JAN' AS jan))"
        )
        nodes = {node["id"]: node["label"] for node in report["nodes"]}
        links = [(nodes[edge["from"]], nodes[edge["to"]]) for edge in report["edges"]]
        self.assertTrue(any(target == "PIVOT" for _, target in links))
        self.assertTrue(any(source == "PIVOT" and target.startswith("PROJECT") for source, target in links))
        self.assertIn("pivot_output_lineage_unresolved", [note["code"] for note in report["warnings"]])
        result = next(node for node in report["nodes"] if node["label"] == "QUERY RESULT")
        self.assertNotIn("month", result["columns"])


if __name__ == "__main__":
    unittest.main()
