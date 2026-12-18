import unittest

from oracle_model import analyze_oracle_sql


class OracleCaseContextTests(unittest.TestCase):
    def analyze(self, sql):
        model = analyze_oracle_sql(sql, include_lineage_paths=False)
        self.assertTrue(model["success"], model.get("error"))
        return model

    def test_branches_keep_their_own_subquery_kinds_and_nested_paths(self):
        result = self.analyze("""
            SELECT CASE
                WHEN NOT EXISTS (SELECT 1 FROM blocked b WHERE b.id = a.id) THEN
                    CASE WHEN a.active = 1 THEN (SELECT MAX(x.amount) FROM payments x WHERE x.id = a.id)
                         ELSE (SELECT MAX(y.amount) FROM pending y) END
                ELSE (SELECT MAX(z.amount) FROM defaults z)
            END AS price FROM accounts a
        """)
        case, = result["query_blocks"][0]["case_expressions"]
        edges = [edge for edge in result["graph"]["edges"] if edge.get("case_context")]
        self.assertEqual(
            [(edge["kind"], edge["case_context"]["path"]) for edge in edges],
            [
                ("NOT_EXISTS_SUBQUERY", ["WHEN 1"]),
                ("SCALAR_SUBQUERY", ["THEN 1", "THEN 1"]),
                ("SCALAR_SUBQUERY", ["THEN 1", "ELSE"]),
                ("SCALAR_SUBQUERY", ["ELSE"]),
            ],
        )
        for edge in edges:
            context = edge["case_context"]
            self.assertEqual(context["clause"], "SELECT")
            self.assertEqual(context["output"], "price")
            self.assertEqual(context["case_id"], case["id"])
        self.assertEqual(case["nested_case_count"], 1)
        self.assertEqual(len(case["branches"]), 1)
        self.assertIn("NOT EXISTS", case["branches"][0]["when"])

    def test_case_operands_and_filters_keep_their_consumer(self):
        result = self.analyze("""
            SELECT CASE (SELECT MAX(value) FROM thresholds) WHEN 1 THEN 2 END AS score
            FROM candidates c
            WHERE CASE WHEN c.id IN (SELECT id FROM enabled) THEN 1 ELSE 0 END = 1
        """)
        nodes = {node["id"]: node for node in result["graph"]["nodes"]}
        links = [edge for edge in result["graph"]["edges"] if edge.get("case_context")]
        self.assertEqual(
            [(edge["kind"], edge["case_context"]["clause"], edge["case_context"]["path"],
              nodes[edge["target"]]["kind"]) for edge in links],
            [
                ("SCALAR_SUBQUERY", "SELECT", ["CASE operand"], "output_column"),
                ("IN_SUBQUERY", "WHERE", ["WHEN 1"], "filter"),
            ],
        )

    def test_case_subqueries_in_join_and_order_by_keep_both_consumers(self):
        result = self.analyze("""
            SELECT a.id FROM accounts a JOIN details d
                ON a.id = CASE WHEN d.active = 1 THEN d.account_id
                    ELSE (SELECT MAX(id) FROM defaults) END
            ORDER BY CASE WHEN a.id = 1 THEN (SELECT MAX(rank) FROM priority) ELSE 0 END
        """)
        nodes = {node["id"]: node for node in result["graph"]["nodes"]}
        links = [edge for edge in result["graph"]["edges"] if edge.get("case_context")]
        self.assertEqual(
            [(edge["case_context"]["clause"], edge["case_context"]["path"], nodes[edge["target"]]["kind"])
             for edge in links],
            [("JOIN ON", ["ELSE"], "join_condition"), ("ORDER BY", ["THEN 1"], "order_by")],
        )
