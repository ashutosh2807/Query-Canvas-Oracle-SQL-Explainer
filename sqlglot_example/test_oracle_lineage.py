import unittest

from oracle_lineage import analyze_oracle_sql, lineage_to_networkx


SQL = """
WITH customer_base AS (
    SELECT c.customer_id, c.sec_no, cd.segment
    FROM customers c, customer_details cd
    WHERE TRIM(c.sec_no) = TRIM(cd.dfo(+))
      AND c.active_flag = 'Y'
), order_totals AS (
    SELECT o.customer_id, SUM(o.amount) AS total_amount
    FROM orders o
    WHERE o.status IN ('OPEN', 'PAID')
    GROUP BY o.customer_id
)
SELECT cb.customer_id,
       CASE WHEN ot.total_amount > 1000 THEN 'VIP' ELSE 'STANDARD' END AS tier,
       ROW_NUMBER() OVER (PARTITION BY cb.segment ORDER BY ot.total_amount DESC) AS rn
FROM customer_base cb
LEFT JOIN order_totals ot ON ot.customer_id = cb.customer_id
WHERE cb.segment IS NOT NULL
UNION ALL
SELECT customer_id, 'UNKNOWN', 0
FROM archived_customers
ORDER BY customer_id
"""

HIERARCHY_SQL = """
WITH employee_hierarchy AS (
    SELECT
        e.employee_id,
        e.employee_name,
        e.manager_id,
        e.department_id,
        e.salary,
        LEVEL AS hierarchy_level,
        SYS_CONNECT_BY_PATH(e.employee_name, ' > ') AS employee_path
    FROM employees e
    START WITH e.manager_id IS NULL
    CONNECT BY PRIOR e.employee_id = e.manager_id
),
employee_details AS (
    SELECT
        eh.employee_id,
        eh.employee_name,
        eh.manager_id,
        eh.department_id,
        eh.salary,
        eh.hierarchy_level,
        eh.employee_path,
        d.department_name,
        l.location_name,
        l.country_code
    FROM employee_hierarchy eh
    JOIN departments d ON d.department_id = eh.department_id
    LEFT JOIN locations l ON l.location_id = d.location_id
)
SELECT
    ed.department_name,
    ed.country_code,
    ed.employee_id,
    ed.employee_name,
    ed.manager_id,
    ed.hierarchy_level,
    ed.employee_path,
    ed.salary,
    NVL(ed.salary, 0) * 12 AS annual_salary,
    CASE
        WHEN ed.salary >= 200000 THEN 'HIGH'
        WHEN ed.salary >= 100000 THEN 'MEDIUM'
        ELSE 'LOW'
    END AS salary_category,
    COUNT(*) OVER (PARTITION BY ed.department_id) AS department_employee_count
FROM employee_details ed
WHERE ed.hierarchy_level <= :max_level
  AND ed.salary >= :minimum_salary
ORDER BY ed.department_name, ed.hierarchy_level, ed.employee_name
"""

SALES_SQL = """
WITH employee_tree AS (
    SELECT e.employee_id, e.employee_name, e.manager_id, e.department_id, e.salary,
           LEVEL AS hierarchy_level,
           SYS_CONNECT_BY_PATH(e.employee_name, ' > ') AS employee_path
    FROM employees e
    START WITH e.manager_id IS NULL
    CONNECT BY PRIOR e.employee_id = e.manager_id
),
employee_sales AS (
    SELECT et.employee_id, et.employee_name, et.department_id, et.salary,
           et.hierarchy_level, et.employee_path,
           NVL(SUM(s.amount), 0) AS total_sales,
           COUNT(s.sale_id) AS sale_count
    FROM employee_tree et
    LEFT JOIN sales s
      ON s.employee_id = et.employee_id
     AND s.sale_date >= :from_date
     AND s.sale_date < :to_date + 1
    GROUP BY et.employee_id, et.employee_name, et.department_id, et.salary,
             et.hierarchy_level, et.employee_path
    HAVING NVL(SUM(s.amount), 0) > 10000
),
department_summary AS (
    SELECT d.department_id, d.department_name, l.location_name, l.country_code,
           COUNT(es.employee_id) AS employee_count,
           SUM(es.total_sales) AS department_sales,
           AVG(es.salary) AS average_salary
    FROM employee_sales es
    JOIN departments d ON d.department_id = es.department_id
    LEFT JOIN locations l ON l.location_id = d.location_id
    WHERE EXISTS (
        SELECT 1
        FROM employees e2
        WHERE e2.department_id = d.department_id
          AND e2.salary > :minimum_salary
    )
    GROUP BY d.department_id, d.department_name, l.location_name, l.country_code
),
high_value_departments AS (
    SELECT department_id, department_name, location_name, country_code,
           employee_count, department_sales, average_salary,
           'HIGH' AS department_category
    FROM department_summary
    WHERE department_sales >= 100000
    UNION ALL
    SELECT department_id, department_name, location_name, country_code,
           employee_count, department_sales, average_salary,
           'NORMAL' AS department_category
    FROM department_summary
    WHERE department_sales < 100000
)
SELECT h.department_id, h.department_name, h.location_name, h.country_code,
       h.employee_count, h.department_sales, h.average_salary,
       CASE WHEN h.average_salary >= 200000 THEN 'HIGH SALARY'
            WHEN h.average_salary >= 100000 THEN 'MEDIUM SALARY'
            ELSE 'LOW SALARY' END AS salary_category,
       h.department_category,
       (SELECT MAX(e3.salary)
          FROM employees e3
         WHERE e3.department_id = h.department_id) AS maximum_salary,
       RANK() OVER (ORDER BY h.department_sales DESC) AS sales_rank
FROM high_value_departments h
WHERE h.department_sales >= (
    SELECT AVG(ds.department_sales)
    FROM department_summary ds
)
ORDER BY h.department_sales DESC, h.department_name
"""

