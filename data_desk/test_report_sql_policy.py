from unittest import TestCase

from data_desk.exporting import plan_export


class ReportSQLPolicyTests(TestCase):
    def test_common_oracle_builtins_and_syntax_are_available(self):
        queries = (
            "WITH items (value, day) AS (SELECT 1, DATE '2026-12-04' FROM dual) "
            "SELECT NVL(value, 0), TO_CHAR(ADD_MONTHS(day, 1), 'YYYY-MM'), "
            "CAST(value AS NUMBER(12, 2)), EXTRACT(MONTH FROM day), CASE WHEN value > 0 THEN 1 ELSE 0 END, "
            "ROW_NUMBER() OVER (ORDER BY day), LAST_VALUE(value IGNORE NULLS) OVER (ORDER BY day) "
            "FROM items WHERE EXISTS (SELECT 1 FROM dual) AND value IN (1, 2);",
            "SELECT q'[report ; @ nextval]', value FROM demo_a a, demo_b b WHERE a.id = b.id(+)",
            "WITH first_item AS (SELECT q'[first entry]' FROM dual), second_item (value) AS (SELECT 2 FROM dual) "
            "SELECT value FROM second_item UNION ALL SELECT 1 FROM dual",
            "SELECT COUNT(*) FROM report_rows GROUP BY GROUPING SETS ((team), ROLLUP(region))",
            "SELECT LEVEL, SYS_CONNECT_BY_PATH(team, '/') FROM report_teams "
            "START WITH (parent_id IS NULL) CONNECT BY NOCYCLE (PRIOR id = parent_id)",
            "SELECT SUM(amount) OVER (PARTITION BY team ORDER BY report_date "
            "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) FROM report_rows",
        )
        for sql in queries:
            with self.subTest(sql=sql):
                self.assertEqual(plan_export({"queries": [{"sql": sql}]}), ["report.csv"])

    def test_report_select_rejects_operations_outside_read_only_sql(self):
        queries = (
            ("SELECT app_total(1) FROM dual", "built-in Oracle functions"),
            ("SELECT reports.stats.calculate_total(1) FROM dual", "built-in Oracle functions"),
            ('SELECT "ABS"(1) FROM dual', "built-in Oracle functions"),
            ("SELECT LEFT('sample', 1) FROM dual", "built-in Oracle functions"),
            ("SELECT * FROM TABLE(report_rows())", "built-in Oracle functions"),
            ("SELECT * FROM EXTERNAL (report_rows)", "external tables"),
            ("SELECT report_numbers.NEXTVAL FROM dual", "advance Oracle sequences"),
            ("SELECT amount FROM balances@report_link", "database links"),
            ("SELECT team FROM team_balances FOR UPDATE", "FOR UPDATE"),
        )
        for sql, error in queries:
            with self.subTest(sql=sql), self.assertRaisesRegex(ValueError, error):
                plan_export({"queries": [{"sql": sql}]})
