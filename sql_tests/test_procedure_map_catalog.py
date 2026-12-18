"""The database map must stream full object coverage and statement-local lineage."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from etl.oracle import OracleOperationError
import oracle_procedure_map as catalog


class ProcedureMapCatalogTests(TestCase):
    def setUp(self):
        self.rows = {}
        self.queries = []
        self.definition_reads = []
        self.session = SimpleNamespace(connection=MagicMock(), profile=SimpleNamespace(call_timeout_ms=12000),
                                       operation=lambda _: nullcontext())

        def cursor():
            result = MagicMock()

            def execute(sql, binds):
                self.queries.append((sql, binds))
                key = sql.split("FROM SYS.")[1].split()[0]
                if "owner = 'PUBLIC'" in sql and "table_owner = :owner" not in sql:
                    key = "PUBLIC"
                values = self.rows.get(key, [])
                if isinstance(values, Exception):
                    raise values
                rows = list(values)

                def fetch(limit):
                    if key in ("ALL_VIEWS", "ALL_MVIEWS"):
                        self.definition_reads.append((key, result.arraysize, limit))
                    batch = rows[:limit]
                    del rows[:limit]
                    return batch

                result.fetchmany.side_effect = fetch
            result.execute.side_effect = execute
            return nullcontext(result)

        self.session.connection.cursor.side_effect = cursor

    def scan(self, owner="REPORTS"):
        pages = list(catalog.iter_schema_map(self.session, owner))
        self.objects = [row for page in pages for row in page.get("objects", ())]
        self.edges = [row for page in pages for row in page.get("edges", ())]
        self.warnings = [row for page in pages for row in page.get("warnings", ())]
        return pages

    def test_streams_whole_catalog_in_bounded_batches_and_binds_owner(self):
        self.rows["ALL_OBJECTS"] = [(f"T{i}", "TABLE") for i in range(9010)]
        scan = catalog.iter_schema_map(self.session, "Ops.West")
        first = next(scan)
        self.assertEqual(len(self.queries), 1)
        self.assertLess(len(first["objects"]), 9010)
        pages = [first, *scan]
        self.assertEqual(sum(len(page.get("objects", ())) for page in pages), 9010)
        for sql, binds in self.queries:
            self.assertNotIn("Ops.West", sql)
            self.assertEqual(binds["owner"], "Ops.West")
            self.assertTrue(sql.lstrip().startswith("SELECT"))

    def test_oracle_dependencies_synonyms_links_and_referential_edges(self):
        self.rows.update({
            "ALL_OBJECTS": [("T", "TABLE"), ("V", "VIEW"), ("MV", "MATERIALIZED VIEW")],
            "ALL_DEPENDENCIES": [("V", "VIEW", "STAGE", "INPUT", "TABLE", None),
                                 ("MV", "MATERIALIZED VIEW", "REPORTS", "V", "VIEW", None)],
            "ALL_SYNONYMS": [("PUBLIC", "TOT", "REPORTS", "T", None),
                             ("REPORTS", "REMOTE", "STAGE", "X", "OTHER")],
            "ALL_CONSTRAINTS": [("CHILD", "REPORTS", "T")],
            "ALL_TRIGGERS": [("UPDATE_T", "REPORTS", "T", "TABLE")],
        })
        self.scan()
        self.assertIn(["STAGE", "INPUT", "TABLE", "REPORTS", "V", "VIEW", "Oracle dependency"], self.edges)
        self.assertIn(["REPORTS", "T", "TABLE", "PUBLIC", "TOT", "SYNONYM", "Synonym target"], self.edges)
        self.assertIn(["STAGE", "X@OTHER", "RELATION", "REPORTS", "REMOTE", "SYNONYM", "Synonym target"], self.edges)
        self.assertIn(["REPORTS", "T", "TABLE", "REPORTS", "CHILD", "TABLE", "Foreign key"], self.edges)
        self.assertIn(["REPORTS", "T", "TABLE", "REPORTS", "UPDATE_T", "TRIGGER", "Trigger target"], self.edges)

    def test_view_definitions_keep_aliases_and_cross_schema_materialized_view_inputs(self):
        self.session._map_excluded_owners = {"SYS", "SYSTEM"}
        self.rows.update({
            "ALL_OBJECTS": [("V", "VIEW"), ("MV", "MATERIALIZED VIEW"), ("RAW_ALIAS", "SYNONYM")],
            "ALL_SYNONYMS": [("REPORTS", "RAW_ALIAS", "STAGE", "RAW_TAB", None)],
            "PUBLIC": [("PUBLIC", "PUBLIC_ACCOUNTS", "DATA", "ACCOUNTS", None)],
            "ALL_DEPENDENCIES": [("V", "VIEW", "STAGE", "RAW_TAB", "TABLE", None)],
            "ALL_VIEWS": [("V", "VIEW", "WITH src AS (SELECT id FROM raw_alias) "
                           "SELECT src.id FROM src JOIN public_accounts a ON a.id = src.id")],
            "ALL_MVIEWS": [("MV", "MATERIALIZED VIEW", 'SELECT * FROM v UNION ALL SELECT * FROM "Ops.West".snap')],
        })
        self.scan()
        self.assertEqual(self.warnings, [])
        self.assertIn(["STAGE", "RAW_TAB", "TABLE", "REPORTS", "V", "VIEW", "Oracle dependency"], self.edges)
        self.assertIn(["DATA", "ACCOUNTS", "RELATION", "PUBLIC", "PUBLIC_ACCOUNTS", "SYNONYM", "Synonym target"],
                      self.edges)
        self.assertCountEqual([edge for edge in self.edges if edge[-1] == "View input"], [
            ["REPORTS", "RAW_ALIAS", "SYNONYM", "REPORTS", "V", "VIEW", "View input"],
            ["PUBLIC", "PUBLIC_ACCOUNTS", "SYNONYM", "REPORTS", "V", "VIEW", "View input"],
        ])
        self.assertCountEqual([edge for edge in self.edges if edge[-1] == "Materialized view input"], [
            ["REPORTS", "V", "VIEW", "REPORTS", "MV", "MATERIALIZED VIEW", "Materialized view input"],
            ["Ops.West", "SNAP", "RELATION", "REPORTS", "MV", "MATERIALIZED VIEW", "Materialized view input"],
        ])

    def test_definition_limits_apply_before_fetch_and_before_parsing_and_preserve_later_views(self):
        self.rows.update({
            "ALL_OBJECTS": [(name, "VIEW") for name in ("BAD", "LARGE", "MISSING", "VALID")],
            "ALL_VIEWS": [("BAD", "VIEW", "SELECT * FROM"), ("LARGE", "VIEW", "SELECT '" + "é" * 50 + "' FROM T"),
                          ("VALID", "VIEW", "SELECT * FROM stage.base_tab")],
            "ALL_DEPENDENCIES": [("LARGE", "VIEW", "STAGE", "OLD", "TABLE", None)],
        })
        with patch.object(catalog, "MAX_SQL_SIZE", 80):
            self.scan()
        lookups = [(sql, binds) for sql, binds in self.queries if "SYS.ALL_VIEWS" in sql or "SYS.ALL_MVIEWS" in sql]
        self.assertEqual(len(lookups), 2)
        for sql, binds in lookups:
            self.assertIn("<= :max_length", sql)
            self.assertEqual(binds, {"owner": "REPORTS", "max_length": 80})
        self.assertTrue(all(size <= 8 and limit <= 8 for _, size, limit in self.definition_reads))
        self.assertIn(["STAGE", "OLD", "TABLE", "REPORTS", "LARGE", "VIEW", "Oracle dependency"], self.edges)
        self.assertIn(["STAGE", "BASE_TAB", "RELATION", "REPORTS", "VALID", "VIEW", "View input"], self.edges)
        self.assertEqual(sum(edge[-1] == "View input" for edge in self.edges), 1)
        for name in ("BAD", "LARGE", "MISSING"):
            self.assertIn(name, " ".join(self.warnings))
        self.assertNotIn("SELECT", " ".join(self.warnings))

    def test_failed_view_lookup_preserves_dictionary_and_materialized_views_and_marks_scan_partial(self):
        self.rows.update({
            "ALL_VIEWS": OracleOperationError("View read timed out."),
            "ALL_OBJECTS": [("V", "VIEW"), ("MV", "MATERIALIZED VIEW")],
            "ALL_DEPENDENCIES": [("V", "VIEW", "STAGE", "INPUT", "TABLE", None)],
            "ALL_MVIEWS": [("MV", "MATERIALIZED VIEW", "SELECT * FROM v")],
        })
        pages = self.scan()
        self.assertTrue(any(page.get("partial") for page in pages))
        self.assertIn("View read timed out", " ".join(self.warnings))
        self.assertIn(["STAGE", "INPUT", "TABLE", "REPORTS", "V", "VIEW", "Oracle dependency"], self.edges)
        self.assertIn(["REPORTS", "V", "VIEW", "REPORTS", "MV", "MATERIALIZED VIEW", "Materialized view input"],
                      self.edges)

    def test_large_view_catalog_streams_before_finishing_and_has_no_detail_mode_row_cap(self):
        self.rows["ALL_VIEWS"] = [(f"V{i}", "VIEW", "SELECT * FROM stage.data_tab") for i in range(1201)]
        with patch.object(catalog, "_sql_lineage", return_value=(["STAGE.DATA_TAB"], [], [], [], [])) as parse:
            pages = catalog.iter_schema_map(self.session, "REPORTS")
            first = next(pages)
            self.assertEqual(len(self.definition_reads), 1)
            self.assertLess(parse.call_count, len(self.rows["ALL_VIEWS"]))
            self.assertEqual(first["edges"][0][4], "V0")
            count = len(first["edges"]) + sum(len(page.get("edges", ())) for page in pages)
            self.assertEqual(count, 1201)
            self.assertEqual(parse.call_count, 1201)

    def test_static_dml_has_distinct_lineage_for_each_statement_and_procedure(self):
        self.rows.update({
            "ALL_OBJECTS": [("LOADS", "PACKAGE BODY"), ("A", "TABLE"), ("B", "TABLE"), ("LINK", "SYNONYM")],
            "ALL_SYNONYMS": [("REPORTS", "LINK", "STAGE", "INPUT", None)],
            "ALL_SOURCE": [
                ("LOADS", "PACKAGE BODY", 1, "PACKAGE BODY loads AS"),
                ("LOADS", "PACKAGE BODY", 2, "PROCEDURE copy_all IS BEGIN"),
                ("LOADS", "PACKAGE BODY", 3,
                 'INSERT INTO a SELECT id FROM link; INSERT INTO b SELECT id FROM "Ops.West".other;'),
                ("LOADS", "PACKAGE BODY", 4, "END; END;"),
            ],
        })
        with patch.object(catalog, "_BATCH", 2):
            self.scan()
        self.assertEqual(self.warnings, [])
        self.assertIn(["REPORTS", "LOADS", "PACKAGE BODY", "REPORTS", "LOADS.COPY_ALL", "PROCEDURE", "Contains"],
                      self.edges)
        targets = {row[4]: row[1] for row in self.edges if row[-1] == "Writes"}
        self.assertNotEqual(targets["A"], targets["B"])
        self.assertIn(["REPORTS", "LINK", "SYNONYM", "REPORTS", targets["A"], "STATEMENT", "Reads"], self.edges)
        self.assertIn(["Ops.West", "OTHER", "RELATION", "REPORTS", targets["B"], "STATEMENT", "Reads"], self.edges)
        self.assertNotIn(["REPORTS", "LINK", "SYNONYM", "REPORTS", targets["B"], "STATEMENT", "Reads"], self.edges)

    def test_prior_rows_and_deletion_filters_do_not_create_population_paths(self):
        self.rows.update({
            "ALL_OBJECTS": [(name, "TABLE") for name in ("T", "FEED", "EXPIRED")],
            "ALL_SOURCE": [
                ("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN"),
                ("P", "PROCEDURE", 2, "UPDATE t SET code=(SELECT MAX(code) FROM feed);"),
                ("P", "PROCEDURE", 3, "DELETE FROM t WHERE id IN (SELECT id FROM expired); END;"),
            ],
        })
        self.scan()
        self.assertEqual({edge[1] for edge in self.edges if edge[-1] == "Reads"}, {"FEED", "EXPIRED"})
        self.assertTrue(any(edge[1] == "T" and edge[-1] == "Existing rows" for edge in self.edges))
        self.assertEqual([edge[1] for edge in self.edges if edge[-1] == "Deletes"], ["P · DELETE (line 3)"])
        self.assertEqual([edge[1] for edge in self.edges if edge[-1] == "Writes"], ["P · UPDATE (line 2)"])

    def test_public_synonyms_resolve_only_unqualified_nonlocal_names(self):
        self.rows.update({
            "ALL_OBJECTS": [("T", "TABLE"), ("LOCAL_TAB", "TABLE"), ("PRIVATE_NAME", "SYNONYM")],
            "ALL_SYNONYMS": [("REPORTS", "PRIVATE_NAME", "STAGE", "PRIVATE_TAB", None)],
            "PUBLIC": [("PUBLIC", name, "DATA", "PUB_" + name, None)
                       for name in ("ALIAS_TAB", "LOCAL_TAB", "PRIVATE_NAME", "UNUSED")],
            "ALL_SOURCE": [
                ("LOAD", "PROCEDURE", 1, "PROCEDURE load IS BEGIN"),
                ("LOAD", "PROCEDURE", 2, "INSERT INTO t SELECT id FROM alias_tab;"),
                ("LOAD", "PROCEDURE", 3, "INSERT INTO t SELECT id FROM local_tab;"),
                ("LOAD", "PROCEDURE", 4, "INSERT INTO t SELECT id FROM private_name;"),
                ("LOAD", "PROCEDURE", 5, "INSERT INTO t SELECT id FROM other.alias_tab; END;"),
            ],
        })
        self.scan()
        reads = [edge[:3] for edge in self.edges if edge[-1] == "Reads"]
        self.assertEqual(reads, [["PUBLIC", "ALIAS_TAB", "SYNONYM"], ["REPORTS", "LOCAL_TAB", "TABLE"],
                                 ["REPORTS", "PRIVATE_NAME", "SYNONYM"], ["OTHER", "ALIAS_TAB", "RELATION"]])
        self.assertEqual([edge for edge in self.edges if edge[3] == "PUBLIC"],
                         [["DATA", "PUB_ALIAS_TAB", "RELATION", "PUBLIC", "ALIAS_TAB", "SYNONYM", "Synonym target"]])

    def test_application_scan_hides_public_and_private_system_aliases_across_batches(self):
        self.session._map_excluded_owners = {"SYS", "SYSTEM", "SYSAPP"}
        self.rows.update({
            "ALL_OBJECTS": [("T", "TABLE"), ("NESTED", "SYNONYM"), ("HIDDEN", "SYNONYM"),
                            ("VISIBLE", "SYNONYM"), ("USER_OBJECTS", "TABLE")],
            "ALL_SYNONYMS": [("REPORTS", "NESTED", "REPORTS", "HIDDEN", None),
                             ("REPORTS", "HIDDEN", "SYSAPP", "INTERNAL_TAB", None),
                             ("REPORTS", "VISIBLE", "STAGE", "INPUT", None)],
            "PUBLIC": [("PUBLIC", "USER_TABLES", "SYS", "USER_TABLES", None),
                       ("PUBLIC", "USER_OBJECTS", "SYS", "USER_OBJECTS", None),
                       ("PUBLIC", "INPUT_DATA", "STAGE", "INPUT", None)],
            "ALL_DEPENDENCIES": [("LOAD", "PROCEDURE", "REPORTS", "HIDDEN", "SYNONYM", None),
                                 ("LOAD", "PROCEDURE", "PUBLIC", "USER_TABLES", "SYNONYM", None)],
            "ALL_SOURCE": [
                ("LOAD", "PROCEDURE", 1, "PROCEDURE load IS BEGIN"),
                ("LOAD", "PROCEDURE", 2, "INSERT INTO t SELECT id FROM user_tables;"),
                ("LOAD", "PROCEDURE", 3, "INSERT INTO t SELECT id FROM nested;"),
                ("LOAD", "PROCEDURE", 4, "INSERT INTO hidden SELECT id FROM visible;"),
                ("LOAD", "PROCEDURE", 5, "INSERT INTO t SELECT id FROM input_data;"),
                ("LOAD", "PROCEDURE", 6, "INSERT INTO t SELECT id FROM user_objects; END;"),
            ],
        })
        with patch.object(catalog, "_BATCH", 1):
            self.scan()
        self.assertEqual(self.warnings, [])
        self.assertEqual(self.objects, [["REPORTS", "T", "TABLE"], ["REPORTS", "VISIBLE", "SYNONYM"],
                                        ["REPORTS", "USER_OBJECTS", "TABLE"]])
        for edge in self.edges:
            self.assertFalse(set(edge).intersection({"SYS", "SYSAPP", "USER_TABLES", "HIDDEN", "NESTED"}), edge)
        self.assertEqual([edge[:3] for edge in self.edges if edge[-1] == "Reads"], [
            ["REPORTS", "VISIBLE", "SYNONYM"], ["PUBLIC", "INPUT_DATA", "SYNONYM"],
            ["REPORTS", "USER_OBJECTS", "TABLE"],
        ])
        self.session._map_excluded_owners = set()
        self.scan()
        self.assertIn(["REPORTS", "NESTED", "SYNONYM"], self.objects)
        self.assertIn(["PUBLIC", "USER_TABLES", "SYNONYM"], [e[:3] for e in self.edges if e[-1] == "Reads"])

    def test_writes_through_synonyms_reach_physical_targets_and_preserve_steps(self):
        self.rows.update({
            "ALL_OBJECTS": [("A", "TABLE"), ("B", "TABLE"), ("FINAL_TAB", "TABLE")],
            "ALL_SYNONYMS": [("REPORTS", "DEST", "REPORTS", "MID", None),
                             ("REPORTS", "MID", "REPORTS", "FINAL_TAB", None)],
            "PUBLIC": [("PUBLIC", "EXT_DEST", "DATA", "TARGET_TAB", "REMOTE")],
            "ALL_SOURCE": [
                ("LOAD", "PROCEDURE", 1, "PROCEDURE load IS BEGIN"),
                ("LOAD", "PROCEDURE", 2, "INSERT INTO dest SELECT id FROM a; INSERT INTO ext_dest SELECT id FROM b; END;"),
            ],
        })
        self.scan()
        writes = {tuple(edge[3:6]): edge[1] for edge in self.edges if edge[-1] == "Writes"}
        self.assertEqual(writes["REPORTS", "DEST", "SYNONYM"], writes["REPORTS", "FINAL_TAB", "TABLE"])
        self.assertEqual(writes["PUBLIC", "EXT_DEST", "SYNONYM"], writes["DATA", "TARGET_TAB@REMOTE", "RELATION"])
        self.assertNotEqual(writes["REPORTS", "FINAL_TAB", "TABLE"], writes["DATA", "TARGET_TAB@REMOTE", "RELATION"])

    def test_circular_aliases_terminate_without_duplicate_writes(self):
        self.session._map_excluded_owners = {"SYS", "SYSTEM"}
        self.rows["ALL_SYNONYMS"] = [("REPORTS", "ALIAS1", "REPORTS", "ALIAS2", None),
                                     ("REPORTS", "ALIAS2", "REPORTS", "ALIAS1", None)]
        self.rows["ALL_SOURCE"] = [
            ("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN INSERT INTO alias1 SELECT 1 FROM dual; END;"),
        ]
        self.scan()
        self.assertEqual([edge[4] for edge in self.edges if edge[-1] == "Writes"], ["ALIAS1", "ALIAS2"])

    def test_public_synonym_lookup_reused_but_each_schema_has_its_own_edges(self):
        self.rows["PUBLIC"] = [("PUBLIC", "INPUT_DATA", "STAGE", "DATA_TAB", None)]
        self.rows["ALL_SOURCE"] = [
            ("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN INSERT INTO t SELECT id FROM input_data; END;"),
        ]
        for owner in ("TEAM1", "TEAM2"):
            self.scan(owner)
            self.assertIn(["STAGE", "DATA_TAB", "RELATION", "PUBLIC", "INPUT_DATA", "SYNONYM", "Synonym target"],
                          self.edges)
        self.assertEqual(sum(sql == catalog._PUBLIC_SYNONYMS for sql, _ in self.queries), 1)

    def test_public_lookup_failure_does_not_hide_writes_or_cache_an_incomplete_map(self):
        self.rows["PUBLIC"] = OracleOperationError("Lookup timed out.")
        self.rows["ALL_OBJECTS"] = [("OUT_DATA", "TABLE")]
        self.rows["ALL_SOURCE"] = [
            ("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN INSERT INTO out_data SELECT id FROM input_data; END;"),
        ]
        pages = self.scan()
        self.assertTrue(any(page.get("partial") for page in pages))
        self.assertIn("PUBLIC synonym lookup failed", self.warnings[0])
        self.assertEqual([edge[4] for edge in self.edges if edge[-1] == "Writes"], ["OUT_DATA"])

    def test_section_error_does_not_suppress_other_sections(self):
        self.rows["ALL_OBJECTS"] = OracleOperationError("Data lookup timed out.")
        self.rows["ALL_DEPENDENCIES"] = [("V", "VIEW", "STAGE", "INPUT", "TABLE", None)]
        pages = self.scan()
        self.assertTrue(any(page.get("partial") for page in pages))
        self.assertIn("REPORTS", self.warnings[0])
        self.assertTrue(self.edges)

    def test_lost_session_aborts_map_at_failed_lookup(self):
        for owner, lookup in (("SYS", "SESSION_PRIVS"), ("REPORTS", "ALL_OBJECTS"), ("REPORTS", "PUBLIC")):
            with self.subTest(lookup=lookup):
                lost = OracleOperationError("Connection lost.", code="DPY-4011", uncertain=True)
                self.rows = {lookup: lost, "ALL_SOURCE": [
                    ("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN INSERT INTO t SELECT id FROM ext; END;"),
                ]}
                with self.assertRaises(OracleOperationError) as raised:
                    self.scan(owner)
                self.assertIs(raised.exception, lost)
                self.assertFalse(hasattr(self.session, "_map_public_error"))

    def test_one_large_unit_does_not_prevent_later_sources(self):
        self.rows["ALL_SOURCE"] = [("BIG", "PROCEDURE", 1, "X" * 500),
                                    ("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN INSERT INTO t SELECT id FROM u; END;")]
        with patch.object(catalog, "_MAX_UNIT_BYTES", 100):
            self.scan()
        self.assertIn("REPORTS.BIG", self.warnings[0])
        self.assertEqual([edge[4] for edge in self.edges if edge[-1] == "Writes"], ["T"])
