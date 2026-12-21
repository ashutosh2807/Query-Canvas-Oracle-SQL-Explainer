from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import oracle_procedure_catalog as catalog
from etl.oracle import OracleConfigurationError, OracleOperationError
from oracle_procedure_catalog import load_oracle_procedure_catalog


class ProcedureCatalogTests(TestCase):
    def oracle_fixture(self, *, visible=("Ops.West", "REPORTS"), current="REPORTS"):
        profile = SimpleNamespace(test_only=False, call_timeout_ms=5000)
        session = MagicMock(profile=profile)
        session.operation.side_effect = lambda _: nullcontext()
        queries = []
        metadata = {"schemas": [(owner, current, "Y" if owner == "SYS" else "N") for owner in visible]}

        def cursor():
            cur = MagicMock()

            def execute(statement, binds):
                queries.append((statement, binds))
                if "CURRENT_SCHEMA" in statement:
                    key = "schemas"
                elif "ALL_SYNONYMS" in statement:
                    key = "synonyms"
                else:
                    key = (binds["owner"], statement.split("FROM SYS.")[1].split()[0])
                values = metadata.get(key, [])
                if isinstance(values, Exception):
                    raise values
                rows = list(values)

                def fetch(size):
                    batch = rows[:size]
                    del rows[:size]
                    return batch

                cur.fetchmany.side_effect = fetch

            cur.execute.side_effect = execute
            return nullcontext(cur)

        session.connection.cursor.side_effect = cursor
        self.enterContext(patch.object(catalog, "_load_profiles", return_value={"warehouse": profile}))
        opened = self.enterContext(patch.object(catalog, "_open_profile", return_value=nullcontext(session)))
        return metadata, queries, opened

    def test_column_budget_never_returns_partial_table_columns(self):
        metadata, queries, opened = self.oracle_fixture()
        metadata["REPORTS", "ALL_TAB_COLUMNS"] = [("A", "ID"), ("B", "AA"), ("B", "BB")]
        session = opened.return_value.__enter__()
        columns = catalog.read_procedure_columns(session, "REPORTS", ["A", "B"], limit=2)
        self.assertEqual(columns, {"A": ["ID"]})
        self.assertIn("ORDER BY table_name, column_id", queries[-1][0])

    def test_discovery_lists_current_schema_first_with_accessible_object_owners(self):
        _, queries, opened = self.oracle_fixture(visible=("Ops.West", "SYS", "REPORTS", "PUBLIC"))
        self.assertEqual(catalog.list_oracle_schemas("warehouse"), {
            "current_schema": "REPORTS", "schemas": ["REPORTS", "Ops.West", "SYS"], "system_schemas": ["SYS"],
        })
        opened.assert_called_once()
        self.assertTrue(opened.call_args.kwargs["probe"])
        sql, = [statement for statement, _ in queries]
        self.assertIn("ORACLE_MAINTAINED", sql)
        for literal in ("SYS.ALL_OBJECTS", "CURRENT_SCHEMA", "SYS.DUAL", "PACKAGE BODY", "MATERIALIZED VIEW",
                        "TRIGGER", "SEQUENCE", "TYPE BODY",
                        "SYS.ALL_TAB_PRIVS_RECD", "SYS.ALL_COL_PRIVS_RECD", "SYS.SESSION_PRIVS", "SYS.ALL_SYNONYMS"):
            self.assertIn(literal, sql)

    def test_system_classification_uses_oracle_flag_instead_of_name_prefix(self):
        metadata, _, _ = self.oracle_fixture()
        metadata["schemas"] = [("SYS_REPORTS", "SYS_REPORTS", "N"), ("ORDPLUGINS", "SYS_REPORTS", "Y")]
        self.assertEqual(catalog.list_oracle_schemas("warehouse")["system_schemas"], ["ORDPLUGINS"])

    def test_current_application_owner_remains_selectable_when_flagged_maintained(self):
        metadata, _, _ = self.oracle_fixture()
        for current, expected in (("REPORTS", ["SYS"]), ("SYS", ["REPORTS", "SYS"])):
            metadata["schemas"] = [(owner, current, "Y") for owner in ("REPORTS", "SYS")]
            self.assertEqual(catalog.list_oracle_schemas("warehouse")["system_schemas"], expected)

    def test_discovery_and_load_reject_unavailable_profiles_and_owners_before_scanning(self):
        metadata, queries, opened = self.oracle_fixture()
        for invalid in ("missing", "test"):
            with patch.object(catalog, "_load_profiles", return_value={"test": SimpleNamespace(test_only=True)}):
                with self.assertRaises(OracleConfigurationError):
                    catalog.list_oracle_schemas(invalid)
        opened.assert_not_called()
        for owners in ([], ["REPORTS", "HIDDEN"], ["OPS.WEST"], ["PUBLIC"], [None]):
            with self.subTest(owners=owners), self.assertRaises(OracleConfigurationError):
                load_oracle_procedure_catalog("warehouse", owners)
        self.assertTrue(all("CURRENT_SCHEMA" in query for query, _ in queries))
        metadata["schemas"] = OracleOperationError("Schema lookup failed.")
        with self.assertRaises(OracleOperationError):
            catalog.list_oracle_schemas("warehouse")
        with self.assertRaises(OracleOperationError):
            load_oracle_procedure_catalog("warehouse", ["REPORTS"])

    def test_multi_owner_scan_uses_one_session_and_one_synonym_lookup(self):
        metadata, queries, opened = self.oracle_fixture()
        owners = ["REPORTS", "Ops.West"]
        for owner in owners:
            metadata[owner, "ALL_SOURCE"] = [("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN NULL; END;")]
            metadata[owner, "ALL_OBJECTS"] = [(owner, "T", "TABLE")]
            metadata[owner, "ALL_VIEWS"] = [("V", "VIEW", "SELECT * FROM T")]
            metadata[owner, "ALL_MVIEWS"] = [("M", "MATERIALIZED VIEW", "SELECT * FROM V")]
            metadata[owner, "ALL_DEPENDENCIES"] = [("V", "VIEW", owner, "T", "TABLE", None)]
        metadata["synonyms"] = [("S", "REPORTS", "T", None, "PUBLIC"), ("S", "Ops.West", "T", None, "REPORTS")]
        result = load_oracle_procedure_catalog("warehouse", owners)
        opened.assert_called_once()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["warnings"], [])
        self.assertEqual([item["owner"] for item in result["files"]], owners)
        self.assertEqual([item["name"] for item in result["files"]], ["REPORTS.P.prc", "Ops.West.P.prc"])
        self.assertEqual(len({item["id"] for item in result["files"]}), 2)
        self.assertEqual(result["objects"], [(owner, "T", "TABLE") for owner in owners])
        self.assertEqual(result["dependencies"], [("V", "VIEW", owner, "T", "TABLE", None, owner) for owner in owners])
        self.assertEqual(result["definitions"], [
            (*row, owner) for owner in owners for view in ("ALL_VIEWS", "ALL_MVIEWS") for row in metadata[owner, view]
        ])
        self.assertEqual(result["synonyms"], metadata["synonyms"])
        self.assertTrue(all("Ops.West" not in query for query, _ in queries))
        aliases, = [binds for query, binds in queries if "SELECT synonym_name" in query]
        self.assertTrue(set(owners).issubset(aliases.values()))

    def test_large_selection_splits_oracle_synonym_lookups_and_keeps_one_public_alias(self):
        metadata, queries, opened = self.oracle_fixture()
        metadata["synonyms"] = [("SRC", "A", "T", None, "PUBLIC")]
        owners = [f"S{i}" for i in range(1250)]
        aliases = catalog._synonyms(opened.return_value.__enter__(), owners, True,
                                    catalog.monotonic() + 5, [], [])
        self.assertEqual(aliases, metadata["synonyms"])
        self.assertEqual([len(binds)-1 for _, binds in queries], [1000, 250])
        self.assertEqual([binds["has_home_objects"] for _, binds in queries], [0, 1])

    def test_combined_scan_shares_limits_and_names_schema_in_warnings(self):
        metadata, _, _ = self.oracle_fixture()
        for owner in ("REPORTS", "Ops.West"):
            metadata[owner, "ALL_SOURCE"] = [("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN NULL; END;")]
            metadata[owner, "ALL_OBJECTS"] = [(owner, "T", "TABLE")]
        metadata["Ops.West", "ALL_VIEWS"] = OracleOperationError("View lookup failed.")
        with patch.object(catalog, "_MAX_OBJECTS", 1), patch.object(catalog, "_MAX_RELATIONS", 1):
            result = load_oracle_procedure_catalog("warehouse", ["REPORTS", "Ops.West"])
        self.assertEqual(len(result["objects"]), 1)
        self.assertEqual(len(result["files"]), 1)
        self.assertIn("Ops.West", result["errors"][0])
        self.assertTrue(any("limit" in message for message in result["warnings"]))

    def test_each_empty_selected_owner_is_identified(self):
        self.oracle_fixture()
        result = load_oracle_procedure_catalog("warehouse", ["REPORTS", "Ops.West"])
        self.assertEqual(result["warnings"], [
            f"No {owner} routines or data objects were visible to this Oracle connection."
            for owner in ("REPORTS", "Ops.West")
        ])

    def test_source_and_view_byte_limits_apply_across_owners(self):
        metadata, _, _ = self.oracle_fixture()
        owners = ["REPORTS", "Ops.West"]
        for owner in owners:
            metadata[owner, "ALL_SOURCE"] = [("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN NULL; END;")]
            metadata[owner, "ALL_VIEWS"] = [("V", "VIEW", "SELECT * FROM T")]
        with patch.object(catalog, "_MAX_CATALOG_BYTES", 45), patch.object(catalog, "_MAX_DEFINITIONS_BYTES", 20):
            result = load_oracle_procedure_catalog("warehouse", owners)
        self.assertEqual([item["owner"] for item in result["files"]], ["REPORTS"])
        self.assertEqual(result["definitions"], [("V", "VIEW", "SELECT * FROM T", "REPORTS")])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertTrue(all("Ops.West" in message for message in result["warnings"]))

    def test_visible_objects_preserve_source_lines_and_bind_the_owner(self):
        profile = SimpleNamespace(test_only=False, call_timeout_ms=5000)
        session = MagicMock()
        session.profile = profile
        session.operation.side_effect = lambda _: nullcontext()
        cursors = [MagicMock() for _ in range(6)]
        source_cursor, object_cursor, dependency_cursor, view_cursor, mview_cursor, synonym_cursor = cursors
        session.connection.cursor.side_effect = [nullcontext(cursor) for cursor in cursors]
        source_cursor.fetchmany.side_effect = (
            [("LOAD_ACCOUNTS", "PROCEDURE", 1, "PROCEDURE load_accounts AS\n"),
             ("LOAD_ACCOUNTS", "PROCEDURE", 3, "BEGIN NULL; END;\n")],
            [("LOAD_BALANCES", "FUNCTION", 1, "FUNCTION load_balances RETURN NUMBER AS\n"),
             ("LOAD_BALANCES", "FUNCTION", 2, "BEGIN RETURN 1; END;\n")],
            [],
        )
        objects = [("TRREPS", "RAW_VIEW", "VIEW"), ("TRREPS", "SNAPSHOTS", "MATERIALIZED VIEW")]
        synonyms = [("RAW_ACCOUNTS", "FINANCE", "ACCOUNTS", None, "TRREPS")]
        dependencies = [("SNAPSHOTS", "MATERIALIZED VIEW", "TRREPS", "RAW_VIEW", "VIEW", None)]
        view_definitions = [("RAW_VIEW", "VIEW", "SELECT * FROM RAW_ACCOUNTS")]
        mview_definitions = [("SNAPSHOTS", "MATERIALIZED VIEW", "SELECT * FROM RAW_VIEW")]
        for cursor, rows in zip(cursors[1:], [objects, dependencies, view_definitions, mview_definitions, synonyms]):
            cursor.fetchmany.side_effect = (rows, [])
        with patch("oracle_procedure_catalog._load_profiles", return_value={"warehouse": profile}), patch(
            "oracle_procedure_catalog._open_profile", return_value=nullcontext(session),
        ):
            result = load_oracle_procedure_catalog("warehouse", "TRREPS")
        first, second = result["files"]
        self.assertEqual(first["source"], "PROCEDURE load_accounts AS\n\nBEGIN NULL; END;")
        self.assertEqual(second["name"], "TRREPS.LOAD_BALANCES.fnc")
        self.assertEqual(result["objects"], objects)
        self.assertEqual(result["synonyms"], synonyms)
        self.assertEqual(result["dependencies"], dependencies)
        self.assertEqual(result["definitions"], view_definitions + mview_definitions)
        self.assertEqual(result["errors"], [])
        for cursor, dictionary_view in zip(cursors, (
            "SYS.ALL_SOURCE", "SYS.ALL_OBJECTS", "SYS.ALL_DEPENDENCIES", "SYS.ALL_VIEWS", "SYS.ALL_MVIEWS", "SYS.ALL_SYNONYMS",
        )):
            statement, binds = cursor.execute.call_args.args
            self.assertIn(dictionary_view, statement)
            self.assertEqual(binds["owner"], "TRREPS")
            if cursor in (view_cursor, mview_cursor):
                self.assertIn(":max_length", statement)
                self.assertGreater(binds["max_length"], 0)
            elif cursor is synonym_cursor:
                self.assertIn("owner = 'PUBLIC'", statement)
                self.assertEqual(binds, {"owner": "TRREPS", "has_home_objects": 1})
            else:
                self.assertEqual(binds, {"owner": "TRREPS"})

    def test_section_failure_keeps_the_other_catalog_results(self):
        profile = SimpleNamespace(test_only=False, call_timeout_ms=5000)
        session = MagicMock(profile=profile)
        session.operation.side_effect = lambda _: nullcontext()
        cursors = [MagicMock() for _ in range(6)]
        session.connection.cursor.side_effect = [nullcontext(cursor) for cursor in cursors]
        for cursor in cursors:
            cursor.fetchmany.return_value = []
        cursors[0].execute.side_effect = OracleOperationError("Oracle source is unavailable.")
        cursors[1].fetchmany.side_effect = ([('TRREPS', 'REPORT', 'TABLE')], [])
        with patch("oracle_procedure_catalog._open_profile", return_value=nullcontext(session)):
            result = load_oracle_procedure_catalog("warehouse", "TRREPS", profile=profile)
        self.assertEqual(result["files"], [])
        self.assertEqual(result["objects"], [('TRREPS', 'REPORT', 'TABLE')])
        self.assertEqual(result["errors"], ["Oracle source catalog lookup could not finish. Oracle source is unavailable."])
        self.assertEqual(result["warnings"], result["errors"])

    def test_empty_home_catalog_checks_private_synonyms_without_seeding_public_ones(self):
        profile = SimpleNamespace(test_only=False, call_timeout_ms=5000)
        session = MagicMock(profile=profile)
        session.operation.side_effect = lambda _: nullcontext()
        cursors = [MagicMock() for _ in range(6)]
        session.connection.cursor.side_effect = [nullcontext(cursor) for cursor in cursors]
        for cursor in cursors:
            cursor.fetchmany.return_value = []
        with patch("oracle_procedure_catalog._open_profile", return_value=nullcontext(session)):
            result = load_oracle_procedure_catalog("warehouse", "TRREPS", profile=profile)
        statement, binds = cursors[-1].execute.call_args.args
        self.assertIn(":has_home_objects = 1", statement)
        self.assertEqual(binds, {"owner": "TRREPS", "has_home_objects": 0})
        self.assertEqual(result["synonyms"], [])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["warnings"], ["No TRREPS routines or data objects were visible to this Oracle connection."])
