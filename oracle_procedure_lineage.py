"""Static Oracle procedure dependencies across documents in one workspace."""

from collections import defaultdict, deque
from heapq import heappop, heappush
import re
from time import monotonic

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from oracle_model import OracleLineageDialect, analyze_oracle_sql
from oracle_procedure_parser import parse_procedure_source
from oracle_dynamic_sql import analysis_text, before_unknown_tail, display_text, runtime_name
from oracle_procedure_writes import write_details


MAX_ROUTINES = 1500
MAX_SQL_STATEMENTS = 3500
MAX_SQL_SIZE = 100_000
MAX_ANALYSIS_SECONDS = 25
_NAME_PART = re.compile(r'"(?:[^\"]|"")*"|[^.]+')
_UNQUOTED_NAME = re.compile(r"[A-Z][A-Z0-9_$#]*\Z")
_QUALIFIED_TABLE = re.compile(r'^(?:"(?:[^"]|"")*"|[^."@]+)\.')
_TRANSACTION_SQL = {"COMMIT", "ROLLBACK", "SAVEPOINT", "SET TRANSACTION"}
_POPULATION_SQL = {"INSERT", "MERGE", "UPDATE", "CREATE", "CREATE TABLE", "CREATE VIEW"}
_COLUMN_NOTES = {"unexpanded_star", "unexpanded_join_star", "ambiguous_column", "unresolved_column"}
_OBJECT_PRIORITY = {"RELATION": 0, "TABLE": 1, "VIEW": 2, "MATERIALIZED VIEW": 3, "SYNONYM": 4}
_DEFINITION_KINDS = {"VIEW": "view", "MATERIALIZED VIEW": "materialized_view"}
# Public subprograms documented by Oracle for the supplied packages used in PL/SQL source.
_ORACLE_ROUTINES = {
    "DBMS_LOB": frozenset({"APPEND", "COMPARE", "CONVERTTOCLOB", "CREATETEMPORARY", "FREETEMPORARY",
                           "GETLENGTH", "INSTR", "READ", "SUBSTR", "TRIM", "WRITE", "WRITEAPPEND"}),
    "DBMS_SQL": frozenset({"BIND_ARRAY", "BIND_VARIABLE", "CLOSE_CURSOR", "COLUMN_VALUE", "DEFINE_COLUMN",
                           "DESCRIBE_COLUMNS", "DESCRIBE_COLUMNS2", "DESCRIBE_COLUMNS3", "EXECUTE",
                           "FETCH_ROWS", "IS_OPEN", "OPEN_CURSOR", "PARSE"}),
    "DBMS_XMLGEN": frozenset({"CLOSECONTEXT", "CONVERT", "GETNUMROWSPROCESSED", "GETXML", "GETXMLTYPE",
                              "NEWCONTEXT", "SETMAXROWS", "SETNULLHANDLING", "SETSKIPROWS"}),
    "HTP": frozenset({"PRINT", "PRN"}),
    "STANDARD": frozenset({"TO_DATE", "TO_CHAR", "TO_NUMBER", "RAISE_APPLICATION_ERROR"}),
    "UTL_ENCODE": frozenset({"BASE64_DECODE", "BASE64_ENCODE"}),
    "UTL_RAW": frozenset({"CAST_TO_RAW", "CAST_TO_VARCHAR2", "LENGTH"}),
    "DBMS_OUTPUT": frozenset({"DISABLE", "ENABLE", "GET_LINE", "GET_LINES", "NEW_LINE", "PUT", "PUT_LINE"}),
    "UTL_FILE": frozenset({
        "FCLOSE", "FCLOSE_ALL", "FCOPY", "FFLUSH", "FGETATTR", "FGETPOS", "FOPEN", "FOPEN_NCHAR",
        "FREMOVE", "FRENAME", "FSEEK", "GET_LINE", "GET_LINE_NCHAR", "GET_RAW", "IS_OPEN",
        "NEW_LINE", "PUT", "PUT_LINE", "PUT_LINE_NCHAR", "PUT_NCHAR", "PUTF", "PUTF_NCHAR", "PUT_RAW",
    }),
}
DEFAULT_SCHEMA = "TRREPS"


def _names(value):
    # The parser uppercases unquoted tokens. Compare actual identifier values
    # so "REPORTS" and REPORTS refer to one owner, but "Reports" does not.
    return tuple(part[1:-1].replace('""', '"') if part.startswith('"') else part
                 for part in _NAME_PART.findall(value))


