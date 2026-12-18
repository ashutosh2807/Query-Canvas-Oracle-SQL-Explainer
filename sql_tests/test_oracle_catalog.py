from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from etl.oracle import OracleConfigurationError
from oracle_catalog import load_oracle_schema


class OracleCatalogTests(TestCase):
    def setUp(self):
        self.profile = SimpleNamespace(test_only=False, call_timeout_ms=900_000)
        self.session = MagicMock()
        self.session.profile = self.profile
        self.connection = self.session.connection
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.session.operation.side_effect = lambda operation: nullcontext()
        self.executions = []
        self.columns = {}
        self.synonyms = {}
        self.current_schema = "REPORTS"
        self.session_user = "REPORTS"

        def execute(sql, binds=None):
            self.executions.append((sql, binds))
            if "FROM SYS.DUAL" in sql:
                rows = [(self.current_schema, self.session_user)]
            elif "FROM SYS.ALL_TAB_COLUMNS" in sql:
                rows = [(column,) for column in self.columns.get((binds["owner"], binds["table_name"]), [])]
            elif "FROM SYS.ALL_SYNONYMS" in sql:
                synonym = self.synonyms.get((binds["owner"], binds["table_name"]))
                if synonym is None and binds["allow_public"]:
                    synonym = self.synonyms.get(("PUBLIC", binds["table_name"]))
                rows = [synonym] if synonym else []
            else:
                raise AssertionError(f"Unexpected catalog statement: {sql}")
            self.cursor.fetchmany.side_effect = lambda size: rows[:size]

        self.cursor.execute.side_effect = execute
        self.enterContext(patch("oracle_catalog._load_profiles", return_value={"reports": self.profile}))
        self.open_profile = self.enterContext(
            patch("oracle_catalog._open_profile", return_value=nullcontext(self.session))
        )

    def test_reads_current_and_explicit_owner_columns_in_catalog_order(self):
        self.columns = {
            ("REPORTS", "ENTRIES"): ["Z_ID", "A_ID"],
            ("Sales Data", "Daily"): ["Day", "Net Amount"],
        }
        schema, missing = load_oracle_schema("reports", [(None, "ENTRIES"), ("Sales Data", "Daily"), (None, "ENTRIES")])
        self.assertEqual(schema, {(None, "ENTRIES"): ["Z_ID", "A_ID"], ("Sales Data", "Daily"): ["Day", "Net Amount"]})
        self.assertEqual(missing, [])
        self.open_profile.assert_called_once_with(self.profile, probe=True)
        self.assertLessEqual(self.connection.call_timeout, 5000)
        column_queries = [(sql, binds) for sql, binds in self.executions if "FROM SYS.ALL_TAB_COLUMNS" in sql]
        self.assertEqual(len(column_queries), 2)
        for sql, binds in column_queries:
            self.assertIn("column_id IS NOT NULL", sql)
            self.assertIn("ORDER BY c.column_id", sql)
            self.assertNotIn(binds["table_name"], sql)
        self.connection.commit.assert_not_called()

    def test_follows_local_synonyms_and_leaves_remote_or_missing_objects_unresolved(self):
        self.columns = {("ACCOUNTS", "BALANCES"): ["AMOUNT"]}
        self.synonyms = {
            ("REPORTS", "BALANCES"): ("ACCOUNTS", "BALANCES", None),
            ("PUBLIC", "PUBLIC_BALANCES"): ("ACCOUNTS", "BALANCES", None),
            ("REPORTS", "REMOTE_BALANCES"): ("ACCOUNTS", "BALANCES", "remote.example"),
            ("REPORTS", "CYCLE"): ("REPORTS", "CYCLE", None),
        }
        refs = [(None, "BALANCES"), (None, "PUBLIC_BALANCES"), (None, "REMOTE_BALANCES"), (None, "CYCLE"),
                ("ELSEWHERE", "PUBLIC_BALANCES")]
        schema, missing = load_oracle_schema("reports", refs)
        self.assertEqual(schema, {refs[0]: ["AMOUNT"], refs[1]: ["AMOUNT"]})
        self.assertEqual(missing, refs[2:])
        self.assertFalse(any("remote.example" in str(execution) for execution in self.executions))
        self.assertEqual(sum(binds == {"owner": "ACCOUNTS", "table_name": "BALANCES"}
                             for _, binds in self.executions), 1)

    def test_budget_only_returns_complete_catalog_objects(self):
        self.columns = {
            ("REPORTS", "FIRST"): ["B", "A"],
            ("REPORTS", "WIDE"): ["B", "A"],
            ("REPORTS", "LAST"): ["A"],
        }
        with patch("oracle_catalog._MAX_COLUMNS", 3):
            schema, missing = load_oracle_schema("reports", [(None, "FIRST"), (None, "WIDE"), (None, "LAST")])
        self.assertEqual(schema, {(None, "FIRST"): ["B", "A"], (None, "LAST"): ["A"]})
        self.assertEqual(missing, [(None, "WIDE")])

    def test_catalog_deadline_keeps_completed_results(self):
        self.columns = {("REPORTS", "FIRST"): ["ID"], ("REPORTS", "SECOND"): ["NAME"]}
        with patch("oracle_catalog.monotonic", side_effect=[0, 0, 0, 0, 0, 9]):
            schema, missing = load_oracle_schema("reports", [(None, "FIRST"), (None, "SECOND")])
        self.assertEqual(schema, {(None, "FIRST"): ["ID"]})
        self.assertEqual(missing, [(None, "SECOND")])
        self.assertEqual(len(self.executions), 2)

    def test_skips_public_fallback_if_current_schema_has_different_owner(self):
        self.current_schema = "OTHER_OWNER"
        self.columns = {("REPORTS", "ENTRIES"): ["ID"]}
        self.synonyms = {("PUBLIC", "ENTRIES"): ("REPORTS", "ENTRIES", None)}
        self.assertEqual(load_oracle_schema("reports", [(None, "ENTRIES")]), ({}, [(None, "ENTRIES")]))

    def test_disallows_unconfigured_test_only_profile_and_skips_empty_scope(self):
        self.assertEqual(load_oracle_schema("reports", []), ({}, []))
        with self.assertRaises(OracleConfigurationError):
            load_oracle_schema("unknown", [(None, "ENTRIES")])
        self.profile.test_only = True
        with self.assertRaises(OracleConfigurationError):
            load_oracle_schema("reports", [(None, "ENTRIES")])
        self.open_profile.assert_not_called()
