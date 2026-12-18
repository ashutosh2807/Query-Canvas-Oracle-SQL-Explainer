from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest import TestCase
from uuid import uuid4

from .definition import FlowDefinitionError, prepare_inputs, prepare_sql, serialize_value, validate_definition
from .engine import FlowExecutionError, execute_flow


def block(kind, step_id, **fields):
    return {"id": step_id, "kind": kind, "title": step_id, **fields}


class FakeOracle:
    def __init__(self):
        self.calls = []

    def execute_sql(self, sql, binds, *, fetch_scalar=False, bind_types=None):
        self.calls.append((sql, binds, bind_types))
        if fetch_scalar:
            return Decimal("123.1234567890123456789")
        return 2

    def call_function(self, name, args, return_type, *, arg_types=None):
        self.calls.append((name, args, return_type, arg_types))
        return BytesIO(b"spreadsheet").getvalue()

    def call_procedure(self, name, args, out_type, *, arg_types=None):
        self.calls.append((name, args, out_type, arg_types))
        return 7

    def commit(self):
        self.calls.append("commit")


class DefinitionTests(TestCase):
    def test_named_binds_ignore_literals_quoted_identifiers_and_comments(self):
        sql = "SELECT q'[a' ; :ignored]' AS \"x:y\", :DATE_BIND FROM dual -- :no\n; -- end"
        executable, binds = prepare_sql(sql, "select")
        self.assertFalse(executable.endswith(";"))
        self.assertEqual(binds, ("DATE_BIND",))
        self.assertIn("q'[a' ; :ignored]'", executable)

    def test_oracle_with_partition_and_multi_table_insert(self):
        select = "WITH x AS (SELECT :d d FROM dual) SELECT * FROM t PARTITION BY (id) RIGHT OUTER JOIN x ON (x.d = t.d)"
        insert = "INSERT ALL INTO t(d) VALUES (d) INTO t2(d) VALUES(d) SELECT :d d FROM dual"
        self.assertEqual(prepare_sql(select, "select"), (select, ("d",)))
        self.assertEqual(prepare_sql(insert, "insert"), (insert, ("d",)))

    def test_statement_mismatch_and_multiple_statements_are_rejected(self):
        for sql in (
            "DROP TABLE t", "SELECT 1 FROM dual; DELETE FROM t", "SELECT * FROM t FOR UPDATE",
            "SELECT 'bad", "SELECT q'[wrong separator}' FROM dual",
        ):
            with self.subTest(sql=sql), self.assertRaises(FlowDefinitionError):
                prepare_sql(sql, "select")

    def test_invalid_structure_rejected_with_location(self):
        with self.assertRaisesRegex(FlowDefinitionError, "duplicate"):
            validate_definition({"steps": [block("note", "id"), block("note", "id")]})
        with self.assertRaisesRegex(FlowDefinitionError, "operator"):
            validate_definition({"steps": [block("decision", "bad", condition={"variable": "v", "operator": "eval"})]})

    def test_inputs_are_typed_and_defaults_are_only_used_when_omitted(self):
        definition = {"parameters": [
            {"name": ":P_REPDT", "type": "date", "mode": "in"},
            {"name": "RATE", "type": "number", "mode": "inout", "default": "0.007"},
            {"name": "EXTRA", "type": "text", "mode": "in", "nullable": True},
            {"name": "ROWS_OUT", "type": "number", "mode": "out"},
        ], "steps": []}
        inputs = prepare_inputs(definition, {":p_repdt": "2026-11-24"})
        self.assertEqual(inputs, {"p_repdt": date(2026, 11, 24), "rate": Decimal("0.007"), "extra": None})
        for invalid in ({}, {"p_repdt": "24-Nov-26"}, {"P_REPDT": "2026-11-24", "rate": "5e999999999"}, {"p_repdt": "2026-11-24", "rows_out": 5}):
            with self.subTest(invalid=invalid), self.assertRaises(FlowDefinitionError):
                prepare_inputs(definition, invalid)

    def test_serialized_numbers_remain_exact_in_browser_json(self):
        self.assertEqual(serialize_value({"count": 9007199254740993, "amount": Decimal("0.1")}),
                         {"count": "9007199254740993", "amount": "0.1"})