def _display_identifier(value):
    return value if _UNQUOTED_NAME.fullmatch(value) else '"' + value.replace('"', '""') + '"'


def _scoped_table(name, owner):
    if not owner or name == "DUAL":
        return name
    return name if _QUALIFIED_TABLE.match(name) else f"{_display_identifier(owner)}.{name}"


def _catalog_name(owner, name, link=None):
    qualified = f"{_display_identifier(owner)}.{_display_identifier(name)}" if owner else _display_identifier(name)
    return qualified + (f"@{link}" if link else "")


class _RelationCatalog:
    def __init__(self, home_schema, objects, synonyms, schemas, columns=None):
        self.home_schema = home_schema
        self.schemas = set(schemas or ([home_schema] if home_schema else []))
        self.object_types = {}
        self.visible = set()
        self.alias_targets = {}
        self.columns = {(owner, table): fields for owner, rows in (columns or {}).items()
                        for table, fields in rows.items()}
        self.by_owner = {}
        for (owner, table), fields in self.columns.items():
            self.by_owner.setdefault(owner, {})[None, table] = fields
        for owner, name, kind in objects:
            qualified = _catalog_name(owner, name)
            self.register(qualified, kind)
            self.visible.add(qualified)
        possible_public = {}
        for alias, owner, name, link, *alias_owners in synonyms:
            alias_owner = alias_owners[0] if alias_owners else home_schema
            if alias_owner != "PUBLIC" and alias_owner not in self.schemas:
                continue
            qualified = _catalog_name(alias_owner, alias)
            self.register(qualified, "SYNONYM")
            if alias_owner in self.schemas or owner in self.schemas:
                self.visible.add(qualified)
            if name:
                self.alias_targets[qualified] = _catalog_name(owner, name, link) if owner or link else None
                if owner in self.schemas and not link:
                    possible_public[qualified] = _catalog_name("PUBLIC", name)

        # ALL_SYNONYMS may use the creator's schema for a public synonym target.
        for alias, public in possible_public.items():
            if self.alias_targets[alias] not in self.object_types and public in self.alias_targets and public != alias:
                self.alias_targets[alias] = public

    def register(self, name, kind):
        existing = self.object_types.get(name, "RELATION")
        if _OBJECT_PRIORITY.get(kind, 0) > _OBJECT_PRIORITY[existing]:
            self.object_types[name] = kind

    def scoped_name(self, name, owner):
        scoped = _scoped_table(name, owner)
        if owner in self.schemas and "@" not in name and not _QUALIFIED_TABLE.match(name):
            if scoped in self.object_types:
                return scoped
            public = f"PUBLIC.{name}"
            if public in self.alias_targets:
                return public
        return scoped

    def resolve(self, name):
        visited = set()
        target = name
        while target not in visited and (next_target := self.alias_targets.get(target)):
            visited.add(target)
            target = next_target
        return name if target in visited else target


def _table_name(table):
    if isinstance(table, exp.Schema):
        table = table.this
    if not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier):
        return ""
    parts = []
    in_link = False
    for part in table.parts:
        if not isinstance(part, exp.Identifier):
            continue
        if not part.quoted and (in_link or "@" in part.name):
            parts.append(part.name.upper())
            in_link = True
        else:
            parts.append(_display_identifier(part.name if part.quoted else part.name.upper()))
    alias = table.args.get("alias")
    link = alias.this if alias else None
    return ".".join(parts) + (link.sql(dialect="oracle").upper() if isinstance(link, exp.Parameter) else "")


def _graph_table_name(node):
    if node.get("catalog_lookup"):
        return ".".join(_display_identifier(part) for part in node["catalog_lookup"] if part)
    if not node.get("table"):
        return ""
    try:
        return _table_name(sqlglot.parse_one(node["sql"], read="oracle", into=exp.Table))
    except (SqlglotError, RecursionError):
        return node["label"]


