"""Exercise real schema batches, NDJSON and SQLite snapshots with a generated Oracle catalog."""

from contextlib import nullcontext
from hashlib import sha256
from itertools import islice
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from etl.models import ProcedureCatalogSnapshot
import procedure_map_views as maps


class CatalogCursor:
    """Generate dictionary rows on demand, including a procedure with many writes."""

    def execute(self, query, binds):
        assert query.lstrip().startswith("SELECT ")
        owner = binds["owner"]
        if "SYS.ALL_OBJECTS" in query:
            self.rows = ((f"{prefix}{i}", kind) for kind, prefix, count in (
                ("TABLE", "T", 2048), ("VIEW", "V", 256), ("PROCEDURE", "P", 1),
            ) for i in range(count))
        elif "SYS.ALL_DEPENDENCIES" in query:
            self.rows = ((f"V{i}", "VIEW", owner, f"T{(i + j) % 2048}", "TABLE", None)
                         for i in range(256) for j in range(40))
        elif "SYS.ALL_CONSTRAINTS" in query:
            self.rows = ((f"T{i}", owner, f"T{i - 1}") for i in range(1, 2048))
        elif "SYS.ALL_VIEWS" in query:
            self.rows = ((f"V{i}", "VIEW", f"SELECT id FROM t{i}") for i in range(256))
        elif "SYS.ALL_SOURCE" in query:
            self.rows = self.procedure()
        else:
            self.rows = iter(())

    def procedure(self):
        yield "P0", "PROCEDURE", 1, "PROCEDURE p0 AS BEGIN"
        for i in range(128):
            yield "P0", "PROCEDURE", i + 2, f"INSERT INTO t{i + 1000} (id) SELECT id FROM v{i};"
        yield "P0", "PROCEDURE", 130, "END;"

    def fetchmany(self, limit):
        assert 0 < limit <= 256
        return list(islice(self.rows, limit))


class MapScaleTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("map-load-test"))
        self.owners = ["REPORTS", "STAGING"]
        self.enterContext(patch("procedure_map_views._resolve_profile", return_value=(object(), "fixture")))
        self.enterContext(patch("procedure_map_views._visible_schemas", return_value={"schemas": self.owners}))
        session = SimpleNamespace(connection=SimpleNamespace(cursor=lambda: nullcontext(CatalogCursor())),
                                  profile=SimpleNamespace(call_timeout_ms=5000), operation=lambda _: nullcontext())
        self.connect = self.enterContext(patch("procedure_map_views._open_profile", return_value=nullcontext(session)))

    def stream(self, owners):
        response = self.client.post(reverse("procedure_map"), {"oracle_profile": "test", "schemas": owners},
                                    content_type="application/json")
        self.assertTrue(response.streaming)
        for chunk in response.streaming_content:
            for line in chunk.splitlines():
                yield json.loads(line), line

    def load(self, cached):
        digest = sha256()
        tables = edges = definitions = statements = 0
        for row, line in self.stream(self.owners):
            if row["type"] == "batch":
                self.assertFalse(row.get("warnings"))
                self.assertLessEqual(len(row.get("edges", ())), 256)
                self.assertLessEqual(len(row.get("objects", ())), 256)
                tables += sum(kind == "TABLE" for _, _, kind in row.get("objects", ()))
                edges += len(row.get("edges", ()))
                definitions += len(row.get("definitions", ()))
                statements += len(row.get("statements", ()))
                digest.update(line)
            else:
                self.assertIn(row["type"], ("start", "schema", "done"), row)
        self.assertEqual(row, {"type": "done", "total": 2, "completed": 2, "cached": cached, "partial": False})
        self.assertEqual((tables, definitions, statements), (4096, 512, 256))
        self.assertEqual(edges, 2 * (256 * 40 + 2047 + 256 + 128 * 3))
        return digest.digest()

    def test_dense_map_and_cache_replay_retain_all_pages_and_statement_metadata(self):
        original = self.load(0)
        self.assertGreater(ProcedureCatalogSnapshot.objects.count(), 4)
        self.assertEqual(self.load(2), original)
        self.connect.assert_called_once()

    def test_missing_cached_page_does_not_interrupt_other_owners(self):
        def one_table(session, owner):
            yield {"objects": [[owner, "T", "TABLE"]]}

        with patch("procedure_map_views.iter_schema_map", one_table):
            list(self.stream(self.owners))
        first = maps._scope_key(self.owners[0], False)
        ProcedureCatalogSnapshot.objects.filter(schema=first + "1").delete()
        events = [row for row, line in self.stream(self.owners)]
        self.assertEqual(events[-1], {"type": "done", "total": 2, "completed": 1, "cached": 1, "partial": True})
        self.assertTrue(any(row["type"] == "warning" and "REPORTS" in row["message"] for row in events))
        self.assertEqual([row["objects"] for row in events if row["type"] == "batch"], [[["STAGING", "T", "TABLE"]]])
        self.connect.assert_called_once()

    def test_temporary_storage_failure_does_not_interrupt_stream(self):
        rows = [{"objects": [["REPORTS", name, "TABLE"]]} for name in ("A", "B", "C")]
        with patch("procedure_map_views._write_page", side_effect=OSError("temporary storage unavailable")), \
                patch("procedure_map_views._PAGE_BYTES", 1), patch("procedure_map_views.iter_schema_map", return_value=rows):
            events = [row for row, line in self.stream(["REPORTS"])]
        self.assertEqual([row["objects"][0][1] for row in events if row["type"] == "batch"], ["A", "B", "C"])
        self.assertEqual(events[-1]["completed"], 1)
        self.assertEqual(sum(row["type"] == "warning" for row in events), 1)
        self.assertFalse(ProcedureCatalogSnapshot.objects.exists())
