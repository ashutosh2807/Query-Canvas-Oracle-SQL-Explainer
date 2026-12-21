"""Statement-local write evidence for the Procedure Workbench.

The map requests only target names and actions. The detailed view can also use
the query analyzer's projection graph to explain values assigned by a write.
"""

from collections import defaultdict

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from oracle_model import OracleLineageDialect, _PROJECTION_INPUT_KINDS, _oracle_identifier


_MAX_ASSIGNMENTS = 128
_MAX_SOURCES = 32


def _identifier(node):
    if isinstance(node, (exp.Column, exp.ColumnDef)):
        node = node.this
    if not isinstance(node, exp.Identifier):
        return ""
    return node.sql(dialect="oracle", comments=False) if node.quoted else node.name.upper()


def _alias(source):
    alias = source.args.get("alias")
    return _identifier(alias.this if alias else source.this)


def _render(node):
    if not isinstance(node, exp.Expression):
        return ""
    sql = node.sql(dialect="oracle", comments=False)
    return sql if len(sql) <= 900 else sql[:899] + "…"


class _Values:
    """Follow value edges only. Joins and WHERE conditions do not assign values."""

    def __init__(self, tree, analysis, plsql_variables):
        statement = analysis["statements"][0]
        graph = analysis["graph"]
        self.nodes = {node["id"]: node for node in graph["nodes"]}
        self.inputs = defaultdict(list)
        self.outputs = defaultdict(list)
        self.root = statement.get("root_query_id")
        self.remaining = 8192
        self.limited = False
        self.tables = {}
        self.variables = {name.upper() for name in plsql_variables}
        self.subqueries = {}
        self.using = {}
        for node in graph["nodes"]:
            if node["kind"] == "output_column":
                self.outputs[node["query_id"]].append(node["id"])
            elif node["kind"] == "plsql_variable":
                self.variables.add(node["name"].upper())
        for edge in graph["edges"]:
            if edge["kind"] in _PROJECTION_INPUT_KINDS or edge["kind"] == "MATERIALIZES":
                self.inputs[edge["target"]].append(edge["source"])
        for query_id in statement.get("subquery_ids", []):
            self.subqueries[self.nodes[query_id]["sql"]] = query_id
        if isinstance(tree, (exp.Update, exp.Merge)):
            self.tables[_alias(tree.this)] = self.nodes[statement["target_relation_id"]]["label"]
        if isinstance(tree, exp.Update):
            self.tables[""] = self.tables[_alias(tree.this)]
        if isinstance(tree, exp.Merge):
            source = tree.args["using"]
            key = _alias(source)
            if isinstance(source, exp.Table):
                self.tables[key] = self.nodes[statement["source_relation_ids"][0]]["label"]
            elif key:
                # Column aliases belong to the USING query, never the target.
                # An ambiguous name cannot be assigned to either projection.
                for index, field in enumerate(source.selects):
                    name = _identifier(field.args.get("alias") or field)
                    if name:
                        pair = (key, name)
                        self.using[pair] = None if pair in self.using else (index, field.unalias())

    def projection(self, query_id, position):
        outputs = self.outputs[query_id]
        if position >= len(outputs):
            return set()
        pending, seen, labels = [outputs[position]], set(), set()
        while pending:
            if not self.remaining or len(labels) >= _MAX_SOURCES:
                self.limited = True
                break
            self.remaining -= 1
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            node = self.nodes[key]
            if node["kind"] in {"source_column", "source_wildcard", "row_set"}:
                labels.add(node["label"])
            else:
                pending.extend(self.inputs.get(key, ()))
        return labels

    def expression(self, value):
        labels, derivation = set(), ""
        for item in value.walk(prune=lambda node: isinstance(node, exp.Query)):
            if len(labels) >= _MAX_SOURCES:
                self.limited = True
                break
            if isinstance(item, exp.Query):
                # A scalar subquery supplies its SELECT output. Never include
                # columns that only appear in its correlated predicate.
                query_id = self.subqueries.get(item.unnest().sql(dialect="oracle"))
                if query_id:
                    labels.update(self.projection(query_id, 0))
            elif isinstance(item, exp.Column):
                alias, name = _identifier(item.args.get("table")), _identifier(item)
                if not name or (not alias and (name in self.variables or name in {
                    "ROWNUM", "ROWID", "LEVEL", "SYSDATE", "SYSTIMESTAMP", "CURRENT_DATE", "CURRENT_TIMESTAMP"
                })):
                    continue
                if projected := self.using.get((alias, name)):
                    index, field = projected
                    labels.update(self.projection(self.root, index))
                    if item is value:
                        derivation = _render(field)
                elif alias in self.tables:
                    labels.add(f"{self.tables[alias]}.{name}")
        return labels, derivation


