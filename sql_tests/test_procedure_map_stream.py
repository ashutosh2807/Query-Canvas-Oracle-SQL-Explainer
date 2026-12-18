"""Transport, caching and cancellation checks for the full database graph."""

import json
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from etl.models import ProcedureCatalogSnapshot
from etl.oracle import OracleOperationError
from oracle_procedure_map import map_routines, parse_map_unit
from organization.access import issue_assignment
from organization.models import Role, Section


class MapStreamTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.admin = users.objects.create_superuser("db-map-admin")
        cls.flow = users.objects.create_user("db-map-flow")
        cls.query = users.objects.create_user("db-map-query")
        for user, section in ((cls.flow, Section.FLOW), (cls.query, Section.QUERY)):
            issue_assignment(cls.admin, section=section, role=Role.ADMIN, user=user)

    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "ETL_ORACLE_PROFILES": json.dumps({"office": {
                "dsn": "fixture.example.invalid:1521/TEST", "user": "REPORTS", "password_env": "MAP_FIXTURE",
            }}), "MAP_FIXTURE": "fixture-password",
        }))
        self.client.force_login(self.flow)
        self.endpoint = reverse("procedure_map")
        self.owners = ["REPORTS", "Ops.West", *[f"OWNER{x}" for x in range(12)]]
        self.open = self.enterContext(patch("procedure_map_views._open_profile"))
        self.visible = self.enterContext(patch("procedure_map_views._visible_schemas",
                                              return_value={"schemas": self.owners}))
        self.scan = self.enterContext(patch("procedure_map_views.iter_schema_map"))
        self.scan.side_effect = lambda session, owner: iter([{"objects": [[owner, "TOTALS", "TABLE"]]}])

    def request(self, owners, **extra):
        return self.client.post(self.endpoint, {"oracle_profile": "office", "schemas": owners, **extra},
                                content_type="application/json")

    def events(self, owners, **extra):
        response = self.request(owners, **extra)
        self.assertEqual(response.status_code, 200)
        return [json.loads(line) for line in b"".join(response.streaming_content).splitlines()]

    @patch("procedure_evidence_views._open_profile")
    def test_evidence_is_scoped_to_the_exact_statement_and_rejects_changed_source(self, connection):
        endpoint = reverse("procedure_evidence")
        source = ("PROCEDURE loader(p NUMBER) AS BEGIN IF p = 1 THEN INSERT INTO output(id) "
                  "SELECT id FROM input; ELSE INSERT INTO output(id) SELECT id FROM input; END IF; END;")
        _, _, statements = next(map_routines(parse_map_unit(source, "PROCEDURE"), source))
        self.assertNotEqual(statements[0][1], statements[1][1])
        request = {"owner": "REPORTS", "oracle_profile": "office", "kind": "PROCEDURE", "name": "LOADER",
                   "line": 1, "digest": statements[1][1]}
        self.client.force_login(self.query)
        self.assertEqual(self.client.post(endpoint, request, content_type="application/json").status_code, 403)
        self.client.force_login(self.flow)
        invalid = {**request, "kind": "INVALID"}
        self.assertEqual(self.client.post(endpoint, invalid, content_type="application/json").status_code, 400)
        connection.assert_not_called()
        session = connection.return_value.__enter__.return_value
        session.profile.call_timeout_ms = 5000
        cursor = session.connection.cursor.return_value.__enter__.return_value
        cursor.__iter__.return_value = [("LOADER", "PROCEDURE", 1, source)]
        response = self.client.post(endpoint, request, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        result = response.json()
        self.assertEqual(result["controls"][-1]["kind"], "ELSE")
        self.assertEqual(result["write_details"][0]["assignments"][0]["column"], "ID")
        self.assertNotIn("PROCEDURE", result["text"])
        sql, binds = cursor.execute.call_args.args
        self.assertIn("FROM SYS.ALL_SOURCE", sql)
        self.assertEqual(binds, {"unit": "LOADER", "owner": "REPORTS", "kind": "PROCEDURE"})
        cursor.__iter__.return_value = [("LOADER", "PROCEDURE", 1, source.replace("p = 1", "p = 2"))]
        self.assertEqual(self.client.post(endpoint, request, content_type="application/json").status_code, 409)

    def test_access_validation_and_csrf_precede_oracle_access(self):
        self.assertEqual(Client().get(self.endpoint).status_code, 302)
        self.client.force_login(self.query)
        self.assertEqual(self.request(self.owners).status_code, 403)
        self.client.force_login(self.admin)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.admin)
        self.assertEqual(strict.post(self.endpoint, {}, content_type="application/json").status_code, 403)
        self.assertEqual(self.client.get(self.endpoint).status_code, 405)
        self.assertEqual(self.client.post(self.endpoint, {}).status_code, 415)
        self.assertEqual(self.client.post(self.endpoint, "{", content_type="application/json").status_code, 400)
        for bad in ([], ["PUBLIC"], None, [None], [""]):
            self.assertEqual(self.request(bad).status_code, 400)
        self.assertEqual(self.request(self.owners, oracle_profile="absent").status_code, 400)
        self.assertEqual(self.request(self.owners, refresh_catalog="yes").status_code, 400)
        self.assertEqual(self.request(self.owners, include_system="yes").status_code, 400)
        self.open.assert_not_called()

    def test_stream_starts_before_oracle_and_reuses_one_session_for_all_schemas(self):
        response = self.request(self.owners + self.owners[:1])
        self.assertTrue(response.streaming)
        self.assertIn("application/x-ndjson", response["Content-Type"])
        self.assertIn("no-store", response["Cache-Control"])
        iterator = iter(response.streaming_content)
        self.assertEqual(json.loads(next(iterator)), {"type": "start", "total": len(self.owners)})
        self.open.assert_not_called()
        connection = self.open.return_value.__enter__.return_value
        events = [json.loads(line) for line in iterator]
        self.open.assert_called_once()
        self.visible.assert_called_once_with(connection)
        self.assertEqual([call.args for call in self.scan.call_args_list], [(connection, o) for o in self.owners])
        self.assertEqual([e["owner"] for e in events if e["type"] == "schema"], self.owners)
        self.assertEqual(events[-1], {"type": "done", "total": 14, "completed": 14, "cached": 0, "partial": False})
        self.open.return_value.__exit__.assert_called_once()

    def test_asgi_stream_also_starts_before_oracle_and_can_be_cancelled(self):
        self.async_client.cookies = self.client.cookies

        async def run():
            response = await self.async_client.post(self.endpoint, {
                "oracle_profile": "office", "schemas": self.owners,
            }, content_type="application/json")
            self.assertTrue(response.is_async)
            iterator = response.streaming_content
            self.assertEqual(json.loads(await anext(iterator))["type"], "start")
            self.open.assert_not_called()
            async for line in iterator:
                if json.loads(line)["type"] == "batch":
                    break
            await iterator.aclose()

        async_to_sync(run)()
        self.assertEqual(self.scan.call_count, 1)
        self.open.return_value.__exit__.assert_called_once()
        self.assertFalse(ProcedureCatalogSnapshot.objects.exists())

    def test_cache_replays_large_owner_in_pages_without_oracle_and_reuses_subsets(self):
        batches = [{"objects": [["Ops.West", f"T{i}", "TABLE"]]} for i in range(32)]
        self.scan.side_effect = lambda session, owner: iter(batches)
        with patch("procedure_map_views._PAGE_BYTES", 100):
            first = self.events(["Ops.West"])
        self.assertGreater(ProcedureCatalogSnapshot.objects.count(), 1)
        self.assertTrue(all(key.startswith("#map-") for key in
                            ProcedureCatalogSnapshot.objects.values_list("schema", flat=True)))
        self.open.reset_mock()
        replay = self.events(["Ops.West"])
        self.assertEqual(replay[2:-1], first[2:-1])
        self.assertTrue(replay[1]["cached"])
        self.assertEqual(replay[-1]["cached"], 1)
        self.open.assert_not_called()
        self.scan.reset_mock()
        mixed = self.events(["Ops.West", "REPORTS"])
        self.assertEqual(mixed[-1]["cached"], 1)
        self.assertEqual(self.scan.call_count, 1)
        self.assertEqual(self.scan.call_args.args[1], "REPORTS")

    def test_cache_is_private_and_invalidated_by_new_credentials(self):
        self.events(["REPORTS"])
        self.client.force_login(self.admin)
        self.assertEqual(self.events(["REPORTS"])[-1]["cached"], 0)
        with patch.dict("os.environ", {"MAP_FIXTURE": "new-fixture-password"}):
            self.assertEqual(self.events(["REPORTS"])[-1]["cached"], 0)
        self.assertEqual(self.scan.call_count, 3)

    def test_changed_credentials_during_scan_cannot_publish_outdated_snapshot(self):
        response = self.request(["REPORTS"])
        iterator = iter(response.streaming_content)
        while json.loads(next(iterator))["type"] != "batch":
            pass
        with patch.dict("os.environ", {"MAP_FIXTURE": "new-fixture-password"}):
            self.assertEqual(json.loads(next(iterator))["type"], "error")
        response.close()
        self.assertFalse(ProcedureCatalogSnapshot.objects.exists())

    def test_partial_refresh_never_splices_stale_batches_or_replaces_a_complete_map(self):
        original = self.events(["REPORTS"])
        self.scan.side_effect = lambda session, owner: iter([{
            "objects": [[owner, "NEW", "TABLE"]], "warnings": ["Incomplete lookup."], "partial": True,
        }])
        refresh = self.events(["REPORTS"], refresh_catalog=True)
        self.assertTrue(refresh[-1]["partial"])
        self.assertIn("NEW", str(refresh))
        self.assertNotIn("TOTALS", str(refresh))
        self.assertEqual(self.events(["REPORTS"])[2:-1], original[2:-1])

    def test_unavailable_and_failed_owners_do_not_hide_the_other_schemas(self):
        self.scan.side_effect = [OracleOperationError("Read failed."), iter([{"edges": [
            ["Ops.West", "BASE", "TABLE", "Ops.West", "OUT", "VIEW", "Oracle dependency"],
        ]}])]
        events = self.events(["HIDDEN", "REPORTS", "Ops.West"])
        self.assertEqual(self.scan.call_count, 2)
        self.assertEqual(len([e for e in events if e["type"] == "warning"]), 2)
        self.assertEqual(events[-1]["completed"], 1)
        self.assertTrue(events[-1]["partial"])

    def test_discovery_failure_ends_the_stream_and_closes_the_connection(self):
        self.visible.side_effect = OracleOperationError("Schema list unavailable.")
        events = self.events(["REPORTS"])
        self.assertEqual(events[-1], {"type": "error", "message": "Schema list unavailable."})
        self.scan.assert_not_called()
        self.open.return_value.__exit__.assert_called_once()

    def test_system_dependency_hidden_even_when_owner_is_absent_from_picker(self):
        self.scan.side_effect = lambda session, owner: iter([{
            "edges": [["SYS", "DUAL", "TABLE", owner, "STEP", "STATEMENT", "Reads"]]
        }])
        self.assertNotIn("DUAL", str(self.events(["REPORTS"])))
        self.assertEqual(self.scan.call_args.args[0]._map_excluded_owners, {"SYS", "SYSTEM"})

    def test_application_map_omits_system_edges_and_never_replays_full_cache(self):
        self.visible.return_value = {"schemas": ["REPORTS", "SYS"], "system_schemas": ["SYS"]}
        batch = {
            "objects": [["REPORTS", "V", "VIEW"], ["SYS", "DUAL", "TABLE"]],
            "edges": [
                ["SYS", "DUAL", "TABLE", "REPORTS", "V", "VIEW", "Oracle dependency"],
                ["REPORTS", "V", "VIEW", "SYS", "OUT", "VIEW", "Oracle dependency"],
                ["REPORTS", "V", "VIEW", "PUBLIC", "ALIAS", "SYNONYM", "Synonym target"],
            ],
        }
        self.scan.side_effect = lambda session, owner: iter([batch])
        full = self.events(["REPORTS", "SYS"], include_system=True)
        self.assertIn("DUAL", str(full))
        self.scan.reset_mock()
        app = self.events(["SYS", "REPORTS"])
        self.assertEqual(self.scan.call_count, 1)
        self.assertEqual(self.scan.call_args.args[1], "REPORTS")
        self.assertNotIn("DUAL", str(app))
        self.assertNotIn("OUT", str(app))
        self.assertIn("ALIAS", str(app))
        self.open.reset_mock()
        self.assertNotIn("DUAL", str(self.events(["REPORTS"])))
        self.assertIn("DUAL", str(self.events(["REPORTS"], include_system=True)))
        self.open.assert_not_called()

    def test_closing_a_stream_releases_oracle_and_does_not_publish_unfinished_data(self):
        response = self.request(["REPORTS", "Ops.West"])
        iterator = iter(response.streaming_content)
        while json.loads(next(iterator))["type"] != "batch":
            pass
        response.close()
        self.assertEqual(self.scan.call_count, 1)
        self.open.return_value.__exit__.assert_called_once()
        self.assertFalse(ProcedureCatalogSnapshot.objects.exists())
