from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import operator

from .definition import (
    DML_KINDS,
    MAX_LOOP_REPEATS,
    ROUTINE_KINDS,
    SQL_KINDS,
    FlowDefinitionError,
    coerce_value,
    prepare_inputs,
    prepare_sql,
    serialize_value,
    validate_definition,
)
from .oracle import OracleConfigurationError, OracleOperationError


MAX_EXECUTED_STEPS = 10_000
MAX_BLOB_BYTES = 32 * 1024 * 1024
_COMPARISONS = {
    "eq": operator.eq,
    "ne": operator.ne,
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}


class FlowExecutionError(RuntimeError):
    """Execution stops because a step's runtime values cannot be used."""


class ZeroRowsError(FlowExecutionError):
    pass


def execute_flow(definition, inputs, db, *, on_step, run_subflow=None, store_blob=None):
    """Run a published flow in the worker's Oracle session.

    The worker owns the final commit and rollback. The engine commits at
    explicit checkpoints and after write/routine steps which request it.
    """
    definition = validate_definition(definition)
    inputs = prepare_inputs(definition, inputs)
    context = _Execution(definition, inputs, db, on_step, run_subflow, store_blob)
    context.execute_steps(definition["steps"])
    return context.outputs()


class _Execution:
    def __init__(self, definition, inputs, db, on_step, run_subflow, store_blob):
        self.values = {"_row_count": 0, "_loop_index": 0}
        self.definitions = {item["name"]: item for item in definition["parameters"]}
        self.types = {"_row_count": "number", "_loop_index": "number"}
        self.types.update({name: item["type"] for name, item in self.definitions.items()})
        self.values.update({name: None for name in self.definitions})
        self.values.update(inputs)
        self.artifacts = {}
        self.db = db
        self.on_step = on_step
        self.run_subflow = run_subflow
        self.store_blob = store_blob
        self.pending_write = False
        self.step_count = 0

    def outputs(self):
        return {
            name: self.artifacts[name] if name in self.artifacts else serialize_value(self.values[name])
            for name, parameter in self.definitions.items()
            if parameter["mode"] in {"out", "inout"}
        }

    def read(self, name):
        if name not in self.values:
            raise FlowExecutionError(f"Variable {name!r} has no value. Connect it to an input or an earlier step.")
        return self.values[name]

    def assign(self, name, value, value_type=None, filename=None):
        artifact = None
        if value_type is None and name:
            value_type = self.types.get(name)
        if value_type is None:
            value_type = _infer_type(value)
        if value_type == "blob" and value is not None:
            value = _read_blob(value)
            if self.store_blob is None:
                raise FlowExecutionError("The worker does not have an artifact store.")
            artifact = self.store_blob(value, filename or f"{name or 'result'}.bin")
        if name:
            self.artifacts.pop(name, None)
            target_type = self.types.get(name) or value_type
            self.values[name] = coerce_value(value, target_type, name) if target_type else value
            if target_type is not None:
                self.types[name] = target_type
            if artifact is not None:
                self.artifacts[name] = artifact
        return artifact

    def execute_steps(self, steps, prefix=""):
        for step in steps:
            path = f"{prefix}{step['id']}"
            self.count_step()
            if step["kind"] == "note":
                self.on_step(path, step, "skipped", {"reason": "Diagram note"})
                continue

            self.on_step(path, step, "running", {})
            try:
                detail = self.execute_step(step, path)
            except Exception as exc:
                if isinstance(exc, (FlowExecutionError, FlowDefinitionError, OracleConfigurationError, OracleOperationError)):
                    message = str(exc)[:600]
                else:
                    message = "The worker could not complete this step."
                detail = {"error": message}
                if isinstance(exc, ZeroRowsError):
                    detail["row_count"] = 0
                self.on_step(path, step, "failed", detail)
                raise
            self.on_step(path, step, "succeeded", detail)

    def execute_step(self, step, path):
        kind = step["kind"]
        if kind in SQL_KINDS:
            detail = self.execute_sql(step)
        elif kind in ROUTINE_KINDS:
            detail = self.execute_routine(step)
        elif kind == "decision":
            branch = "then" if self.matches(step["condition"]) else "else"
            alternate = "else" if branch == "then" else "then"
            self.skip_steps(step[alternate], f"{path}/{alternate}/", "Branch not selected")
            self.execute_steps(step[branch], f"{path}/{branch}/")
            detail = {"branch": branch}
        elif kind == "loop":
            count = self.repeat(step["repeat"])
            previous_index = self.values["_loop_index"]
            try:
                for iteration in range(1, count + 1):
                    self.values["_loop_index"] = iteration
                    self.execute_steps(step["body"], f"{path}/{iteration}/")
                if count == 0:
                    self.skip_steps(step["body"], f"{path}/0/", "No iterations")
            finally:
                self.values["_loop_index"] = previous_index
            detail = {"iterations": count}
        elif kind == "subflow":
            detail = self.execute_subflow(step)
        else:
            detail = {}
        if kind == "commit" or step.get("autocommit", False):
            self.db.commit()
            self.pending_write = False
            detail["commit"] = True
        return detail

    def execute_sql(self, step):
        kind = step["kind"]
        sql, names = prepare_sql(step.get("sql"), kind)
        mappings = step["binds"]
        extra = mappings.keys() - {name.lower() for name in names}
        if extra:
            raise FlowExecutionError(f"The SQL does not use these mapped binds: {', '.join(sorted(extra))}.")
        sources = {name: mappings.get(name.lower(), name.lower()) for name in names}
        value = self.db.execute_sql(
            sql,
            {bind: self.read(source) for bind, source in sources.items()},
            fetch_scalar=kind == "select" and bool(step.get("output") or step.get("return_type")),
            bind_types={
                bind: self.types[source] for bind, source in sources.items()
                if source in self.types
            },
        )
        if kind in DML_KINDS:
            self.values["_row_count"] = value
            if value == 0 and step.get("require_rows"):
                raise ZeroRowsError(f"{step['title']} affected 0 rows. Check the source data and filter values.")
            self.pending_write = True
            if step.get("output"):
                self.assign(step["output"], value, "number")
            return {"row_count": value}
        if step.get("output") or step.get("return_type") == "blob":
            artifact = self.assign(
                step.get("output"), value, step.get("return_type"), step.get("filename"),
            )
            return {"artifact": artifact} if artifact is not None else {}
        return {}

    def execute_routine(self, step):
        values = [self.read(name) for name in step["args"]]
        arg_types = [self.types.get(name) for name in step["args"]]
        result_type = step.get("return_type") or None
        self.pending_write = True
        if step["kind"] == "call_function":
            returned = self.db.call_function(step["target"], values, result_type, arg_types=arg_types)
        else:
            returned = self.db.call_procedure(step["target"], values, result_type, arg_types=arg_types)
        if step.get("output") or result_type == "blob":
            artifact = self.assign(step.get("output"), returned, result_type, step.get("filename"))
            return {"artifact": artifact} if artifact is not None else {}
        return {}

    def execute_subflow(self, step):
        if self.pending_write:
            raise FlowExecutionError("Add a Commit before calling this subflow so it can see parent changes.")
        if self.run_subflow is None:
            raise FlowExecutionError("The worker does not have a subflow runner.")
        inputs = {child: self.read(parent) for child, parent in step["parameters"].items()}
        result = self.run_subflow(step["flow"], inputs)
        outputs = dict(step["outputs"])
        if step.get("output"):
            outputs[step["result"]] = step["output"]
        for child, parent in outputs.items():
            if child not in result:
                raise FlowExecutionError(f"Subflow did not return output {child!r}.")
            value = result[child]
            if isinstance(value, dict):
                # A child artifact is already persisted in that child's run.
                # Keep its reference without reading or duplicating the BLOB.
                self.artifacts[parent] = value
                self.values[parent] = None
            else:
                self.assign(parent, value)
        receipt = getattr(result, "receipt", None)
        return {"child_run": receipt} if receipt is not None else {}

    def matches(self, condition):
        name = condition["variable"]
        value = self.read(name)
        operation = condition["operator"]
        if operation == "is_null":
            return value is None
        if operation == "not_null":
            return value is not None
        if operation == "truthy":
            return bool(value)
        if condition.get("right_variable"):
            comparison = self.read(condition["right_variable"])
        else:
            comparison = condition["value"]
            value_type = self.types.get(name)
            if value_type and comparison is not None:
                comparison = coerce_value(comparison, value_type, "Decision comparison")
        if (value is None or comparison is None) and operation not in {"eq", "ne"}:
            return False
        try:
            return _COMPARISONS[operation](value, comparison)
        except TypeError as exc:
            raise FlowExecutionError(f"Cannot compare values of different types in {name!r}.") from exc

    def repeat(self, count):
        if isinstance(count, str):
            count = self.read(count)
        if isinstance(count, Decimal) and count.is_finite() and count == count.to_integral_value():
            count = int(count)
        if type(count) is not int or not 0 <= count <= MAX_LOOP_REPEATS:
            raise FlowExecutionError(f"Repeat count must be a whole number from 0 to {MAX_LOOP_REPEATS}.")
        return count

    def skip_steps(self, steps, prefix, reason):
        for step in steps:
            path = f"{prefix}{step['id']}"
            self.count_step()
            self.on_step(path, step, "skipped", {"reason": reason})
            if step["kind"] == "loop":
                self.skip_steps(step["body"], f"{path}/0/", reason)
            if step["kind"] == "decision":
                for branch in ("then", "else"):
                    self.skip_steps(step[branch], f"{path}/{branch}/", reason)

    def count_step(self):
        self.step_count += 1
        if self.step_count > MAX_EXECUTED_STEPS:
            raise FlowExecutionError(f"A run can record up to {MAX_EXECUTED_STEPS:,} executed or skipped steps.")


def _infer_type(value):
    if type(value) is bool:
        return "boolean"
    if type(value) in (int, Decimal, float):
        return "number"
    if isinstance(value, datetime):
        return "timestamp"
    if isinstance(value, date):
        return "date"
    if isinstance(value, str):
        return "text"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "blob"
    return None


def _read_blob(value):
    if hasattr(value, "size") and hasattr(value, "read"):
        size = value.size()
        if size > MAX_BLOB_BYTES:
            raise FlowExecutionError("BLOB output exceeds the 32 MiB artifact limit.")
        value = value.read()
    try:
        data = coerce_value(value, "blob", "BLOB output")
    except FlowDefinitionError as exc:
        raise FlowExecutionError(str(exc)) from exc
    if len(data) > MAX_BLOB_BYTES:
        raise FlowExecutionError("BLOB output exceeds the 32 MiB artifact limit.")
    return data