def _fallback_statement_lineage(sql, plsql_variables):
    """Recognize direct targets in a few statements outside the query model."""
    try:
        tree = sqlglot.parse_one(sql, read=OracleLineageDialect)
    except (SqlglotError, RecursionError):
        return None
    if isinstance(tree, exp.MultitableInserts) and (query := tree.args.get("source")) is not None:
        targets = sorted({name for insert in tree.find_all(exp.Insert) if (name := _table_name(insert.this))})
        sources, _, _, outputs, warnings = _sql_lineage(query.sql(dialect="oracle"), "SELECT", plsql_variables)
        return sources, [], targets, outputs, warnings
    if isinstance(tree, exp.TruncateTable) and not tree.args.get("is_database"):
        names = sorted({name for table in tree.expressions if (name := _table_name(table))})
        return [], [], names, [], []
    if (
        isinstance(tree, (exp.Alter, exp.Drop, exp.Create))
        and str(tree.args.get("kind")).upper() in {"TABLE", "VIEW"}
        and not tree.args.get("expression")
        and not tree.args.get("clone")
    ):
        target = _table_name(tree.this)
        if target:
            return [], [], [target], [], []
    return None


def _statement_tables(analysis):
    """Follow used query scopes so unused CTE definitions do not become inputs."""
    graph = analysis["graph"]
    tables = {node["id"]: _graph_table_name(node) for node in graph["nodes"] if node["kind"] == "table"}
    dependencies = defaultdict(list)
    standalone_ctes = set()
    target_rows = set()
    writes = set()
    for edge in graph["edges"]:
        source, target = edge["source"], edge["target"]
        kind = edge["kind"]
        if kind in {"READS_FROM", "PRODUCES"}:
            dependencies[target].append(source)
            if kind == "PRODUCES" and edge.get("role") == "cte_definition":
                standalone_ctes.add(source)
        if kind == "READS_EXISTING_ROWS" and tables.get(source):
            target_rows.add(tables[source])
        if kind == "WRITES_TO" and tables.get(target):
            writes.add(tables[target])
    for node in graph["nodes"]:
        parent = node.get("parent_query_id")
        if node["kind"] == "query_block" and parent and node["id"] not in standalone_ctes:
            dependencies[parent].append(node["id"])

    pending = []
    for statement in analysis["statements"]:
        pending.extend(identifier for identifier in (statement.get("id"), statement.get("root_query_id")) if identifier)
        pending.extend(statement.get("subquery_ids", []))
    visited = set()
    sources = set()
    while pending:
        identifier = pending.pop()
        if identifier in visited:
            continue
        visited.add(identifier)
        if name := tables.get(identifier):
            sources.add(name)
        pending.extend(dependencies.get(identifier, ()))
    return sorted(sources), sorted(target_rows), sorted(writes)


def _sql_lineage(sql, kind, plsql_variables=(), *, dynamic_sql=None):
    return _statement_lineage(sql, kind, plsql_variables, dynamic_sql=dynamic_sql)


def _statement_lineage(sql, kind, plsql_variables, *, step=None, record_inputs=(), oracle_catalog=None, dynamic_sql=None):
    if not dynamic_sql or not dynamic_sql.get("unresolved"):
        return _analyze_statement(sql, kind, plsql_variables, step, record_inputs, oracle_catalog)
    # Keep known inputs and targets, including when the other side is a
    # generated identifier. A marker is never evidence for an Oracle object.
    sources, existing, targets, outputs, notes = _analyze_statement(
        analysis_text(sql, dynamic_sql), kind, plsql_variables, step, record_inputs, oracle_catalog)
    if any(code == "sql_lineage_failed" for code, _ in notes) and (prefix := before_unknown_tail(sql)):
        sources, existing, targets, outputs, notes = _analyze_statement(
            analysis_text(prefix, dynamic_sql), kind, plsql_variables, step, record_inputs, oracle_catalog)

    def known(names):
        return [name for name in names if not runtime_name(name)]

    outputs = [field for field in outputs if not runtime_name(field["output"])]
    for field in outputs:
        field["sources"] = known(field["sources"])
    if step:
        for branch in step.get("write_details", []):
            if branch.get("condition"):
                branch["condition"] = display_text(branch["condition"])
            for assignment in branch["assignments"]:
                assignment["sources"] = known(assignment.get("sources", []))
                for field in ("expression", "derivation", "column"):
                    if assignment.get(field):
                        assignment[field] = display_text(assignment[field])
    return known(sources), known(existing), known(targets), outputs, notes