EXISTS_AND_NOT_EXISTS_SQL = """
SELECT e.employee_id, e.employee_name, e.department_id
FROM employees e
WHERE EXISTS (
    SELECT 1
    FROM sales s
    WHERE s.employee_id = e.employee_id
      AND s.amount > 10000
)
AND NOT EXISTS (
    SELECT 1
    FROM employees terminated
    WHERE terminated.employee_id = e.employee_id
      AND terminated.status = 'TERMINATED'
)
"""

STAR_CTE_SQL = """
WITH employee_data AS (
    SELECT e.employee_id, e.department_id, e.salary
    FROM employees e
    WHERE e.status = 'ACTIVE'
),
department_data AS (
    SELECT d.department_id, d.department_name, SUM(ed.salary) AS total_salary
    FROM departments d
    JOIN employee_data ed ON ed.department_id = d.department_id
    GROUP BY d.department_id, d.department_name
),
final_data AS (
    SELECT department_id, department_name, total_salary,
           CASE WHEN total_salary > 1000000 THEN 'HIGH' ELSE 'NORMAL' END AS salary_category
    FROM department_data
)
SELECT *
FROM final_data
WHERE salary_category = 'HIGH'
"""

LEGACY_COMMA_SQL = """
SELECT e.employee_id, e.employee_name, d.department_name, l.location_name
FROM employees e, departments d, locations l
WHERE e.department_id = d.department_id
  AND d.location_id = l.location_id(+)
  AND e.status = 'ACTIVE'
"""

CARTESIAN_COMMA_SQL = "SELECT e.employee_id FROM employees e, departments d"

BOOLEAN_PRECEDENCE_SQL = """
SELECT e.employee_id, e.employee_name, e.salary, e.department_id
FROM employees e
WHERE (e.department_id IN (10, 20, 30) AND e.salary >= 50000)
   OR (e.department_id = 40 AND e.salary BETWEEN 30000 AND 45000)
      AND e.status <> 'TERMINATED'
"""

ORDER_BY_ALIAS_SQL = """
SELECT DISTINCT e.department_id, e.employee_name, e.salary * 12 AS annual_salary
FROM employees e
WHERE e.status = 'ACTIVE'
ORDER BY annual_salary DESC, e.employee_name
"""

COUNT_STAR_SQL = """
SELECT e.department_id, e.salary * 12 AS annual_salary, COUNT(*) AS employee_count
FROM employees e
WHERE e.status = 'ACTIVE'
GROUP BY e.department_id, e.salary * 12
HAVING COUNT(*) > 5
ORDER BY annual_salary DESC
"""

COUNT_COLUMN_SQL = "SELECT COUNT(e.salary) AS salary_count FROM employees e"

JOIN_PREDICATE_SQL = """
SELECT d.department_id, d.department_name,
       COUNT(e.employee_id) AS employee_count,
       SUM(e.salary) AS total_salary,
       AVG(e.salary) AS average_salary
FROM departments d
LEFT JOIN employees e
    ON e.department_id = d.department_id
   AND e.status = 'ACTIVE'
WHERE d.status = 'ACTIVE'
GROUP BY d.department_id, d.department_name
HAVING COUNT(e.employee_id) > 5 AND SUM(e.salary) > 500000
"""

