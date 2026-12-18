from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import math
import re
from uuid import UUID


VALUE_TYPES = frozenset({"date", "timestamp", "number", "text", "boolean", "blob"})
SQL_KINDS = frozenset({"select", "insert", "update", "delete", "merge"})
DML_KINDS = SQL_KINDS - {"select"}
ROUTINE_KINDS = frozenset({"call_function", "call_procedure"})
STEP_KINDS = SQL_KINDS | ROUTINE_KINDS | {
    "decision", "loop", "subflow", "commit", "note",
}
CONDITION_OPERATORS = frozenset({
    "eq", "ne", "gt", "gte", "lt", "lte", "is_null", "not_null", "truthy",
})
UNARY_OPERATORS = frozenset({"is_null", "not_null", "truthy"})
RESERVED_VARIABLES = frozenset({"_row_count", "_loop_index"})
MAX_LOOP_REPEATS = 1_000
MAX_SQL_LENGTH = 512 * 1024
MAX_STEPS = 300
MAX_NESTING = 10
MAX_JSON_SAFE_INTEGER = (1 << 53) - 1

_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$#]{0,127}")
_STEP_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
_ROUTINE = re.compile(r"[A-Za-z][A-Za-z0-9_$#]{0,127}(?:\.[A-Za-z][A-Za-z0-9_$#]{0,127}){1,2}")
_CLOSING_DELIMITERS = {"[": "]", "{": "}", "(": ")", "<": ">"}
_SQL_TOKENS = re.compile(
    r"""
    (?P<space>\s+)
    |(?P<line>--[^\r\n]*)
    |(?P<block>/\*.*?\*/)
    |(?P<alternate>n?q'(?P<delimiter>[^'\s]))
    |(?P<literal>'(?:''|[^'])*')
    |(?P<identifier>"(?:""|[^"])*")
    |(?P<bind>:[A-Za-z_][A-Za-z0-9_$#]*)
    |(?P<word>[A-Za-z_][A-Za-z0-9_$#]*)
    |(?P<symbol>.)
    """,
    re.VERBOSE | re.DOTALL | re.IGNORECASE,
)


class FlowDefinitionError(ValueError):
    """A workflow cannot be published or started with the supplied values."""