def _analyze_statement(sql, kind, plsql_variables, step, record_inputs, oracle_catalog):
    if kind in _TRANSACTION_SQL:
        return [], [], [], [], []
    # Oracle permits DELETE with no FROM. SQLGlot otherwise represents it as
    # a multi-target DELETE, which the existing query lineage model rejects.
    if kind == "DELETE":
        sql = re.sub(r"^\s*DELETE\s+(?!FROM\b)(?=[\w\"])", "DELETE FROM ", sql, flags=re.I)
    analysis = analyze_oracle_sql(sql, plsql_variables=plsql_variables, oracle_catalog=oracle_catalog,
                                  include_lineage_paths=False)
    if not analysis["success"]:
        fallback = _fallback_statement_lineage(sql, plsql_variables)
        if fallback is not None:
            return fallback
        message = " ".join(analysis.get("error", "Unsupported SQL").split())
        return [], [], [], [], [("sql_lineage_failed", "SQL lineage is incomplete. " + message[:320])]

    outputs = [{"output": field["output"], "sources": sorted({item["label"] for item in field["base_sources"]})}
               for field in analysis.get("column_lineage", []) if field["base_sources"]]
    warnings = [(warning["code"], warning["message"]) for warning in analysis.get("warnings", []) if warning.get("message")]
    if step is not None and kind in _POPULATION_SQL | {"DELETE"}:
        if details := write_details(sql, analysis=analysis, plsql_variables=plsql_variables, record_inputs=record_inputs,
                                    column_lookup=oracle_catalog.get if oracle_catalog else None):
            step["write_details"] = details
        if record_inputs:
            step["record_inputs"] = record_inputs
    return *_statement_tables(analysis), outputs, warnings


def _diagnostic(file, line, message, code):
    informational = code in _COLUMN_NOTES or code in {"external_implementation", "dynamic_sql"}
    return {"file_id": file["id"], "file_name": file["name"], "line": line, "message": message,
            "code": code, "severity": "info" if informational else "warning"}


def _statement_step(statement, file, budget, diagnostics, owner, catalog):
    text = statement["sql"]
    step = {
        "kind": statement["kind"], "line": statement["line"], "end_line": statement["end_line"],
        "text": text, "sql": True, "depth": statement.get("depth", 0), "reads": [], "writes": [], "calls": [],
        "source_tables": [], "target_reads": [],
    }
    if statement.get("dynamic"):
        step["dynamic"] = True
        step["dynamic_sql"] = statement["dynamic_sql"]
    if statement.get("controls"):
        step["controls"] = statement["controls"]
    if budget["count"] >= MAX_SQL_STATEMENTS or monotonic() >= budget["deadline"]:
        step["warning"] = "SQL skipped because this analysis reached its work limit. Analyze fewer files at a time."
        if not budget["limit_reported"]:
            diagnostics.append(_diagnostic(file, step["line"], step["warning"], "analysis_limit"))
            budget["limit_reported"] = True
        return step
    budget["count"] += 1
    if len(text) > MAX_SQL_SIZE:
        warnings = [("analysis_limit", f"SQL statement exceeds the {MAX_SQL_SIZE:,} character analysis limit.")]
    else:
        variables = tuple(name[1:-1].replace('""', '"') if name.startswith('"') else name
                          for name in statement.get("plsql_variables", ()))
        records = [{**r, "table": catalog.scoped_name(r["table"], owner)} for r in statement.get("record_inputs", ())]
        columns = None
        if catalog.columns and ("*" in text or step["kind"] == "INSERT"):
            columns = catalog.columns | catalog.by_owner.get(owner, {})
        sources, target_reads, writes, outputs, warnings = _statement_lineage(
            text, step["kind"], variables, step=step, record_inputs=records, oracle_catalog=columns,
            dynamic_sql=statement.get("dynamic_sql"))
        sources = sorted({catalog.scoped_name(name, owner) for name in sources} | {r["table"] for r in records})
        target_reads = sorted({catalog.resolve(catalog.scoped_name(name, owner)) for name in target_reads})
        write_aliases = defaultdict(set)
        for name in writes:
            written_name = catalog.scoped_name(name, owner)
            target = catalog.resolve(written_name)
            aliases = write_aliases[target]
            if written_name != target:
                aliases.add(written_name)
        step.update(reads=sorted(set(sources).union(target_reads)), writes=sorted(write_aliases),
                    source_tables=sources, target_reads=target_reads)
        if aliases := {name: sorted(names) for name, names in write_aliases.items() if names}:
            step["write_synonyms"] = aliases
        if outputs:
            step["column_lineage"] = outputs
    if warnings:
        findings = [_diagnostic(file, step["line"], message, code) for code, message in dict.fromkeys(warnings)]
        diagnostics.extend(findings)
        if actionable := [item["message"] for item in findings if item["severity"] == "warning"]:
            step["warning"] = " ".join(actionable)
        if notes := [item["message"] for item in findings if item["severity"] == "info"]:
            step["notes"] = notes
    return step


