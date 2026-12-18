import unittest
from unittest.mock import patch

from oracle_model import OracleLineageAnalyzer, analyze_oracle_sql


class OracleCatalogLineageTests(unittest.TestCase):
    def table_nodes(self, result):
        self.assertTrue(result["success"], result.get("error"))
        return [node for node in result["graph"]["nodes"] if node["kind"] == "table"]

    def test_catalog_star_preserves_column_order_and_flows_through_cte(self):
        result = analyze_oracle_sql(
            'WITH report AS (SELECT r.* FROM "Finance"."Reports" r) SELECT * FROM report',
            oracle_catalog={("Finance", "Reports"): ["Z_ID", "A_LABEL", "Mixed Case"]},
        )
        table, = self.table_nodes(result)
        self.assertEqual(table["catalog_lookup"], ["Finance", "Reports"])
        self.assertEqual(table["columns"], ["Z_ID", "A_LABEL", "Mixed Case"])
        self.assertEqual([item["output"] for item in result["column_lineage"]], table["columns"])
        cte = next(node for node in result["graph"]["nodes"] if node["kind"] == "cte")
        self.assertEqual(cte["columns"], table["columns"])
        expressions = [item["expression"] for block in result["query_blocks"] for item in block["select_items"]]
        self.assertIn('r."Mixed Case"', expressions)

    def test_catalog_narrows_unique_column_and_canonicalizes_physical_name(self):
        result = analyze_oracle_sql(
            "SELECT amount, t.id FROM reporting.transactions t JOIN ops.transactions o ON t.id = o.id",
            oracle_catalog={("REPORTING", "TRANSACTIONS"): ["ID", "AMOUNT"], ("OPS", "TRANSACTIONS"): ["ID"]},
        )
        self.assertEqual(
            [node["catalog_lookup"] for node in self.table_nodes(result)],
            [["REPORTING", "TRANSACTIONS"], ["OPS", "TRANSACTIONS"]],
        )
        self.assertEqual(
            [item["base_sources"][0]["label"] for item in result["column_lineage"]],
            ["reporting.transactions.AMOUNT", "reporting.transactions.ID"],
        )

    def test_unknown_qualified_table_and_remote_link_keep_wildcards(self):
        result = analyze_oracle_sql(
            "SELECT x.*, y.* FROM ops.transactions x CROSS JOIN transactions@archive y",
            oracle_catalog={(None, "TRANSACTIONS"): ["ID"], ("REPORTING", "TRANSACTIONS"): ["ID"]},
        )
        first, second = self.table_nodes(result)
        self.assertEqual(first["catalog_lookup"], ["OPS", "TRANSACTIONS"])
        self.assertNotIn("columns", first)
        self.assertNotIn("catalog_lookup", second)
        self.assertEqual([item["output"] for item in result["column_lineage"]], ["*", "*"])

    def test_quoted_remote_source_does_not_reuse_local_table_metadata(self):
        result = analyze_oracle_sql(
            'SELECT local_result.* FROM "Reports" local_result CROSS JOIN "Reports"@archive',
            oracle_catalog={(None, "Reports"): ["LOCAL_ID"]},
        )
        local, remote = self.table_nodes(result)
        self.assertEqual(local["columns"], ["LOCAL_ID"])
        self.assertNotIn("catalog_lookup", remote)
        self.assertEqual(remote["label"], "Reports@archive")

    def test_quoted_names_keep_distinct_table_and_column_identities(self):
        result = analyze_oracle_sql(
            'SELECT "Report".*, report.*, "Report"."Id" AS quoted_id, "Report".id AS unquoted_id '
            'FROM "Report" CROSS JOIN report',
            oracle_catalog={(None, "Report"): ["Id", "ID"], (None, "REPORT"): ["OTHER"]},
        )
        quoted, unquoted = self.table_nodes(result)
        self.assertEqual(quoted["catalog_lookup"], [None, "Report"])
        self.assertEqual(unquoted["catalog_lookup"], [None, "REPORT"])
        self.assertEqual(
            [item["base_sources"][0]["label"] for item in result["column_lineage"]],
            ["Report.Id", "Report.ID", "report.OTHER", "Report.Id", "Report.ID"],
        )

    def test_merged_join_star_stays_symbolic_and_qualified_star_expands(self):
        catalog = {(None, "A"): ["ID", "LEFT_SIDE"], (None, "B"): ["ID", "RIGHT_SIDE"]}
        for join in ("JOIN b USING (id)", "NATURAL JOIN b"):
            with self.subTest(join=join):
                result = analyze_oracle_sql(f"SELECT *, a.* FROM a {join}", oracle_catalog=catalog)
                self.table_nodes(result)
                self.assertEqual([item["output"] for item in result["column_lineage"]], ["*", "ID", "LEFT_SIDE"])
                self.assertIn("unexpanded_join_star", {warning["code"] for warning in result["warnings"]})

    def test_deep_worker_restores_exact_catalog_keys_and_column_order(self):
        with patch.object(OracleLineageAnalyzer, "_analyze", side_effect=RecursionError):
            result = analyze_oracle_sql(
                'SELECT * FROM "Finance"."Report"',
                oracle_catalog={("Finance", "Report"): ["Z_ID", "A_NAME"]},
            )
        table, = self.table_nodes(result)
        self.assertEqual(table["columns"], ["Z_ID", "A_NAME"])


if __name__ == "__main__":
    unittest.main()
