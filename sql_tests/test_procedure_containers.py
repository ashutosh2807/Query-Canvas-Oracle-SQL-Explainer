"""Scope Oracle lineage, its snapshots and SQL evidence to the selected PDBs."""

from contextlib import nullcontext
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from etl.oracle import OracleOperationError
from organization.access import issue_assignment
from organization.models import Role, Section


class ContainerMapTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        admin = users.objects.create_superuser("container-admin")
        cls.flow = users.objects.create_user("container-flow")
        cls.query = users.objects.create_user("container-query")
        for user, section in ((cls.flow, Section.FLOW), (cls.query, Section.QUERY)):
            issue_assignment(admin, section=section, role=Role.ADMIN, user=user)

    def setUp(self):
        self.client.force_login(self.flow)
        self.enterContext(patch.dict("os.environ", {
            "ETL_ORACLE_PROFILES": json.dumps({"office": {
                "dsn": "fixture.example.invalid:1521/TEST", "user": "REPORTS", "password_env": "PDB_FIXTURE",
            }}), "PDB_FIXTURE": "fixture-password",
        }))
        self.failures = {}
        self.switches = []
        self.ignore_switch = False
        for module in ("procedure_views", "procedure_map_views", "procedure_evidence_views"):
            self.enterContext(patch(module + "._open_profile", side_effect=self.session))
        self.visible = self.enterContext(patch("procedure_map_views._visible_schemas", return_value={
            "schemas": ["REPORTS", "SYS", "SYSTEM", "SYSTEM_APP"], "system_schemas": ["SYSTEM_APP"],
        }))
        self.scan = self.enterContext(patch("procedure_map_views.iter_schema_map", side_effect=self.pages))

    def session(self, profile, *, probe):
        # Exercise real discovery, switch and confirmation against a disposable
        # fake session. Any other statement, including opening a PDB, fails.
        session = SimpleNamespace(container="CDB$ROOT", connection=MagicMock(), operation=lambda _: nullcontext())
        cursor = session.connection.cursor.return_value.__enter__.return_value

        def execute(sql):
            if "SYS_CONTEXT" in sql:
                cursor.fetchone.return_value = (session.container,)
            elif "CON_ID_TO_CON_NAME" in sql:
                cursor.__iter__.return_value = [("CDB$ROOT",), ("PDB$SEED",), ("SALES",), ("CLOSED",)]
            else:
                self.assertIn(sql, ['ALTER SESSION SET CONTAINER = "SALES"', 'ALTER SESSION SET CONTAINER = "CLOSED"'])
                name = sql.split('"')[1]
                self.switches.append(name)
                if name in self.failures:
                    raise OracleOperationError("Cannot switch.", code=self.failures[name])
                if not self.ignore_switch:
                    session.container = name

        cursor.execute.side_effect = execute
        return nullcontext(session)

    @staticmethod
    def pages(session, owner):
        yield {
            "objects": [[owner, "T", "TABLE"], [owner, "V", "VIEW"], ["SYSTEM_APP", "X", "TABLE"]],
            "edges": [["STAGE", "T", "TABLE", owner, "V", "VIEW", "View input"],
                      ["SYS", "DUAL", "TABLE", owner, "V", "VIEW", "View input"]],
            "statements": [[owner, "LOAD · INSERT (line 1)", {"routine": owner + ".LOAD"}]],
            "definitions": [[owner, "V", "VIEW", session.container]],
        }

    def request(self, containers, **extra):
        return self.client.post(reverse("procedure_map"), {
            "oracle_profile": "office", "containers": containers, **extra,
        }, content_type="application/json")

    def events(self, containers, **extra):
        response = self.request(containers, **extra)
        self.assertEqual(response.status_code, 200)
        rows = [json.loads(line) for line in b"".join(response.streaming_content).splitlines()]
        self.assertEqual(rows[-1]["type"], "done", rows)
        return rows

    def test_discovery_excludes_seed_and_requires_flow_admin(self):
        url = reverse("procedure_containers")
        params = {"oracle_profile": "office"}
        self.assertEqual(Client().get(url, params).status_code, 302)
        self.client.force_login(self.query)
        self.assertEqual(self.client.get(url, params).status_code, 403)
        self.assertEqual(self.request(["SALES"]).status_code, 403)
        self.client.force_login(self.flow)
        response = self.client.get(url, params)
        self.assertEqual(response.json()["current"], "CDB$ROOT")
        self.assertEqual(response.json()["containers"], ["CDB$ROOT", "CLOSED", "SALES"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(self.switches)

    def test_invalid_or_undiscovered_container_never_reaches_alter_session(self):
        for bad in ([], ["PDB$SEED"], "SALES", [1], ["X.Y"], ['X"'], [""]):
            with self.subTest(selection=bad):
                self.assertEqual(self.request(bad).status_code, 400)
        self.assertEqual(self.request(["SALES"], include_system=True).status_code, 400)
        self.assertEqual(self.request(["SALES"], schemas=["REPORTS"]).status_code, 400)
        self.assertTrue(self.events(["UNLISTED"])[-1]["partial"])
        self.assertFalse(self.switches)
        self.visible.assert_not_called()

    def test_same_schema_in_two_containers_has_separate_nodes_edges_and_cached_evidence(self):
        containers = ["CDB$ROOT", "SALES"]
        rows = self.events(containers)
        self.assertEqual(rows[-1]["completed"], 2)
        self.assertEqual(rows[-1]["loaded_containers"], 2)
        self.assertFalse(rows[-1]["partial"])
        self.assertEqual([event["owner"] for event in rows if event["type"] == "schema"],
                         [name + ".REPORTS" for name in containers])
        batches = [event for event in rows if event["type"] == "batch"]
        self.assertEqual(len(batches), 2)
        for name, batch in zip(containers, batches):
            owner = name + ".REPORTS"
            self.assertEqual(batch["objects"], [[owner, "T", "TABLE"], [owner, "V", "VIEW"]])
            self.assertEqual(batch["edges"], [[name + ".STAGE", "T", "TABLE", owner, "V", "VIEW", "View input"]])
            self.assertEqual(batch["statements"][0][0], owner)
            self.assertEqual(batch["statements"][0][2]["routine"], owner + ".LOAD")
            self.assertEqual(batch["definitions"], [[owner, "V", "VIEW", name]])
        self.scan.reset_mock()
        replay = self.events(containers)
        self.assertEqual(replay[-1]["cached"], 2)
        self.assertEqual([e for e in replay if e["type"] == "batch"], batches)
        self.scan.assert_not_called()
        self.assertEqual(self.events(["SALES"], refresh_catalog=True)[-1]["cached"], 0)
        self.scan.assert_called_once()

    def test_closed_pdb_never_replays_old_cache_or_blocks_the_next_container(self):
        self.events(["CLOSED"])
        self.failures["CLOSED"] = "ORA-65024"
        rows = self.events(["CLOSED", "SALES"])
        self.assertTrue(rows[-1]["partial"])
        self.assertEqual(rows[-1]["containers"], 2)
        self.assertEqual(rows[-1]["loaded_containers"], 1)
        self.assertEqual(rows[-1]["closed"], ["CLOSED"])
        self.assertEqual(rows[-1]["completed"], 1)
        warning, = [event["message"] for event in rows if event["type"] == "warning"]
        self.assertIn("CLOSED", warning)
        self.assertIn("ORA-65024", warning)
        self.assertEqual([e["objects"][0][0] for e in rows if e["type"] == "batch"], ["SALES.REPORTS"])

    def test_switch_must_be_confirmed_before_loading_a_schema(self):
        self.ignore_switch = True
        rows = self.events(["SALES"])
        self.assertTrue(rows[-1]["partial"])
        self.assertEqual(rows[-1]["loaded_containers"], 0)
        self.visible.assert_not_called()
        self.scan.assert_not_called()

    @patch("procedure_evidence_views._read")
    def test_evidence_uses_selected_container_and_does_not_fall_back_to_the_root(self, read):
        source = "SELECT id FROM sales_data"
        read.return_value = source
        payload = {"oracle_profile": "office", "container": "SALES", "owner": "REPORTS", "kind": "VIEW",
                   "name": "V", "digest": sha256(source.encode()).hexdigest()}
        endpoint = reverse("procedure_evidence")
        response = self.client.post(endpoint, payload, content_type="application/json")
        self.assertEqual(response.json()["text"], source)
        self.assertEqual(read.call_args.args[0].container, "SALES")
        self.assertEqual(read.call_args.args[1:], ("REPORTS", "V", "VIEW"))
        self.failures["SALES"] = "ORA-01031"
        response = self.client.post(endpoint, payload, content_type="application/json")
        self.assertEqual(response.status_code, 502)
        self.assertIn("ORA-01031", response.json()["error"])
        read.assert_called_once()