def _logic_step(item):
    return {
        "kind": item["kind"], "line": item["line"], "end_line": item.get("end_line", item["line"]),
        "text": item["detail"], "depth": item.get("depth", 0), "reads": [], "writes": [], "calls": [],
    }


def _accepts_arity(routine, arity):
    total = routine.get("parameters")
    required = routine.get("required_parameters")
    return arity is None or total is None or (required if required is not None else total) <= arity <= total


def _call_names(caller, parts):
    qualified = _names(caller["qualified_name"])
    unit = _names(caller["unit_name"])
    package = caller["unit_kind"] in {"PACKAGE", "PACKAGE BODY"}
    local_depth = len(unit) if package else len(unit) - 1
    for count in range(len(qualified), local_depth, -1):
        yield qualified[:count] + parts
    if package:
        yield unit + parts
    if len(unit) > 1:
        yield unit[:len(unit) - 1] + parts
    yield parts


class _CallTypes:
    """Oracle object types and method results, scoped by their declaring schema."""

    def __init__(self, catalog):
        self.parents = {}
        self.results = defaultdict(set)
        for owner, rows in catalog.items():
            for type_name, base_owner, base, method, result_owner, result in rows:
                key = (owner, type_name)
                self.parents[key] = (base_owner, base) if base else None
                if method:
                    value = (result_owner, result) if result_owner else (result or "").removeprefix("PL/SQL ")
                    self.results[key, method].add(value)

    def identify(self, name, owner):
        if not name:
            return None
        parts = _names(name)
        key = (owner, parts[0]) if len(parts) == 1 else parts
        if key in self.parents:
            return key
        return name

    def actual(self, hint, owner):
        if not isinstance(hint, tuple):
            return self.identify(hint, owner)
        kind, name, method = hint
        key = self.identify(name, owner)
        if kind == "constructor":
            return key if key in self.parents else None
        options = self.results.get((key, _names(method)[0]), ())
        # Without the selected method overload, all return types must agree.
        return next(iter(options)) if len(options) == 1 else None

    def distance(self, value, formal):
        """Exact types come first, then known parent types. Never assume an implicit cast."""
        seen = set()
        while value is not None and value not in seen:
            if value == formal:
                return len(seen)
            seen.add(value)
            value = self.parents.get(value)
        return None


def _parameter_order(parameters, arguments):
    """Map actuals to formals, respecting named arguments and omitted defaults."""
    names = {p["name"]: i for i, p in enumerate(parameters)}
    order = [names.get(name) if name else i for i, (name, _) in enumerate(arguments)]
    used = set(order)
    if len(order) > len(parameters) or None in used or len(used) != len(order) or any(
            not p["optional"] and i not in used for i, p in enumerate(parameters)):
        return None
    return [parameters[i]["type"] for i in order]


def _overloads(candidates, call, caller, types):
    kind = "FUNCTION" if call["kind"] == "expression" else "PROCEDURE"
    arguments = call["_arguments"]
    matches = []
    for candidate in candidates:
        if candidate["kind"] == kind:
            order = _parameter_order(candidate["_params"], arguments)
            if order is not None:
                matches.append((candidate, order))
    if len(matches) < 2:
        return [candidate for candidate, _ in matches] or candidates
    actuals = [types.actual(hint, caller["_owner"]) for _, hint in arguments]
    if not all(actuals) or any(not all(order) for _, order in matches):
        return [candidate for candidate, _ in matches]
    ranked = []
    for candidate, order in matches:
        distances = [types.distance(value, types.identify(formal, candidate["_owner"]))
                     for value, formal in zip(actuals, order)]
        if None not in distances:
            ranked.append((candidate, distances))
    if not ranked:
        return [candidate for candidate, _ in matches]
    # Avoid inferring a winner if one overload is better for argument 1 but
    # another is better for argument 2, or if two definitions have equal types.
    best = [min(column) for column in zip(*(rank for _, rank in ranked))]
    return [candidate for candidate, rank in ranked if rank == best] or [item[0] for item in ranked]