class EngineTests(TestCase):
    def run_flow(self, steps, *, parameters=(), inputs=None, run_subflow=None):
        db = FakeOracle()
        events = []
        artifacts = []

        def store_blob(data, filename):
            artifacts.append((data, filename))
            return {"artifact_id": "sheet"}

        outputs = execute_flow(
            {"steps": steps, "parameters": list(parameters)},
            inputs or {}, db,
            on_step=lambda *event: events.append(event), run_subflow=run_subflow,
            store_blob=store_blob,
        )
        return outputs, db, events, artifacts

    def test_scoped_types_row_counts_nested_loops_and_branches(self):
        outputs, db, events, _ = self.run_flow([
            block("insert", "Load", sql="INSERT INTO t(d) VALUES (:day);", binds={"day": "p_repdt"}, output="p_result"),
            block("decision", "Branch", condition={"variable": "_row_count", "operator": "gte", "value": 2}, then=[
                block("loop", "Repeat", repeat="p_result", body=[
                    block("update", "Update", sql="UPDATE t SET x = :_loop_index WHERE d = :p_repdt"),
                ]),
            ], **{"else": [block("note", "Skipped")]}),
        ], parameters=[
            {"name": "p_repdt", "type": "date", "mode": "in"},
            {"name": "p_result", "type": "number", "mode": "out"},
        ], inputs={"P_REPDT": "2026-11-24"})
        self.assertEqual(outputs, {"p_result": 2})
        self.assertEqual(db.calls[0], ("INSERT INTO t(d) VALUES (:day)", {"day": date(2026, 11, 24)}, {"day": "date"}))
        self.assertEqual([call[1]["_loop_index"] for call in db.calls[1:]], [1, 2])
        self.assertIn(("Branch/else/Skipped", "skipped"), [(event[0], event[2]) for event in events])
        self.assertIn(("Branch/then/Repeat/2/Update", "succeeded"), [(event[0], event[2]) for event in events])

    def test_function_blob_and_procedure_out_number(self):
        out, db, _, artifacts = self.run_flow([
            block("call_function", "Sheet", target="OWNER.AS_XLSX.GET_REPORT", args=["p_repdt"],
                  return_type="blob", output="spreadsheet", filename="daily.xlsx"),
            block("call_procedure", "Count", target="OWNER.PACKAGE.ADD_ROWS", args=["p_repdt"],
                  return_type="number", output="p_result", autocommit=True),
        ], parameters=[
            {"name": "p_repdt", "type": "date", "mode": "in"},
            {"name": "spreadsheet", "type": "blob", "mode": "out"},
            {"name": "p_result", "type": "number", "mode": "out"},
        ], inputs={"p_repdt": "2026-11-24"})
        self.assertEqual(out, {"spreadsheet": {"artifact_id": "sheet"}, "p_result": 7})
        self.assertEqual(artifacts, [(b"spreadsheet", "daily.xlsx")])
        self.assertEqual(db.calls[-1], "commit")

    def test_select_serializes_exact_decimal_and_subflows_require_commit(self):
        child = str(uuid4())
        steps = [
            block("select", "Rate", sql="SELECT rate FROM t", output="rate", return_type="number"),
            block("delete", "Prune", sql="DELETE FROM t WHERE rate = :rate"),
            block("subflow", "Child", flow=child, parameters={"x": "rate"}, outputs={"out": "rate"}),
        ]
        parameters = [{"name": "rate", "type": "number", "mode": "out"}]
        with self.assertRaisesRegex(FlowExecutionError, "Commit"):
            self.run_flow(steps, parameters=parameters, run_subflow=lambda *args: self.fail("subflow started"))

        def run_subflow(flow_id, values):
            self.assertEqual(flow_id, child)
            self.assertEqual(values, {"x": Decimal("123.1234567890123456789")})
            class ChildOutputs(dict):
                receipt = {"id": "child-run", "reused": True}

            return ChildOutputs(out="0.000001")

        steps.insert(2, block("commit", "Commit"))
        out, _, events, _ = self.run_flow(steps, parameters=parameters, run_subflow=run_subflow)
        self.assertEqual(out, {"rate": "0.000001"})
        self.assertEqual(events[-1][3], {"child_run": {"id": "child-run", "reused": True}})

    def test_select_without_output_and_unexpected_errors_have_safe_trace_details(self):
        out, db, _, _ = self.run_flow([block("select", "Read", sql="SELECT 1 FROM dual")])
        self.assertEqual(out, {})
        self.assertEqual(len(db.calls), 1)

        class BrokenOracle(FakeOracle):
            def commit(self):
                raise ValueError("private database connection detail")

        events = []
        with self.assertRaises(ValueError):
            execute_flow(
                {"steps": [block("commit", "Commit")]}, {}, BrokenOracle(),
                on_step=lambda *event: events.append(event),
            )
        self.assertEqual(events[-1][2], "failed")
        self.assertNotIn("private", events[-1][3]["error"])