LEGACY_OUTER_JOIN_VARIANTS = {
    "right_marked": (
        "SELECT a.id FROM alpha a, beta b WHERE a.desc_col = b.sec_col(+)",
        "LEGACY LEFT OUTER",
    ),
    "left_marked": (
        "SELECT a.id FROM alpha a, beta b WHERE a.sec_col(+) = b.sec_col",
        "LEGACY RIGHT OUTER",
    ),
    "trim_right_marked": (
        "SELECT a.id FROM alpha a, beta b WHERE TRIM(a.bec) = TRIM(b.csoe(+))",
        "LEGACY LEFT OUTER",
    ),
    "trim_gep_right_marked": (
        "SELECT a.id FROM alpha a, gep gep WHERE TRIM(a.bopd) = TRIM(gep.gpoe(+))",
        "LEGACY LEFT OUTER",
    ),
}

LEGACY_OUTER_JOIN_OPTIONAL_FILTER_SQL = """
SELECT a.employee_id, a.employee_name, b.department_name, a.salary
FROM employees a, departments b
WHERE a.department_id = b.department_id(+)
  AND a.status = 'ACTIVE'
  AND b.status(+) = 'ACTIVE'
  AND a.salary >= 50000
"""


class OracleLineageTests(unittest.TestCase):
    def test_complex_oracle_lineage(self):
        lineage = analyze_oracle_sql(SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        self.assertEqual(lineage["summary"]["base_table_count"], 4)
        self.assertGreaterEqual(lineage["summary"]["cte_count"], 2)
        self.assertTrue(
            any(
                join["legacy_oracle_outer_join"]
                and join["type"] == "LEGACY LEFT OUTER"
                for join in lineage["summary"]["joins"]
            )
        )
        self.assertTrue(
            any(join["type"] == "LEFT" for join in lineage["summary"]["joins"])
        )
        self.assertTrue(
            any(block["set_operation"] for block in lineage["query_blocks"])
        )
        self.assertTrue(any(block["windows"] for block in lineage["query_blocks"]))

    def test_networkx_conversion(self):
        lineage = analyze_oracle_sql("SELECT o.order_id FROM orders o WHERE o.status = 'OPEN'")
        graph = lineage_to_networkx(lineage)

        self.assertTrue(graph.is_directed())
        self.assertGreater(graph.number_of_nodes(), 0)
        self.assertGreater(graph.number_of_edges(), 0)

    def test_implicit_join_is_not_reported_as_a_filter_or_comma_join(self):
        lineage = analyze_oracle_sql(
            "SELECT a.id FROM alpha a, beta b WHERE a.id = b.alpha_id AND a.enabled = 'Y'"
        )

        self.assertTrue(lineage["success"], lineage.get("error"))
        self.assertEqual(lineage["summary"]["join_count"], 1)
        self.assertEqual(lineage["summary"]["joins"][0]["type"], "IMPLICIT INNER")
        self.assertEqual(lineage["summary"]["filter_count"], 1)

    def test_connect_by_and_recursive_cte_column_lineage(self):
        lineage = analyze_oracle_sql(HIERARCHY_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        self.assertFalse(
            any(warning["code"] == "unresolved_qualifier" for warning in lineage["warnings"]),
            lineage["warnings"],
        )
        hierarchy_block = next(
            block for block in lineage["query_blocks"] if block["name"] == "cte:employee_hierarchy"
        )
        hierarchy = hierarchy_block["hierarchy"]
        self.assertEqual(hierarchy["type"], "CONNECT_BY")
        self.assertEqual(hierarchy["start_with"], "e.manager_id IS NULL")
        self.assertEqual(hierarchy["connect_by"], "PRIOR e.employee_id = e.manager_id")
        self.assertEqual(hierarchy["prior_columns"][0]["column"], "employee_id")
        self.assertEqual(hierarchy["child_columns"][0]["column"], "manager_id")
        self.assertIn("SYS_CONNECT_BY_PATH", hierarchy["hierarchy_expressions"][0])
        self.assertEqual(
            hierarchy["pseudocolumns"],
            [{"column": "LEVEL", "type": "ORACLE_PSEUDOCOLUMN", "source": "CONNECT_BY"}],
        )
        hierarchy_level = next(
            item for item in hierarchy_block["select_items"] if item["output"] == "hierarchy_level"
        )
        self.assertEqual(
            hierarchy_level["source_columns"][0]["type"], "ORACLE_PSEUDOCOLUMN"
        )

        salary_lineage = next(item for item in lineage["column_lineage"] if item["output"] == "salary")
        self.assertEqual(salary_lineage["base_sources"][0]["label"], "employees.salary")
        self.assertTrue(any(len(path) >= 7 for path in salary_lineage["paths"]))
        node_by_id = {node["id"]: node for node in lineage["graph"]["nodes"]}
        self.assertIn(
            ["employees.salary", "employee_hierarchy.salary", "employee_details.salary", "report.salary"],
            [
                [node_by_id[node_id]["label"] for node_id in path]
                for path in salary_lineage["relation_paths"]
            ],
        )
        self.assertIn(
            "employee_hierarchy.salary",
            {node["label"] for node in lineage["graph"]["nodes"]},
        )
        self.assertIn(
            "employee_details.salary",
            {node["label"] for node in lineage["graph"]["nodes"]},
        )

    def test_scalar_subquery_and_correlated_exists_lineage(self):
        lineage = analyze_oracle_sql(SALES_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        maximum_salary = next(
            item for item in lineage["column_lineage"] if item["output"] == "maximum_salary"
        )
        self.assertEqual(maximum_salary["base_sources"][0]["label"], "employees.salary")
        node_by_id = {node["id"]: node for node in lineage["graph"]["nodes"]}
        self.assertTrue(
            any(
                node_by_id[node_id]["label"].endswith("maximum_salary")
                for path in maximum_salary["paths"]
                for node_id in path
            )
        )
        self.assertTrue(
            any(edge["kind"] == "SCALAR_SUBQUERY_DERIVES_FROM" for edge in lineage["graph"]["edges"])
        )
        self.assertTrue(
            any(
                "MAX(e3.salary)" in node["label"] for node in lineage["graph"]["nodes"]
            )
        )

        exists_filter = next(
            filter_
            for block in lineage["query_blocks"]
            for filter_ in block["filters"]
            if filter_["condition"].startswith("EXISTS")
        )
        self.assertTrue(exists_filter["source_columns"])
        self.assertEqual(exists_filter["subqueries"][0]["type"], "EXISTS")
        correlation = exists_filter["subqueries"][0]["correlations"][0]
        self.assertEqual(correlation["type"], "CORRELATED_EXISTS")
        self.assertEqual(correlation["inner_columns"][0]["relation"], "employees")
        self.assertEqual(correlation["outer_columns"][0]["relation"], "departments")
        exists_block = next(block for block in lineage["query_blocks"] if block["name"] == "exists_subquery")
        self.assertFalse(exists_block["joins"])
        self.assertTrue(
            any(edge["kind"] == "CORRELATED_EXISTS" for edge in lineage["graph"]["edges"])
        )
        sales_rank = next(item for item in lineage["column_lineage"] if item["output"] == "sales_rank")
        self.assertEqual(sales_rank["base_sources"][0]["label"], "sales.amount")
        self.assertEqual(len(sales_rank["paths"]), 2)  # Both UNION ALL branches.

    def test_exists_and_not_exists_are_distinct(self):
        lineage = analyze_oracle_sql(EXISTS_AND_NOT_EXISTS_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        filters = [
            filter_
            for block in lineage["query_blocks"]
            for filter_ in block["filters"]
            if "EXISTS" in filter_["condition"]
        ]
        self.assertEqual({filter_["subqueries"][0]["type"] for filter_ in filters}, {"EXISTS", "NOT_EXISTS"})
        self.assertEqual(
            {correlation["type"] for correlation in lineage["summary"]["correlations"]},
            {"CORRELATED_EXISTS", "CORRELATED_NOT_EXISTS"},
        )
        edge_kinds = {edge["kind"] for edge in lineage["graph"]["edges"]}
        self.assertIn("EXISTS_SUBQUERY", edge_kinds)
        self.assertIn("NOT_EXISTS_SUBQUERY", edge_kinds)
        self.assertIn("CORRELATED_EXISTS", edge_kinds)
        self.assertIn("CORRELATED_NOT_EXISTS", edge_kinds)

    def test_select_star_expands_recursive_cte_column_lineage(self):
        lineage = analyze_oracle_sql(STAR_CTE_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        self.assertEqual(
            [item["output"] for item in lineage["column_lineage"]],
            ["department_id", "department_name", "total_salary", "salary_category"],
        )
        total_salary = next(
            item for item in lineage["column_lineage"] if item["output"] == "total_salary"
        )
        self.assertEqual(total_salary["base_sources"][0]["label"], "employees.salary")
        node_by_id = {node["id"]: node for node in lineage["graph"]["nodes"]}
        self.assertIn(
            [
                "employees.salary",
                "employee_data.salary",
                "department_data.total_salary",
                "final_data.total_salary",
                "report.total_salary",
            ],
            [
                [node_by_id[node_id]["label"] for node_id in path]
                for path in total_salary["relation_paths"]
            ],
        )
        salary_category = next(
            item for item in lineage["column_lineage"] if item["output"] == "salary_category"
        )
        self.assertEqual(salary_category["base_sources"][0]["label"], "employees.salary")

    def test_comma_syntax_does_not_create_redundant_graph_join(self):
        lineage = analyze_oracle_sql(LEGACY_COMMA_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        self.assertEqual(lineage["summary"]["join_count"], 2)
        self.assertEqual(
            {join["type"] for join in lineage["summary"]["joins"]},
            {"IMPLICIT INNER", "LEGACY LEFT OUTER"},
        )
        block = lineage["query_blocks"][0]
        self.assertEqual(len(block["from_syntax"]), 2)
        self.assertTrue(all(item["syntax"] == "COMMA_FROM" for item in block["from_syntax"]))
        self.assertFalse(any(edge["kind"] == "CROSS_JOIN" for edge in lineage["graph"]["edges"]))

    def test_unrelated_comma_sources_are_explicit_cross_join(self):
        lineage = analyze_oracle_sql(CARTESIAN_COMMA_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        self.assertEqual(lineage["summary"]["joins"][0]["type"], "CROSS")
        self.assertTrue(lineage["summary"]["joins"][0]["is_cartesian"])
        self.assertTrue(any(edge["kind"] == "CROSS_JOIN" for edge in lineage["graph"]["edges"]))

    def test_boolean_tree_preserves_or_and_precedence(self):
        lineage = analyze_oracle_sql(BOOLEAN_PRECEDENCE_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        tree = lineage["query_blocks"][0]["where_boolean_tree"]
        self.assertEqual(tree["operator"], "OR")
        self.assertEqual(tree["children"][0]["operator"], "AND")
        self.assertEqual(tree["children"][1]["operator"], "AND")
        self.assertEqual(len(tree["children"][0]["children"]), 2)
        self.assertEqual(len(tree["children"][1]["children"]), 3)
        second_branch_conditions = [item["condition"] for item in tree["children"][1]["children"]]
        self.assertIn("e.status <> 'TERMINATED'", second_branch_conditions)
        filter_tree = lineage["summary"]["filters"][0]["boolean_tree"]
        self.assertEqual(filter_tree, tree)

    def test_order_by_select_alias_resolves_to_projection(self):
        lineage = analyze_oracle_sql(ORDER_BY_ALIAS_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        block = lineage["query_blocks"][0]
        self.assertTrue(block["distinct"])
        annual_salary_order = block["order_by"][0]
        self.assertEqual(annual_salary_order["expression"], "annual_salary DESC")
        self.assertEqual(annual_salary_order["reference_type"], "SELECT_ALIAS")
        self.assertEqual(annual_salary_order["alias"], "annual_salary")
        self.assertEqual(annual_salary_order["target_output"], "annual_salary")
        self.assertEqual(
            annual_salary_order["resolved_source_columns"][0]["column"], "salary"
        )
        self.assertEqual(
            annual_salary_order["resolved_source_columns"][0]["relation"], "employees"
        )
        self.assertFalse(
            any(node["label"] == "employees.annual_salary" for node in lineage["graph"]["nodes"])
        )
        employee_name_order = block["order_by"][1]
        self.assertEqual(employee_name_order["reference_type"], "COLUMN_EXPRESSION")
        self.assertEqual(employee_name_order["source_columns"][0]["column"], "employee_name")

    def test_count_star_has_row_not_wildcard_column_dependency(self):
        lineage = analyze_oracle_sql(COUNT_STAR_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        block = lineage["query_blocks"][0]
        employee_count = next(item for item in block["select_items"] if item["output"] == "employee_count")
        dependency = employee_count["source_columns"][0]
        self.assertEqual(dependency["dependency_type"], "ROW")
        self.assertTrue(dependency["row_dependency"])
        self.assertIsNone(dependency["column"])
        having_filter = next(filter_ for filter_ in block["filters"] if filter_["clause"] == "HAVING")
        having_dependency = having_filter["source_columns"][0]
        self.assertEqual(having_dependency["dependency_type"], "ROW")
        self.assertFalse(any(node["label"] == "employees.*" for node in lineage["graph"]["nodes"]))
        self.assertIn("employees rows", {node["label"] for node in lineage["graph"]["nodes"]})
        self.assertTrue(
            any(
                edge["kind"] == "DERIVES_FROM" and edge.get("dependency_type") == "ROW"
                for edge in lineage["graph"]["edges"]
            )
        )
        count_column = analyze_oracle_sql(COUNT_COLUMN_SQL)
        salary_count = count_column["query_blocks"][0]["select_items"][0]
        self.assertEqual(salary_count["source_columns"][0]["dependency_type"], "COLUMN")
        self.assertEqual(salary_count["source_columns"][0]["column"], "salary")

    def test_join_condition_exposes_columns_and_boolean_tree(self):
        lineage = analyze_oracle_sql(JOIN_PREDICATE_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        join = lineage["summary"]["joins"][0]
        self.assertEqual(join["type"], "LEFT")
        self.assertEqual(join["boolean_tree"]["operator"], "AND")
        self.assertEqual(len(join["boolean_tree"]["children"]), 2)
        source_columns = {
            (reference["relation"], reference["column"])
            for reference in join["source_columns"]
        }
        self.assertEqual(
            source_columns,
            {
                ("employees", "department_id"),
                ("departments", "department_id"),
                ("employees", "status"),
            },
        )
        condition_node = next(
            node
            for node in lineage["graph"]["nodes"]
            if node["id"] == join["condition_node_id"]
        )
        self.assertEqual(condition_node["kind"], "join_condition")
        join_uses = [edge for edge in lineage["graph"]["edges"] if edge["kind"] == "JOIN_USES"]
        self.assertEqual(len(join_uses), 3)

    def test_function_wrapped_legacy_outer_join_variants(self):
        for name, (sql, expected_type) in LEGACY_OUTER_JOIN_VARIANTS.items():
            with self.subTest(name=name):
                lineage = analyze_oracle_sql(sql)

                self.assertTrue(lineage["success"], lineage.get("error"))
                self.assertEqual(lineage["summary"]["join_count"], 1)
                join = lineage["summary"]["joins"][0]
                self.assertEqual(join["type"], expected_type)
                self.assertTrue(join["legacy_oracle_outer_join"])
                self.assertEqual(len(join["source_columns"]), 2)
                self.assertEqual(join["boolean_tree"]["type"], "PREDICATE")
                self.assertFalse(
                    any(edge["kind"] == "CROSS_JOIN" for edge in lineage["graph"]["edges"])
                )

    def test_optional_side_legacy_predicate_attaches_to_join_not_filter(self):
        lineage = analyze_oracle_sql(LEGACY_OUTER_JOIN_OPTIONAL_FILTER_SQL)

        self.assertTrue(lineage["success"], lineage.get("error"))
        join = lineage["summary"]["joins"][0]
        self.assertEqual(join["type"], "LEGACY LEFT OUTER")
        self.assertEqual(join["syntax"], "LEGACY_ORACLE")
        self.assertEqual(
            join["conditions"],
            ["a.department_id = b.department_id (+)", "b.status (+) = 'ACTIVE'"],
        )
        self.assertEqual(
            join["condition"],
            "a.department_id = b.department_id (+) AND b.status (+) = 'ACTIVE'",
        )
        self.assertEqual(len(join["predicates"]), 2)
        self.assertTrue(all(predicate["outer_join"] for predicate in join["predicates"]))
        self.assertEqual(join["boolean_tree"]["operator"], "AND")
        self.assertIn(
            ("departments", "status"),
            {(reference["relation"], reference["column"]) for reference in join["source_columns"]},
        )
        self.assertFalse(
            any(
                filter_["condition"] == "b.status (+) = 'ACTIVE'"
                for filter_ in lineage["summary"]["filters"]
            )
        )
        self.assertFalse(
            any(warning["code"] == "legacy_outer_join_unresolved" for warning in lineage["warnings"])
        )
        join_edge = next(
            edge for edge in lineage["graph"]["edges"] if edge["kind"] == "JOIN"
        )
        self.assertEqual(join_edge["condition"], join["condition"])


if __name__ == "__main__":
    unittest.main()