def _resolve_call(routine, call, by_name, by_unqualified_name, types):
    if call.get("chained"):
        # A method on the result of another expression (items.get(i).value())
        # cannot be resolved to a same-named standalone package routine.
        return None, "member"
    parts = _names(call["name"])
    arity = call.get("arity")
    for candidates in (by_name.get(name, []) for name in dict.fromkeys(_call_names(routine, parts))):
        if candidates:
            break
    else:
        candidates = by_unqualified_name.get(parts, [])
    if not candidates:
        if call.get("member"):
            return None, "member"
        if parts == ("RAISE_APPLICATION_ERROR",):
            return None, "oracle"
        if len(parts) == 3 and parts[0] == "SYS":
            parts = parts[1:]
        if len(parts) == 2 and parts[1] in _ORACLE_ROUTINES.get(parts[0], ()):
            return None, "oracle"
        return None, "external"
    accepted = [candidate for candidate in candidates if _accepts_arity(candidate, arity)]
    if len(accepted) > 1 and arity is not None:
        accepted = _overloads(accepted, call, routine, types)
    if len(accepted) > 1:
        return None, "ambiguous"
    if accepted:
        return accepted[0], "declaration" if accepted[0]["declaration_only"] else "resolved"
    return None, "arity"


def _link_calls(routines, raw_calls, diagnostics, *, catalog_mode, package_variables, types):
    by_name = defaultdict(list)
    by_unqualified_name = defaultdict(list)
    # Match a declaration to its implementation before linking callers, even
    # if the spec was read last. Same-arity overloads have separate locations.
    declarations = defaultdict(list)
    implemented = set()
    for routine in routines:
        signature = (_names(routine["qualified_name"]), routine["kind"],
                     tuple((p["name"], p["type"] or p["declaration"]) for p in routine["_params"]))
        routine["_signature"] = signature
        if routine["declaration_only"]:
            declarations[signature].append(routine)
        else:
            implemented.add(signature)
    for routine in routines:
        signature = routine.pop("_signature")
        if routine["declaration_only"] and signature in implemented:
            continue
        if not routine["declaration_only"] and signature in declarations:
            for spec in declarations[signature]:
                routine["locations"].extend(spec["locations"])
                for param, formal in zip(routine["_params"], spec["_params"]):
                    param["optional"] |= formal["optional"]
            routine["required_parameters"] = sum(not p["optional"] for p in routine["_params"])
        qualified = signature[0]
        by_name[qualified].append(routine)
        unit = _names(routine["unit_name"])
        # A pasted file can omit an owner. Oracle catalog files always have
        # one, so never match an unqualified call to a different schema.
        if not catalog_mode and len(unit) > 1:
            by_unqualified_name[qualified[len(unit) - 1:]].append(routine)

    for routine in routines:
        # Walk source positions once. The original step order gives SQL priority
        # when the same source line also belongs to an enclosing logic step.
        steps = sorted(enumerate(routine["steps"]), key=lambda item: item[1]["line"])
        active_steps = []
        next_step = 0
        call_steps = {}
        variables = package_variables.get(_names(routine["unit_name"]), ())
        for raw_call in sorted(raw_calls[routine["id"]], key=lambda call: call["line"]):
            target, resolution = _resolve_call(routine, raw_call, by_name, by_unqualified_name, types)
            if resolution == "external" and variables:
                parts = _names(raw_call["name"])
                if len(parts) > 1 and parts[0] in variables:
                    resolution = "member"
            if resolution == "external" and raw_call.get("kind") == "expression" and len(_names(raw_call["name"])) == 1:
                continue  # A built-in SQL function or a PL/SQL collection reference.
            call = {"name": raw_call["name"], "line": raw_call["line"], "resolution": resolution}
            if target:
                call["target_id"] = target["id"]
            routine["calls"].append(call)
            message = {
                "ambiguous": "Multiple overloads or definitions match this call.",
                "arity": "The workspace definitions do not accept this number of arguments.",
                "external": "The workspace does not include a definition for this call.",
                "declaration": "Only the declaration is present. Add the implementation to trace through it.",
            }.get(resolution)
            if message:
                diagnostics.append(_diagnostic({"id": routine["file_id"], "name": routine["file_name"]},
                                               call["line"], f"{call['name']}: {message}", f"call_{resolution}"))
            line = call["line"]
            while next_step < len(steps) and steps[next_step][1]["line"] <= line:
                heappush(active_steps, steps[next_step])
                next_step += 1
            while active_steps and active_steps[0][1]["end_line"] < line:
                heappop(active_steps)
            step = active_steps[0][1] if active_steps else call_steps.get(line)
            if step is None:
                step = {"kind": "CALL", "line": line, "end_line": line, "text": call["name"],
                        "reads": [], "writes": [], "calls": []}
                routine["steps"].append(step)
                call_steps[line] = step
            if call["name"] not in step["calls"]:
                step["calls"].append(call["name"])
        routine["steps"].sort(key=lambda step: step["line"])
    for routine in routines:
        del routine["_params"], routine["_owner"]