def _condition(tree, action, when):
    parts = []
    if when is not None:
        parts.append("ON " + _render(tree.args.get("on")))
        if when.args.get("condition"):
            parts.append("AND " + _render(when.args["condition"]))
        source = tree.args["using"].unnest()
    elif isinstance(action, (exp.Insert, exp.Create)) and action.expression:
        source = action.expression.unnest()
    else:
        source = action
    for clause in ("where", "having"):
        if predicate := source.args.get(clause):
            parts.append(("Source " if when is not None else "") + _render(predicate))
    return "\n".join(parts)


def _assignments(action, notes, column_lookup):
    if isinstance(action, exp.Update):
        for pair in action.expressions:
            if isinstance(pair, exp.EQ) and isinstance(pair.this, exp.Column):
                yield _identifier(pair.this), pair.expression, None
            else:
                notes.append("See the SQL for assignments that could not be paired.")
        return
    if not isinstance(action, (exp.Insert, exp.Create)):
        return
    targets = action.this.expressions if isinstance(action.this, (exp.Tuple, exp.Schema)) else []
    payload = action.expression.unnest() if action.expression else None
    if isinstance(payload, exp.Values):
        if len(payload.expressions) > 1:
            notes.append("Only the first VALUES row is shown.")
        payload = next(iter(payload.expressions), None)
    query = isinstance(payload, exp.Query)
    columns = payload.selects if query else payload.expressions if isinstance(payload, exp.Tuple) else []
    if not columns:
        return
    if any(field.is_star for field in columns):
        notes.append("A wildcard prevents pairing the target columns without column metadata.")
        targets = []
    elif targets and len(targets) != len(columns):
        notes.append("The number of targets and source expressions differs. Check the SQL.")
        targets = []
    elif not targets:
        if isinstance(action, exp.Create):
            targets = [field.args.get("alias") or field for field in columns]
        elif column_lookup and isinstance(action.this, exp.Table) and not action.this.catalog:
            table = action.this
            key = _oracle_identifier(table.args.get("db")), _oracle_identifier(table.this)
            names = column_lookup(key) if key[1] and "@" not in key[1] else None
            if names and len(names) == len(columns):
                targets = [exp.to_identifier(name, quoted=name != name.upper()) for name in names]
                notes.append("Target names follow the visible Oracle column order.")
            else:
                notes.append("The INSERT omits its column list. Values appear in SQL order.")
        else:
            notes.append("The INSERT omits its column list. Values appear in SQL order.")
    for index, field in enumerate(columns):
        target = _identifier(targets[index]) if targets else ""
        yield target, field.unalias(), index if query else None


def write_details(sql, *, analysis=None, summary_only=False, plsql_variables=(), record_inputs=(), column_lookup=None):
    """Describe explicit write branches. Keep table lineage on unsupported syntax."""
    try:
        tree = sqlglot.parse_one(sql, read=OracleLineageDialect)
        if isinstance(tree, exp.Merge):
            branches = [(when, when.args["then"]) for when in tree.args["whens"].expressions]
        elif isinstance(tree, (exp.Delete, exp.Insert, exp.Update)) or (
            isinstance(tree, exp.Create) and tree.expression and tree.kind in {"TABLE", "VIEW"}
        ):
            branches = [(None, tree)]
        else:
            return []
        values = _Values(tree, analysis, plsql_variables) if not summary_only and analysis else None
        if values:
            values.tables.update((item["variable"], item["table"]) for item in record_inputs)
        results = []
        for when, action in branches:
            if not isinstance(action, (exp.Insert, exp.Update, exp.Delete, exp.Create)):
                continue
            kind = "CREATE " + tree.kind if isinstance(action, exp.Create) else action.key.upper()
            branch = ("Matched" if when.args["matched"] else "Not matched") if when is not None else ""
            notes, assignments = [], []
            for target, value, index in _assignments(action, notes, column_lookup):
                if len(assignments) >= _MAX_ASSIGNMENTS:
                    notes.append(f"Showing the first {_MAX_ASSIGNMENTS} assignments.")
                    break
                if summary_only:
                    if target:
                        assignments.append({"column": target, "expression": "", "sources": []})
                    continue
                expression = _render(value)
                sources, derivation = set(), ""
                if values and index is not None:
                    sources = values.projection(values.root, index)
                    if isinstance(tree.expression.unnest(), exp.SetOperation):
                        expression = values.nodes[values.outputs[values.root][index]]["expression"]
                elif values:
                    sources, derivation = values.expression(value)
                entry = {"column": target, "expression": expression, "sources": sorted(sources)[:_MAX_SOURCES]}
                if derivation:
                    entry["derivation"] = derivation
                assignments.append(entry)
            if values and values.limited:
                notes.append("The list of source columns is partial for this statement.")
            result = {"action": kind, "branch": branch, "assignments": assignments,
                      "condition": "" if summary_only else _condition(tree, action, when)}
            if notes:
                result["note"] = " ".join(dict.fromkeys(notes))
            results.append(result)
        return results
    except (SqlglotError, ValueError, KeyError, IndexError, AttributeError, TypeError, RecursionError):
        return []