def prepare_sql(sql, kind):
    """Check statement boundaries and return executable Oracle SQL and named binds.

    Oracle parses the statements at execution. The lightweight lexical check accepts
    Oracle-specific syntax without round-tripping it through an analysis dialect.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise FlowDefinitionError("Enter SQL for this step.")
    if len(sql) > MAX_SQL_LENGTH:
        raise FlowDefinitionError("SQL for one step cannot exceed 512 KiB of characters.")
    return _prepare_sql(sql, kind)


@lru_cache(maxsize=16)
def _prepare_sql(sql, kind):
    binds = {}
    first_word = None
    statement_kind = None
    previous_word = None
    depth = 0
    end = len(sql)
    ended = False

    cursor = 0
    while cursor < len(sql):
        token = _SQL_TOKENS.match(sql, cursor)
        cursor = token.end()
        token_kind = token.lastgroup
        value = token.group()
        if token_kind in {"space", "line", "block"}:
            continue
        if ended:
            raise FlowDefinitionError("Use one SQL statement per step.")
        if first_word is None and token_kind != "word":
            raise FlowDefinitionError("SQL must start with a statement keyword.")
        if token_kind == "word":
            word = value.lower()
            if first_word is None:
                first_word = word
                if word != "with":
                    statement_kind = word
            elif first_word == "with" and statement_kind is None and depth == 0:
                if word in {"function", "procedure"}:
                    raise FlowDefinitionError("Use a routine step for PL/SQL.")
                if word in SQL_KINDS:
                    statement_kind = word
            if depth == 0 and statement_kind == "select":
                if word == "into" or (previous_word == "for" and word == "update"):
                    raise FlowDefinitionError("This SELECT step must read rows without locking or writing.")
            if depth == 0 and statement_kind in DML_KINDS and word == "returning":
                raise FlowDefinitionError("Use a procedure with an OUT value for DML RETURNING.")
            previous_word = word
        elif token_kind == "alternate":
            opening = token["delimiter"]
            ending = _CLOSING_DELIMITERS.get(opening, opening) + "'"
            closing = sql.find(ending, cursor)
            if closing < 0:
                raise FlowDefinitionError("Close the Oracle alternative quoted value in the SQL.")
            cursor = closing + len(ending)
            previous_word = None
        elif token_kind == "bind":
            bind = value[1:]
            _variable(bind, "SQL bind")
            binds.setdefault(bind.lower(), bind)
            previous_word = None
        elif token_kind == "symbol":
            if value == "(":
                depth += 1
            elif value == ")":
                depth -= 1
                if depth < 0:
                    raise FlowDefinitionError("SQL has an unmatched closing parenthesis.")
            elif value == ";":
                end = token.start()
                ended = True
            elif value in {"'", '"'} or sql.startswith("/*", token.start()):
                raise FlowDefinitionError("Close the quoted value, identifier, or comment in the SQL.")
            elif value in {":", "?"}:
                raise FlowDefinitionError("Use named Oracle binds such as :p_repdt.")
            previous_word = None
        else:
            previous_word = None
    if depth:
        raise FlowDefinitionError("SQL has an unclosed parenthesis.")
    if statement_kind != kind:
        raise FlowDefinitionError(f"Enter a {kind.upper()} statement for this step.")
    return sql[:end].strip(), tuple(binds.values())


def validate_definition(definition):
    """Return a normalized copy of a publishable flow definition."""
    if not isinstance(definition, dict):
        raise FlowDefinitionError("A flow definition must be an object.")
    raw_parameters = definition.get("parameters", [])
    if not isinstance(raw_parameters, list) or len(raw_parameters) > 100:
        raise FlowDefinitionError("A flow can declare up to 100 parameters.")
    parameters = []
    by_name = {}
    for parameter in raw_parameters:
        if not isinstance(parameter, dict):
            raise FlowDefinitionError("Each parameter must include a name, type, and mode.")
        name = _variable(parameter.get("name"), "Parameter name")
        if name in by_name or name in RESERVED_VARIABLES:
            raise FlowDefinitionError(f"Parameter {name!r} is duplicated or reserved.")
        value_type = _value_type(parameter.get("type", "text"))
        mode = parameter.get("mode", "in")
        if mode not in ("in", "out", "inout"):
            raise FlowDefinitionError(f"Parameter {name!r} must use IN, OUT, or INOUT mode.")
        nullable = _boolean_setting(parameter, "nullable")
        normalized = {**parameter, "name": name, "type": value_type, "mode": mode}
        if "default" in parameter:
            if mode == "out":
                raise FlowDefinitionError(f"Output {name!r} cannot have an input default.")
            normalized["default"] = serialize_value(
                coerce_value(parameter["default"], value_type, name, nullable=nullable)
            )
        parameters.append(normalized)
        by_name[name] = normalized
    context = _DefinitionValidator(by_name)
    steps = context.steps(definition.get("steps", []), 0)
    return {**definition, "parameters": parameters, "steps": steps}


class _DefinitionValidator:
    def __init__(self, parameters):
        self.parameters = parameters
        self.ids = set()

    def steps(self, steps, depth):
        if not isinstance(steps, list):
            raise FlowDefinitionError("Steps must be a list.")
        if depth > MAX_NESTING:
            raise FlowDefinitionError(f"Steps can be nested up to {MAX_NESTING} levels.")
        return [self.step(step, depth) for step in steps]

    def step(self, step, depth):
        if not isinstance(step, dict):
            raise FlowDefinitionError("Each step must be an object.")
        step_id = step.get("id")
        if not isinstance(step_id, str) or not _STEP_ID.fullmatch(step_id):
            raise FlowDefinitionError("Step IDs must use letters, numbers, underscores, or hyphens.")
        if step_id in self.ids:
            raise FlowDefinitionError(f"Step {step_id!r} has a duplicate ID.")
        self.ids.add(step_id)
        if len(self.ids) > MAX_STEPS:
            raise FlowDefinitionError(f"A flow can contain up to {MAX_STEPS} steps.")

        kind = step.get("kind")
        if not isinstance(kind, str) or kind not in STEP_KINDS:
            raise FlowDefinitionError(f"Unsupported step type for {step_id!r}.")
        title = step.get("title", step_id)
        if not isinstance(title, str) or not title.strip() or len(title) > 160:
            raise FlowDefinitionError(f"Give step {step_id!r} a title of up to 160 characters.")
        normalized = {**step, "title": title.strip()}
        try:
            self.fields(normalized, kind, depth)
        except FlowDefinitionError as exc:
            raise FlowDefinitionError(f"{title.strip()} ({step_id}): {exc}") from exc
        return normalized

    def fields(self, step, kind, depth):
        output = step.get("output")
        if output not in (None, ""):
            step["output"] = self.output(output)
        if _boolean_setting(step, "autocommit") and kind not in DML_KINDS | ROUTINE_KINDS:
            raise FlowDefinitionError("Autocommit is available for write and routine steps.")
        if _boolean_setting(step, "require_rows") and kind not in DML_KINDS:
            raise FlowDefinitionError("Requiring affected rows is available for write steps.")
        if kind in SQL_KINDS:
            step["binds"] = _variable_map(step.get("binds", {}), "SQL bind mapping")
            # Guided INSERT builds its final statement in the worker from Oracle
            # column metadata. The source SELECT still gets the same validation.
            if kind == "insert" and not step.get("sql") and step.get("source_select"):
                prepare_sql(step["source_select"], "select")
            else:
                prepare_sql(step.get("sql"), kind)
            if kind == "select" and step.get("return_type"):
                _value_type(step["return_type"])
        elif kind in ROUTINE_KINDS:
            if not isinstance(step.get("target"), str) or not _ROUTINE.fullmatch(step["target"]):
                raise FlowDefinitionError("Enter an Oracle routine name such as SCHEMA.PACKAGE.FUNCTION.")
            args = step.get("args", [])
            if not isinstance(args, list) or len(args) > 100:
                raise FlowDefinitionError("Use a list of up to 100 argument variables.")
            step["args"] = [_variable(value, "Routine argument") for value in args]
            if kind == "call_function" or output or step.get("return_type"):
                _value_type(step.get("return_type"))
        elif kind == "decision":
            step["condition"] = _condition(step.get("condition"))
            for branch in ("then", "else"):
                step[branch] = self.steps(step.get(branch, []), depth + 1)
        elif kind == "loop":
            repeat = step.get("repeat")
            if type(repeat) is int:
                if not 0 <= repeat <= MAX_LOOP_REPEATS:
                    raise FlowDefinitionError(f"Repeat count must be between 0 and {MAX_LOOP_REPEATS}.")
            else:
                step["repeat"] = _variable(repeat, "Repeat count variable")
            step["body"] = self.steps(step.get("body", []), depth + 1)
        elif kind == "subflow":
            try:
                step["flow"] = str(UUID(str(step.get("flow"))))
            except (ValueError, TypeError, AttributeError) as exc:
                raise FlowDefinitionError("Choose a valid subflow.") from exc
            step["parameters"] = _variable_map(step.get("parameters", {}), "Subflow input mapping")
            step["outputs"] = _variable_map(step.get("outputs", {}), "Subflow output mapping")
            for destination in step["outputs"].values():
                self.output(destination)
            if output:
                step["result"] = _variable(step.get("result", output), "Subflow output name")

        if "filename" in step and step["filename"]:
            validate_filename(step["filename"])
        if output:
            declared_type = self.parameters.get(step["output"], {}).get("type")
            result_type = "number" if kind in DML_KINDS else step.get("return_type")
            if declared_type and result_type and declared_type != result_type:
                raise FlowDefinitionError(f"Output {output!r} requires a {declared_type} value.")

    def output(self, output):
        name = _variable(output, "Output variable")
        if name in RESERVED_VARIABLES or self.parameters.get(name, {}).get("mode") == "in":
            raise FlowDefinitionError(f"Variable {name!r} is read-only.")
        return name


def iter_steps(definition):
    """Walk the published tree in document order, including nested controls."""
    for step in definition.get("steps", []):
        yield step
        for field in ("then", "else", "body"):
            if field in step:
                yield from iter_steps({"steps": step[field]})


def validate_filename(value):
    if (
        not isinstance(value, str) or not 1 <= len(value) <= 160 or value in {".", ".."}
        or any(ch in '/\\:*?"<>|' or ord(ch) < 32 for ch in value)
    ):
        raise FlowDefinitionError("Enter a filename without a path or special characters.")
    return value


def _condition(condition):
    if not isinstance(condition, dict):
        raise FlowDefinitionError("Choose a variable and operator for this decision.")
    variable = _variable(condition.get("variable"), "Condition variable")
    operator = condition.get("operator")
    if not isinstance(operator, str) or operator not in CONDITION_OPERATORS:
        raise FlowDefinitionError("Choose a supported condition operator.")
    normalized = {**condition, "variable": variable}
    if operator not in UNARY_OPERATORS:
        if condition.get("right_variable"):
            normalized["right_variable"] = _variable(condition["right_variable"], "Comparison variable")
        elif "value" not in condition or type(condition["value"]) not in (str, int, float, bool, type(None)):
            raise FlowDefinitionError("Compare with a scalar value or another variable.")
        elif isinstance(condition["value"], float) and not math.isfinite(condition["value"]):
            raise FlowDefinitionError("Decision comparison must use a finite number.")
    return normalized


def _value_type(value):
    if not isinstance(value, str) or value not in VALUE_TYPES:
        raise FlowDefinitionError("Choose a supported variable type.")
    return value


def _variable(value, label):
    if isinstance(value, str):
        name = value.strip().removeprefix(":")
        if _VARIABLE.fullmatch(name):
            return name.lower()
    raise FlowDefinitionError(f"{label} must be an identifier such as p_repdt.")


def _variable_map(value, label):
    if not isinstance(value, dict) or len(value) > 200:
        raise FlowDefinitionError(f"{label} must contain at most 200 named variables.")
    result = {}
    for key, item in value.items():
        name = _variable(key, label)
        if name in result:
            raise FlowDefinitionError(f"{label} contains a duplicate name.")
        result[name] = _variable(item, label)
    return result


def _boolean_setting(record, field):
    value = record.get(field, False)
    if type(value) is not bool:
        raise FlowDefinitionError(f"{field} must be true or false.")
    return value


def prepare_inputs(definition, inputs):
    if not isinstance(inputs, dict):
        raise FlowDefinitionError("Run inputs must be an object.")
    supplied = {}
    for key, value in inputs.items():
        name = _variable(key, "Input name")
        if name in supplied:
            raise FlowDefinitionError(f"Input {name!r} was supplied twice.")
        supplied[name] = value
    definitions = {
        _variable(p["name"], "Parameter name"): p for p in definition.get("parameters", []) if p.get("mode", "in") != "out"
    }
    unknown = supplied.keys() - definitions.keys()
    if unknown:
        raise FlowDefinitionError(f"Unknown flow inputs: {', '.join(sorted(unknown))}.")
    typed = {}
    for name, parameter in definitions.items():
        nullable = parameter.get("nullable", False)
        raw = supplied.get(name, parameter.get("default"))
        typed[name] = coerce_value(raw, parameter.get("type", "text"), name, nullable=nullable)
    return typed


def coerce_value(value, value_type, label, *, nullable=True):
    if value is None:
        if nullable:
            return None
        raise FlowDefinitionError(f"{label} requires a value.")
    if value_type == "text" and isinstance(value, str):
        return value
    if value_type == "boolean":
        if type(value) is bool:
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
    if value_type == "blob" and isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if value_type == "date":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value)
            except ValueError:
                pass
    if value_type == "timestamp":
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                pass
    if value_type == "number" and type(value) in (int, float, str, Decimal):
        if not isinstance(value, str) or len(value) <= 200:
            try:
                decimal = Decimal(str(value))
                if decimal.is_finite() and (decimal.is_zero() or -130 <= decimal.adjusted() <= 125):
                    if decimal == decimal.to_integral_value():
                        return int(decimal)
                    return decimal
            except (InvalidOperation, ValueError):
                pass
    raise FlowDefinitionError(f"{label} must be a valid {value_type} value.")


def serialize_value(value):
    """Keep native dates and precise decimals lossless in persisted queue JSON."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return serialize_value(int(value))
        return str(value)
    if type(value) is int and abs(value) > MAX_JSON_SAFE_INTEGER:
        return str(value)
    if isinstance(value, dict):
        return {key: serialize_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [serialize_value(item) for item in value]
    if type(value) in (str, int, bool, type(None)) or (type(value) is float and math.isfinite(value)):
        return value
    raise FlowDefinitionError("This value cannot be stored as a run parameter or output.")