def _add_indirect_lineage(routines):
    by_id = {routine["id"]: routine for routine in routines}
    for routine in routines:
        reads, writes = set(), set()
        pending = deque(call["target_id"] for call in routine["calls"] if call.get("target_id"))
        visited = {routine["id"]}
        while pending:
            target_id = pending.popleft()
            if target_id in visited:
                continue
            visited.add(target_id)
            target = by_id[target_id]
            reads.update(target["reads"])
            writes.update(target["writes"])
            pending.extend(call["target_id"] for call in target["calls"] if call.get("target_id"))
        routine["transitive_reads"] = sorted(reads.difference(routine["reads"]))
        routine["transitive_writes"] = sorted(writes.difference(routine["writes"]))


def _table_index(routines, catalog, catalog_dependencies, catalog_definitions, budget):
    tables = {}

    def table_entry(name):
        return tables.setdefault(name, {"name": name, "read_by": [], "written_by": [],
                                        "read_via": [], "written_via": [], "read_steps": [], "write_steps": [],
                                        "object_dependencies": []})

    def add_dependency(name, dependency, kind, source):
        table_entry(name)["object_dependencies"].append({"name": dependency, "kind": kind, "source": source})
        table_entry(dependency)

    for name in catalog.visible:
        table_entry(name)

    for routine in routines:
        for source, target in (("reads", "read_by"), ("writes", "written_by"),
                               ("transitive_reads", "read_via"), ("transitive_writes", "written_via")):
            for name in routine[source]:
                table_entry(name)[target].append(routine["id"])
        for step_index, step in enumerate(routine["steps"]):
            location = {"routine_id": routine["id"], "step_index": step_index}
            sources = step.get("source_tables", [])
            existing_rows = step.get("target_reads", [])
            for name in step["reads"]:
                table_entry(name)["read_steps"].append({
                    **location, "existing_rows": name in existing_rows, "explicit": name in sources,
                })
            for name in step["writes"]:
                population = step["kind"] in _POPULATION_SQL and (
                    step["kind"] != "CREATE" or bool(sources or step.get("write_details")))
                write = {
                    **location, "populates": population, "sources": sources if population else [],
                    "filter_sources": [] if population else sources, "reads_target": name in existing_rows,
                }
                if aliases := step.get("write_synonyms", {}).get(name):
                    write["via_synonyms"] = aliases
                    for alias in aliases:
                        table_entry(alias)
                table_entry(name)["write_steps"].append(write)

    definition_inputs = defaultdict(set)
    for name, kind, sql, *owners in catalog_definitions:
        if kind not in _DEFINITION_KINDS:
            continue
        owner = owners[0] if owners else catalog.home_schema
        qualified = _catalog_name(owner, name)
        catalog.register(qualified, kind)
        entry = table_entry(qualified)
        if not sql:
            continue
        entry["definition"] = sql
        if len(sql) > MAX_SQL_SIZE or budget["count"] >= MAX_SQL_STATEMENTS or monotonic() >= budget["deadline"]:
            continue
        budget["count"] += 1
        sources, _, _, outputs, _ = _sql_lineage(sql, "SELECT")
        if outputs:
            entry["column_lineage"] = outputs
        for dependency in sorted({catalog.scoped_name(source, owner) for source in sources}):
            add_dependency(qualified, dependency, _DEFINITION_KINDS[kind], "definition")
            definition_inputs[qualified].add(catalog.resolve(dependency))

    catalog_edges = set()
    for name, kind, source_owner, source_name, source_kind, link, *owners in catalog_dependencies:
        if kind not in _DEFINITION_KINDS or not source_name:
            continue
        qualified = _catalog_name(owners[0] if owners else catalog.home_schema, name)
        dependency = _catalog_name(source_owner, source_name, link)
        catalog.register(qualified, kind)
        catalog.register(dependency, source_kind)
        edge = (qualified, dependency)
        if edge not in catalog_edges and catalog.resolve(dependency) not in definition_inputs.get(qualified, ()):
            catalog_edges.add(edge)
            add_dependency(qualified, dependency, _DEFINITION_KINDS[kind], "catalog")

    pending = deque(tables)
    seen = set(tables)
    while pending:
        name = pending.popleft()
        if target := catalog.alias_targets.get(name):
            add_dependency(name, target, "synonym", "catalog")
            if target not in seen:
                seen.add(target)
                pending.append(target)

    for name, entry in tables.items():
        entry["object_type"] = catalog.object_types.get(name, "RELATION")
        entry["from_catalog"] = name in catalog.object_types
    return [tables[name] for name in sorted(tables)]


def analyze_procedure_workspace(files, *, home_schema=None, schemas=(), private_synonyms=(), catalog_objects=(),
                                catalog_dependencies=(), catalog_definitions=(), catalog_columns=None,
                                catalog_type_methods=None):
    """Return routine lineage and upstream relations evidenced by SQL and Oracle."""
    documents, routines, diagnostics = [], [], []
    raw_calls = {}
    package_variables = defaultdict(set)
    if schemas and not home_schema:
        home_schema = schemas[0]
    catalog = _RelationCatalog(home_schema, catalog_objects, private_synonyms, schemas, catalog_columns)
    statement_count = 0
    budget = {"count": 0, "deadline": monotonic() + MAX_ANALYSIS_SECONDS, "limit_reported": False}
    for index, item in enumerate(files, 1):
        file = {"id": item.get("id") or f"file:{index}", "name": item["name"]}
        documents.append(file)
        parsed = parse_procedure_source(item["source"])
        diagnostics.extend(_diagnostic(file, warning["line"], warning["message"],
                                       warning.get("code", "procedure_source"))
                           for warning in parsed["warnings"])
        for unit in parsed["units"]:
            parts = _names(unit["name"])
            owner = parts[0] if len(parts) > 1 else home_schema
            unit_name = unit["name"]
            if schemas:
                # ALL_SOURCE usually omits the owner from the declaration.
                # Scope the unit once and retain any nested subprogram path.
                owner = item.get("owner") or owner
                unit_name = _catalog_name(owner, parts[-1])
            if unit.get("public_variables"):
                package_variables[_names(unit_name)].update(
                    _names(variable)[0] for variable in unit["public_variables"])
            for record in unit["routines"]:
                if len(routines) >= MAX_ROUTINES:
                    message = f"Only the first {MAX_ROUTINES:,} routine declarations and definitions were analyzed."
                    if not diagnostics or diagnostics[-1]["message"] != message:
                        diagnostics.append(_diagnostic(file, record["line"], message, "analysis_limit"))
                    break
                routine_id = f"routine:{len(routines) + 1}"
                steps = [_statement_step(statement, file, budget, diagnostics, owner if home_schema else None, catalog)
                         for statement in record["statements"]]
                statement_count += len(steps)
                steps.extend(_logic_step(item) for item in record["logic"])
                raw_calls[routine_id] = record["calls"]
                declaration = record["declaration_only"]
                routines.append({
                    "id": routine_id, "name": record["local_name"],
                    "qualified_name": unit_name + record["name"][len(unit["name"]):],
                    "kind": record["kind"], "unit_name": unit_name, "unit_kind": unit["kind"],
                    "file_id": file["id"], "file_name": file["name"],
                    "start_line": record["line"], "end_line": record["end_line"],
                    "signature": record.get("signature", ""),
                    "parameters": record.get("parameter_count"),
                    "_params": record.get("parameters", []), "_owner": owner,
                    "required_parameters": record.get("required_parameter_count"),
                    "declaration_only": declaration,
                    "locations": [{"file_id": file["id"], "file_name": file["name"], "line": record["line"],
                                   "kind": "Declaration" if declaration else "Implementation"}],
                    "reads": sorted({table for step in steps for table in step["reads"]}),
                    "writes": sorted({table for step in steps for table in step["writes"]}),
                    "steps": steps, "calls": [],
                })

    _link_calls(routines, raw_calls, diagnostics, catalog_mode=bool(schemas), package_variables=package_variables,
                types=_CallTypes(catalog_type_methods or {}))
    _add_indirect_lineage(routines)
    tables = _table_index(routines, catalog, catalog_dependencies, catalog_definitions, budget)
    return {"files": documents, "routines": routines, "tables": tables, "diagnostics": diagnostics,
            "home_schema": home_schema, **({"schemas": list(schemas)} if schemas else {}),
            "summary": {"files": len(documents), "routines": len(routines), "tables": len(tables),
                        "statements": statement_count}}
