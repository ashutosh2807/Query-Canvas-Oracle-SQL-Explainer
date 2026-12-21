"""Oracle SQL lineage extraction.

This module intentionally does *not* connect to Oracle. It parses SQL
statements and returns a JSON-serialisable directed multigraph that a
UI (for example Telerik) can render in its own preferred graph component.

The public entry point is :func:`analyze_oracle_sql`.
"""

from __future__ import annotations

import base64
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from typing import Any, Iterable, Mapping, Sequence

import sqlglot
from sqlglot import exp
from sqlglot.dialects.oracle import Oracle
from sqlglot.errors import ParseError
from sqlglot.tokens import TokenType


class OracleLineageDialect(Oracle):
    """Accept numbered Oracle binds without rewriting literals, comments or SQL."""

    class Parser(Oracle.Parser):
        COLON_PLACEHOLDER_TOKENS = Oracle.Parser.COLON_PLACEHOLDER_TOKENS | {TokenType.NUMBER}


LINEAGE_SCHEMA_VERSION = "1.0"
_PARTITION_MARKER_RE = re.compile(r"^\s*QC_ORACLE_PARTITION_BY:([A-Za-z0-9_=-]+)\s*$")
_PARTITION_BY_START_RE = re.compile(r"\bPARTITION\s+BY\s*\(", re.IGNORECASE)
_ORACLE_BARE_IDENTIFIER_RE = re.compile(r"[A-Za-z][A-Za-z0-9_$#]*")
_PROJECTION_INPUT_KINDS = {"DERIVES_FROM", "SET_DERIVES_FROM", "SCALAR_SUBQUERY_DERIVES_FROM"}
_DEEP_ANALYSIS_TIMEOUT = 10
_DEEP_ANALYSIS_MAX_SQL = 100_000
_DEEP_ANALYSIS_SLOTS = threading.BoundedSemaphore(2)


def _mask_sql_literals_and_comments(sql: str) -> str:
    """Blank literals/comments while keeping offsets and SQL punctuation stable."""
    masked = list(sql)

    def blank(start: int, end: int) -> None:
        for position in range(start, end):
            if masked[position] not in "\r\n":
                masked[position] = " "

    index = 0
    length = len(sql)
    while index < length:
        if sql.startswith("--", index):
            end = index + 2
            while end < length and sql[end] not in "\r\n":
                end += 1
            blank(index, end)
            index = end
            continue
        if sql.startswith("/*", index):
            close = sql.find("*/", index + 2)
            end = length if close < 0 else close + 2
            blank(index, end)
            index = end
            continue
        if sql[index] in "qQ" and index + 2 < length and sql[index + 1] == "'":
            opener = sql[index + 2]
            closer = {"[": "]", "{": "}", "(": ")", "<": ">"}.get(opener, opener)
            close = sql.find(closer + "'", index + 3)
            end = length if close < 0 else close + 2
            blank(index, end)
            index = end
            continue
        if sql[index] in "'\"`":
            quote = sql[index]
            end = index + 1
            while end < length:
                if sql[end] == quote:
                    if end + 1 < length and sql[end + 1] == quote:
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
            blank(index, end)
            index = end
            continue
        index += 1

    return "".join(masked)


def _prepare_oracle_partitioned_outer_joins(sql: str) -> str:
    """Preserve Oracle's PARTITION BY outer-join clause through SQLGlot parsing.

    SQLGlot parses the join itself but currently rejects Oracle's
    ``table PARTITION BY (...) RIGHT OUTER JOIN`` modifier. Replace only that
    modifier with a private comment marker, which is attached to the source
    alias in SQLGlot's AST and restored as lineage metadata after parsing.
    """
    masked = _mask_sql_literals_and_comments(sql)
    replacements: list[tuple[int, int, str]] = []

    for match in _PARTITION_BY_START_RE.finditer(masked):
        opening = masked.find("(", match.start(), match.end())
        depth = 0
        closing = None
        for position in range(opening, len(masked)):
            if masked[position] == "(":
                depth += 1
            elif masked[position] == ")":
                depth -= 1
                if depth == 0:
                    closing = position
                    break
        if closing is None:
            continue

        following = masked[closing + 1:]
        if not re.match(
            r"\s+(?:(?:LEFT|RIGHT|FULL)\s+(?:OUTER\s+)?JOIN\b)",
            following,
            re.IGNORECASE,
        ):
            continue

        keys = sql[opening + 1:closing].strip()
        encoded_keys = base64.urlsafe_b64encode(keys.encode("utf-8")).decode("ascii")
        marker = f"/* QC_ORACLE_PARTITION_BY:{encoded_keys} */"
        replacements.append((match.start(), closing + 1, marker))

    for start, end, marker in reversed(replacements):
        sql = sql[:start] + marker + sql[end:]
    return sql


def _restore_oracle_partition_metadata(statements: Sequence[exp.Expression]) -> None:
    """Move private parse markers into AST metadata and hide them from SQL text."""
    for statement in statements:
        for table in statement.find_all(exp.Table):
            comment_owners = [table]
            if table.args.get("alias") is not None:
                comment_owners.append(table.args["alias"])
            for owner in comment_owners:
                comments = list(owner.comments or [])
                retained_comments = []
                for comment in comments:
                    marker = _PARTITION_MARKER_RE.fullmatch(comment or "")
                    if not marker:
                        retained_comments.append(comment)
                        continue
                    try:
                        keys = base64.urlsafe_b64decode(marker.group(1).encode("ascii")).decode("utf-8")
                    except (ValueError, UnicodeDecodeError):
                        retained_comments.append(comment)
                        continue
                    table.meta["oracle_partition_by"] = keys
                owner.comments = retained_comments or None


def analyze_oracle_sql(
    sql: str,
    schema: Mapping[str, Sequence[str]] | None = None,
    *,
    oracle_catalog: Mapping[tuple[str | None, str], Sequence[str]] | None = None,
    plsql_variables: Iterable[str] = (),
    include_ast: bool = False,
    include_lineage_paths: bool = True,
) -> dict[str, Any]:
    """Return Oracle SQL lineage as JSON-serialisable dictionaries.

    Args:
        sql: One or more supported Oracle SQL statements.
        schema: Optional table-to-columns map.  It lets the analyzer resolve
            otherwise ambiguous unqualified columns.  Keys may be
            ``TABLE``, ``SCHEMA.TABLE`` or ``CATALOG.SCHEMA.TABLE``.
        oracle_catalog: Exact (owner, table) identifiers mapped to visible
            column names in Oracle projection order. An unqualified object
            uses None as its owner. This analyzer never performs the lookup.
        plsql_variables: Oracle identifiers declared in the surrounding PL/SQL scope.
        include_ast: Include SQLGlot's AST dump.  Normally leave this off;
            it is useful only when diagnosing parsing problems.
        include_lineage_paths: Enumerate complete paths in addition to the set
            of source columns. Disable for consumers that only show the sources.

    Returns:
        A dictionary whose ``graph`` member contains ``nodes`` and ``edges``.
        Every item is JSON serialisable and every edge has a unique ``id``.
        Syntax errors are returned as ``success=False`` rather than raised.
    """

    return OracleLineageAnalyzer(schema=schema, oracle_catalog=oracle_catalog, plsql_variables=plsql_variables).analyze(
        sql, include_ast=include_ast, include_lineage_paths=include_lineage_paths
    )


def lineage_to_networkx(lineage: Mapping[str, Any]):
    """Convert a successful lineage response into ``networkx.MultiDiGraph``.

    ``networkx`` is deliberately imported here, so JSON-only consumers do not
    need it installed.  Edge IDs become MultiDiGraph keys.
    """

    try:
        import networkx as nx
    except ImportError as error:  # pragma: no cover - depends on deployment
        raise RuntimeError(
            "networkx is optional. Install it with: pip install networkx"
        ) from error

    graph_data = lineage.get("graph")
    if not lineage.get("success") or not isinstance(graph_data, Mapping):
        raise ValueError("lineage_to_networkx requires a successful lineage result")

    graph = nx.MultiDiGraph()
    for node in graph_data.get("nodes", []):
        attributes = {key: value for key, value in node.items() if key != "id"}
        graph.add_node(node["id"], **attributes)
    for edge in graph_data.get("edges", []):
        attributes = {
            key: value for key, value in edge.items() if key not in {"id", "source", "target"}
        }
        graph.add_edge(edge["source"], edge["target"], key=edge["id"], **attributes)
    return graph


@dataclass(frozen=True)
class _Source:
    """A relation available in one query block."""

    relation_id: str
    alias: str
    relation_name: str
    kind: str
    query_id: str | None = None
    alias_key: str = ""

    @property
    def lookup_alias(self) -> str:
        return self.alias_key or self.alias.upper()


def _oracle_identifier(identifier: exp.Expression | None) -> str | None:
    if isinstance(identifier, exp.Identifier):
        return identifier.name if identifier.quoted else identifier.name.upper()
    return None


class OracleLineageAnalyzer:
    """Stateful implementation behind :func:`analyze_oracle_sql`.

    Instantiate a fresh analyzer per report.  The output is intentionally
    relation-first: it stays useful even when a report omits aliases, uses
    ``SELECT *``, or its physical column metadata is not available.
    """

    def __init__(
        self,
        schema: Mapping[str, Sequence[str]] | None = None,
        *,
        oracle_catalog: Mapping[tuple[str | None, str], Sequence[str]] | None = None,
        plsql_variables: Iterable[str] = (),
    ) -> None:
        self.schema = {
            self._normalise_name(name): {str(column).upper() for column in columns}
            for name, columns in (schema or {}).items()
        }
        self.oracle_catalog = oracle_catalog or {}
        self.plsql_variables = frozenset(plsql_variables)
        self._reset()

    def analyze(
        self, sql: str, *, include_ast: bool = False, include_lineage_paths: bool = True
    ) -> dict[str, Any]:
        """Parse *sql* and construct the graph."""

        try:
            return self._analyze(sql, include_ast=include_ast, include_lineage_paths=include_lineage_paths)
        except RecursionError:
            return self._retry_deep_analysis(sql, include_ast, include_lineage_paths)

    def _analyze(
        self, sql: str, *, include_ast: bool = False, include_lineage_paths: bool = True
    ) -> dict[str, Any]:
        self._reset()
        try:
            parse_sql = _prepare_oracle_partitioned_outer_joins(sql)
            statements = sqlglot.parse(parse_sql, read=OracleLineageDialect)
        except ParseError as error:
            return self._parse_error(sql, error)

        statements = [tree for tree in statements if tree is not None and not isinstance(tree, exp.Semicolon)]
        if not statements:
            return self._parse_error(sql, ValueError("No SQL statement was supplied"))
        _restore_oracle_partition_metadata(statements)

        try:
            statement_records = [self._analyze_statement(tree, index) for index, tree in enumerate(statements, 1)]
            column_lineage = self._column_lineage(
                [statement["result_id"] for statement in statement_records if statement.get("result_id")],
                include_paths=include_lineage_paths,
            )
        except ValueError as error:
            return self._parse_error(sql, error)
        except RecursionError:
            raise
        except Exception as error:
            # Parsing can succeed even if an unusual expression is not yet
            # represented by this lineage model. Return a useful response
            # instead of letting a reporting UI fail with a 500.
            return {
                "success": False,
                "dialect": "oracle",
                "sql": sql,
                "error": f"Lineage extraction failed: {type(error).__name__}: {error}",
                "warnings": self._warnings,
            }

        result: dict[str, Any] = {
            "success": True,
            "schema_version": LINEAGE_SCHEMA_VERSION,
            "dialect": "oracle",
            "sql": sql,
            "normalized_sql": ";\n".join(statement["sql"] for statement in statement_records),
            "root_query_id": statement_records[0].get("root_query_id"),
            "statements": statement_records,
            "bind_variables": sorted({
                bind.sql(dialect="oracle")
                for tree in statements
                for bind in tree.find_all(exp.Placeholder, exp.Parameter)
            }),
            "summary": self._summary(),
            "query_blocks": self._query_blocks,
            "column_lineage": column_lineage,
            "graph": {
                "directed": True,
                "multigraph": True,
                "nodes": list(self._nodes.values()),
                "edges": self._edges,
            },
            "warnings": self._warnings,
        }
        if include_ast:
            result["ast"] = statements[0].dump() if len(statements) == 1 else [tree.dump() for tree in statements]
        return result

    def _retry_deep_analysis(
        self, sql: str, include_ast: bool, include_lineage_paths: bool
    ) -> dict[str, Any]:
        """Give deep SQL one bounded attempt in a separate Python interpreter."""
        depth_error = "The Oracle analyzer could not process this depth of nesting."
        if len(sql) > _DEEP_ANALYSIS_MAX_SQL:
            return self._parse_error(sql, ValueError(depth_error))
        if not _DEEP_ANALYSIS_SLOTS.acquire(blocking=False):
            return self._parse_error(
                sql, ValueError("Deep SQL analysis is busy. Try again shortly.")
            )
        try:
            request = json.dumps({
                "sql": sql,
                "schema": {table: sorted(columns) for table, columns in self.schema.items()},
                "oracle_catalog": [[owner, table, list(columns)]
                                   for (owner, table), columns in self.oracle_catalog.items()],
                "plsql_variables": sorted(self.plsql_variables),
                "include_ast": include_ast,
                "include_lineage_paths": include_lineage_paths,
            }).encode("utf-8")
            worker = Path(__file__).with_name("_oracle_deep_worker.py").resolve()
            result = subprocess.run(
                [sys.executable, str(worker)],
                input=request,
                capture_output=True,
                check=True,
                timeout=_DEEP_ANALYSIS_TIMEOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            return self._parse_error(sql, ValueError("Deep SQL analysis reached its time limit."))
        except (OSError, subprocess.CalledProcessError, ValueError):
            return self._parse_error(sql, ValueError(depth_error))
        finally:
            _DEEP_ANALYSIS_SLOTS.release()

    def _analyze_statement(self, tree: exp.Expression, position: int) -> dict[str, Any]:
        sql = tree.sql(dialect="oracle")
        query = self._unwrap_query(tree)
        if self._is_query(query):
            root_query_id = self._analyze_query(
                query, visible_ctes={}, outer_sources={}, name="report", parent_query_id=None,
                rendered_sql=sql if query is tree else None,
            )
            result_id = self._add_node(
                "result", "Report result", name="report",
                columns=self._query_output_columns.get(root_query_id, []),
            )
            self._add_edge(root_query_id, result_id, "PRODUCES", role="report_result")
            self._materialize_query_outputs(root_query_id, result_id)
            return {
                "kind": "SELECT", "position": position, "sql": sql, "root_query_id": root_query_id,
                "result_id": result_id, "source_relation_ids": [], "operations": [],
            }

        create_kind = str(tree.args.get("kind") or "").upper() if isinstance(tree, exp.Create) else ""
        if create_kind == "INDEX" and isinstance(tree.this, exp.Index):
            return self._analyze_index(tree, position, sql)
        create_query = (
            create_kind in {"TABLE", "VIEW"} and self._is_query(self._unwrap_query(tree.expression))
        )
        if not isinstance(tree, (exp.Insert, exp.Merge, exp.Update, exp.Delete)) and not create_query:
            raise ValueError(f"Statement {position} ({tree.key.upper()}) is unsupported for Oracle analysis.")

        kind = f"CREATE {create_kind}" if create_query else tree.key.upper()
        target = tree.this
        target_column_nodes = []
        if isinstance(target, exp.Schema):
            target_column_nodes.extend(target.expressions)
            target = target.this
        if not isinstance(target, exp.Table):
            raise ValueError(f"Statement {position} ({kind}) requires a named table target for Oracle analysis.")

        target_id = self._table_relation(target)
        target_source = _Source(
            target_id, target.alias_or_name, target.name, "table", alias_key=self._source_alias_key(target),
        )
        statement_id = self._add_node("statement", kind, statement_type=kind, position=position, sql=sql)
        self._add_edge(statement_id, target_id, "WRITES_TO", operation=kind)
        ctes = self._analyze_ctes(tree.args.get("with_"), {}, {}, None)
        sources = []
        operations = []
        root_query_id = None
        aliases = {target_source.lookup_alias: target_source}

        writes_new_rows = isinstance(tree, exp.Insert) or create_query
        if writes_new_rows:
            payload = self._unwrap_query(tree.expression)
            if self._is_query(payload):
                root_query_id = self._analyze_query(
                    payload, visible_ctes=ctes, outer_sources={}, name="write_source", parent_query_id=None,
                )
                self._add_edge(root_query_id, statement_id, "PROVIDES_ROWS")
            elif isinstance(payload, exp.Values):
                operations.append({"label": "VALUES", "detail": payload.sql(dialect="oracle")})
            elif tree.args.get("default"):
                operations.append({"label": "DEFAULT VALUES", "detail": "DEFAULT VALUES"})
            else:
                raise ValueError(f"Statement {position} (INSERT) has an unsupported row source.")
        elif isinstance(tree, exp.Merge):
            using = tree.args.get("using")
            if not isinstance(using, (exp.Table, exp.Subquery)) or (
                isinstance(using, exp.Subquery) and not self._is_query(self._unwrap_query(using))
            ):
                raise ValueError(f"Statement {position} (MERGE) has an unsupported USING source.")
            source = self._register_source(using, query_id=None, visible_ctes=ctes, outer_sources={}, source_index=1)
            if isinstance(using, exp.Subquery):
                root_query_id = source.query_id
                self._add_edge(root_query_id, statement_id, "PROVIDES_ROWS")
            sources.append(source.relation_id)
            aliases[source.lookup_alias] = source
            condition = tree.args.get("on")
            if condition is not None:
                conditions = condition.sql(dialect="oracle")
                operations.append({"label": "MATCH · ON", "detail": conditions})
                self._references(condition, alias_map=aliases, current_sources=[target_source, source])
                matched = self._comparison_pairs(condition, aliases, [target_source, source], allow_or=True)
                if matched:
                    self._add_edge(
                        target_id, source.relation_id, "JOIN", join_id=f"{statement_id}:match", join_type="MERGE MATCH",
                        condition=conditions, left_alias=target_source.alias, right_alias=source.alias,
                    )
            whens = tree.args.get("whens")
            for when in whens.expressions if whens else []:
                action = when.args.get("then")
                if isinstance(action, exp.Insert) and isinstance(action.this, exp.Tuple):
                    target_column_nodes.extend(action.this.expressions)
                    if action.expression is not None:
                        self._references(action.expression, alias_map=aliases, current_sources=[target_source, source])
                elif isinstance(action, exp.Update):
                    target_column_nodes.extend(self._assignment_targets(action))
                    for assignment in action.expressions:
                        self._references(assignment, alias_map=aliases, current_sources=[target_source, source])
                if when.args.get("condition") is not None:
                    self._references(when.args["condition"], alias_map=aliases, current_sources=[target_source, source])
        else:
            # UPDATE and DELETE read the target's current rows. Keep those
            # reads on the statement graph so the view can distinguish them
            # from the rows written back to the target.
            if tree.args.get("from_") or tree.args.get("using") or tree.args.get("tables"):
                raise ValueError(f"Statement {position} ({kind}) has unsupported additional table sources.")
            if isinstance(tree, exp.Update):
                target_column_nodes.extend(self._assignment_targets(tree))
                for assignment in tree.expressions:
                    self._references(assignment, alias_map=aliases, current_sources=[target_source])
            where = tree.args.get("where")
            if where is not None:
                operations.append({"label": "FILTER · WHERE", "detail": where.this.sql(dialect="oracle")})
                self._references(where, alias_map=aliases, current_sources=[target_source])

        if not writes_new_rows:
            self._add_edge(target_id, statement_id, "READS_EXISTING_ROWS", operation=kind)
        for source_id in sources:
            self._add_edge(source_id, statement_id, "READS_FROM")

        subquery_ids = []
        for nested in self._direct_subqueries(tree):
            if id(nested) in self._handled_query_expressions:
                continue
            nested_id = self._analyze_query(
                nested, visible_ctes=ctes, outer_sources=aliases,
                name=f"{kind.lower()}_subquery", parent_query_id=None,
            )
            subquery_ids.append(nested_id)
            self._add_edge(nested_id, statement_id, "STATEMENT_SUBQUERY")

        target_columns = []
        catalog_backed = target_id in self._column_names_by_key
        for column in target_column_nodes:
            column_id = self._source_column_node(column, target_source)
            target_columns.append(self._nodes[column_id]["name"] if catalog_backed else column.name)
        target_columns = self._ordered_unique(target_columns)
        operations.append({"label": kind, "detail": sql})
        return {
            "id": statement_id, "kind": kind, "position": position, "sql": sql,
            "root_query_id": root_query_id, "target_relation_id": target_id, "target_columns": target_columns,
            "source_relation_ids": sources, "subquery_ids": subquery_ids, "operations": operations,
        }

    def _analyze_index(self, tree: exp.Create, position: int, sql: str) -> dict[str, Any]:
        index = tree.this
        table = index.args.get("table")
        params = index.args.get("params")
        keys = params.args.get("columns") if params else None
        if not isinstance(table, exp.Table) or not index.this or not keys:
            raise ValueError(f"Statement {position} requires a named index, table and index keys.")
        kind = "CREATE UNIQUE INDEX" if tree.args.get("unique") else "CREATE INDEX"
        name = index.this.sql(dialect="oracle")
        relation_id = self._table_relation(table)
        source = _Source(relation_id, table.alias_or_name, table.name, "table")
        statement_id = self._add_node("statement", kind, statement_type=kind, position=position, sql=sql)
        self._add_edge(relation_id, statement_id, "INDEX_ON")
        inputs = []
        for key_position, key in enumerate(keys, 1):
            for column in key.find_all(exp.Column):
                node_id = self._source_column_node(column, source)
                self._add_edge(node_id, statement_id, "INDEX_KEY", position=key_position)
                inputs.append({"column_node_id": node_id})
        return {
            "id": statement_id, "kind": kind, "position": position, "sql": sql,
            "source_relation_ids": [relation_id], "root_query_id": None,
            "operations": [{"label": f"{kind} · {name}", "detail": sql, "source_columns": inputs}],
        }

    @staticmethod
    def _assignment_targets(update: exp.Update) -> list[exp.Column]:
        return [assignment.this for assignment in update.expressions if isinstance(assignment.this, exp.Column)]

    def _reset(self) -> None:
        self._nodes: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._edges: list[dict[str, Any]] = []
        self._projection_inputs: dict[str, list[str]] = {}
        self._query_blocks: list[dict[str, Any]] = []
        self._warnings: list[dict[str, str]] = []
        self._warning_keys: set[tuple[str, str]] = set()
        self._node_counts: dict[str, int] = {}
        self._edge_count = 0
        self._query_count = 0
        self._filter_count = 0
        self._join_count = 0
        self._table_nodes: dict[tuple[str | None, str | None, str, str | None], str] = {}
        self._relation_columns: dict[str, list[str]] = {}
        self._column_names_by_key: dict[str, dict[str, str]] = {}
        self._query_output_columns: dict[str, list[str]] = {}
        self._query_output_nodes: dict[str, list[dict[str, Any]]] = {}
        self._relation_column_nodes: dict[tuple[str, str | int], str] = {}
        self._row_dependency_nodes: dict[str, str] = {}
        self._oracle_pseudocolumn_nodes: dict[str, str] = {}
        self._expression_value_nodes: dict[tuple[str, str], str] = {}
        self._unresolved_column_nodes: dict[tuple[str, str | None, tuple[str, ...]], str] = {}
        self._query_info_by_id: dict[str, dict[str, Any]] = {}
        self._subquery_consumers: dict[int, list[dict[str, Any]]] = {}
        self._case_ids: dict[int, str] = {}
        self._handled_query_expressions: set[int] = set()

    @staticmethod
    def _normalise_name(name: str) -> str:
        return ".".join(part.strip('"').upper() for part in str(name).split("."))

    @staticmethod
    def _source_alias_key(source: exp.Expression) -> str:
        alias = source.args.get("alias")
        identifier = alias.this if isinstance(alias, exp.TableAlias) else None
        if not isinstance(identifier, exp.Identifier) and isinstance(source, exp.Table):
            identifier = source.this
        return _oracle_identifier(identifier) or ""

    @staticmethod
    def _table_link(table: exp.Table) -> str | None:
        alias = table.args.get("alias")
        # SQLGlot represents a link immediately following a quoted table as
        # a parameter in the alias position. An unquoted link is part of an
        # identifier, and an @ inside an identifier's quotes is literal.
        if isinstance(alias, exp.TableAlias) and isinstance(alias.this, exp.Parameter):
            return alias.this.sql(dialect="oracle")
        if any(
            isinstance(part, exp.Identifier) and not part.quoted and "@" in part.name
            for part in (table.this, table.args.get("db"), table.args.get("catalog"))
        ):
            return ""
        return None

    @staticmethod
    def _is_query(expression: exp.Expression | None) -> bool:
        return isinstance(expression, (exp.Select, exp.SetOperation))

    def _parse_error(self, sql: str, error: Exception) -> dict[str, Any]:
        return {
            "success": False,
            "schema_version": LINEAGE_SCHEMA_VERSION,
            "dialect": "oracle",
            "sql": sql,
            "error": str(error),
            "warnings": self._warnings,
        }

    def _next_id(self, prefix: str) -> str:
        self._node_counts[prefix] = self._node_counts.get(prefix, 0) + 1
        return f"{prefix}:{self._node_counts[prefix]}"

    def _add_node(self, kind: str, label: str, **attributes: Any) -> str:
        node_id = self._next_id(kind)
        node = {"id": node_id, "kind": kind, "label": label, **attributes}
        self._nodes[node_id] = node
        return node_id

    def _add_edge(self, source: str, target: str, kind: str, **attributes: Any) -> str:
        self._edge_count += 1
        edge_id = f"edge:{self._edge_count}"
        self._edges.append(
            {"id": edge_id, "source": source, "target": target, "kind": kind, **attributes}
        )
        if kind in _PROJECTION_INPUT_KINDS:
            self._projection_inputs.setdefault(target, []).append(source)
        return edge_id

    def _add_warning(self, code: str, message: str) -> None:
        key = (code, message)
        if key not in self._warning_keys:
            self._warning_keys.add(key)
            self._warnings.append({"code": code, "message": message})

    def _table_relation(self, table: exp.Table) -> str:
        catalog = table.catalog or None
        database = table.db or None
        name = table.name
        catalog_key = _oracle_identifier(table.args.get("catalog"))
        owner_key = _oracle_identifier(table.args.get("db"))
        name_key = _oracle_identifier(table.this)
        link = self._table_link(table)
        key = (
            catalog_key or (catalog.upper() if catalog else None),
            owner_key or (database.upper() if database else None),
            name_key or name.upper(),
            link.upper() if link is not None else None,
        )
        existing = self._table_nodes.get(key)
        if existing:
            return existing

        qualified_name = ".".join(part for part in (catalog, database, name + (link or "")) if part)
        table_id = self._add_node(
            "table",
            qualified_name,
            catalog=catalog,
            schema=database,
            table=name,
            sql=table.sql(dialect="oracle"),
        )
        self._table_nodes[key] = table_id
        if (
            not table.args.get("catalog") and (not table.args.get("db") or owner_key)
            and name_key and link is None
        ):
            lookup = (owner_key, name_key)
            self._nodes[table_id]["catalog_lookup"] = list(lookup)
            columns = self.oracle_catalog.get(lookup)
            if columns is not None:
                known_columns = list(columns)
                self._nodes[table_id]["columns"] = known_columns
                self._relation_columns[table_id] = known_columns
                self._column_names_by_key[table_id] = {column: column for column in columns}
                return table_id
        self._relation_columns[table_id] = self._schema_columns(catalog, database, name)
        return table_id

    def _schema_columns(
        self, catalog: str | None, database: str | None, table: str
    ) -> list[str]:
        candidates = [
            ".".join(part for part in (catalog, database, table) if part),
            ".".join(part for part in (database, table) if part),
            table,
        ]
        for candidate in candidates:
            columns = self.schema.get(self._normalise_name(candidate))
            if columns is not None:
                return sorted(columns)
        return []

    def _relation_column_node(
        self, relation_id: str, column: str, *, lookup_key: str | None = None, position: int | None = None,
    ) -> str:
        """Return the graph node for one concrete relation column.

        A table only obtains column nodes that the SQL actually references, so
        a report with a large physical table definition does not create a huge
        graph. CTE/result columns are created when their SELECT output is
        materialised.
        """

        key = (relation_id, position if position is not None else lookup_key or column.upper())
        existing = self._relation_column_nodes.get(key)
        if existing:
            return existing

        relation = self._nodes[relation_id]
        relation_name = relation.get("name") or relation.get("label") or relation_id
        column_kind = "relation_column"
        if relation["kind"] == "table":
            column_kind = "source_wildcard" if column == "*" else "source_column"
        column_id = self._add_node(
            column_kind,
            f"{relation_name}.{column}",
            relation_id=relation_id,
            relation_kind=relation["kind"],
            relation_name=relation_name,
            name=column,
        )
        self._relation_column_nodes[key] = column_id
        self._add_edge(relation_id, column_id, "HAS_COLUMN")
        return column_id

    def _row_dependency_node(self, relation_id: str) -> str:
        """Return the row-set dependency node used by row-sensitive expressions.

        ``COUNT(*)`` depends on how many rows survive the query's FROM/WHERE
        stages, not on a fictional physical column named ``*``.
        """

        existing = self._row_dependency_nodes.get(relation_id)
        if existing:
            return existing
        relation = self._nodes[relation_id]
        relation_name = relation.get("name") or relation.get("label") or relation_id
        node_id = self._add_node(
            "row_set",
            f"{relation_name} rows",
            relation_id=relation_id,
            relation_kind=relation["kind"],
            relation_name=relation_name,
            dependency_type="ROW",
        )
        self._row_dependency_nodes[relation_id] = node_id
        self._add_edge(relation_id, node_id, "HAS_ROW_SET")
        return node_id

    def _materialize_query_outputs(
        self,
        query_id: str,
        relation_id: str,
        column_names: Sequence[str] | None = None,
        column_keys: Sequence[str] | None = None,
    ) -> None:
        """Connect a query's projections to its CTE/subquery/result columns."""

        output_nodes = self._query_output_nodes.get(query_id, [])
        resolved_names = list(column_names or self._query_output_columns.get(query_id, []))
        if len(resolved_names) != len(output_nodes):
            self._add_warning(
                "output_column_count_mismatch",
                f"Query {query_id} has {len(output_nodes)} outputs but relation {relation_id} declares "
                f"{len(resolved_names)} columns.",
            )
        positional = self._nodes[relation_id]["kind"] == "result"
        names_by_key: dict[str, str] = {}
        for index, output in enumerate(output_nodes):
            column_name = resolved_names[index] if index < len(resolved_names) else output["name"]
            if column_keys and index < len(column_keys):
                lookup_key = column_keys[index]
            elif column_names is None:
                lookup_key = output.get("lookup_key") or column_name.upper()
            else:
                lookup_key = column_name.upper()
            names_by_key.setdefault(lookup_key, column_name)
            relation_column_id = self._relation_column_node(
                relation_id, column_name, lookup_key=lookup_key if self.oracle_catalog else None,
                position=index + 1 if positional else None,
            )
            self._add_edge(
                output["id"],
                relation_column_id,
                "MATERIALIZES",
                source_query_id=query_id,
                position=index + 1,
            )
            # This edge is the UI-friendly, collapsed form of
            # source-column -> query projection -> relation-column. Keeping
            # both forms gives callers a choice between a compact lineage
            # canvas and a detailed transformation graph.
            for source_id in self._projection_inputs.get(output["id"], ()):
                self._add_edge(
                    source_id,
                    relation_column_id,
                    "COLUMN_LINEAGE",
                    via_output_column_id=output["id"],
                    source_query_id=query_id,
                    position=index + 1,
                )
        self._relation_columns[relation_id] = resolved_names
        self._nodes[relation_id]["columns"] = resolved_names
        if self.oracle_catalog and not positional:
            self._column_names_by_key[relation_id] = names_by_key

    def _column_lineage(
        self, result_ids: Sequence[str], *, include_paths: bool
    ) -> list[dict[str, Any]]:
        """Resolve each report output back to its leaf columns.

        The graph itself contains every intermediate CTE column. This compact
        view is useful for a table/grid beside the graph and is deliberately
        computed from graph edges rather than from a second lineage algorithm.
        """

        incoming: dict[str, list[dict[str, Any]]] = {}
        direct_incoming: dict[str, list[dict[str, Any]]] = {}
        lineage_kinds = _PROJECTION_INPUT_KINDS | {"MATERIALIZES"}
        for edge in self._edges:
            if edge["kind"] in lineage_kinds:
                incoming.setdefault(edge["target"], []).append(edge)
            if include_paths and edge["kind"] == "COLUMN_LINEAGE":
                direct_incoming.setdefault(edge["target"], []).append(edge)

        def trace(
            root: str, reverse_edges: Mapping[str, list[dict[str, Any]]], record_paths: bool
        ) -> tuple[list[str], list[list[str]]]:
            leaves: dict[str, None] = {}
            paths: list[list[str]] = []
            route: list[str] = []
            active: set[str] = set()
            visited: set[str] = set()
            pending = [(root, False)]
            while pending:
                node_id, exiting = pending.pop()
                if exiting:
                    route.pop()
                    active.remove(node_id)
                    continue
                parents = reverse_edges.get(node_id)
                if node_id in active or not parents:
                    if node_id in active:
                        self._add_warning("column_lineage_cycle", f"Cycle detected while tracing {node_id}.")
                    leaves[node_id] = None
                    if record_paths:
                        paths.append([node_id, *reversed(route)])
                    continue
                if not record_paths and node_id in visited:
                    continue
                visited.add(node_id)
                route.append(node_id)
                active.add(node_id)
                pending.append((node_id, True))
                pending.extend((edge["source"], False) for edge in reversed(parents))
            return list(leaves), paths

        lineage: list[dict[str, Any]] = []
        for result_id, position, column in (
            (result_id, position, column)
            for result_id in result_ids
            for position, column in enumerate(self._nodes[result_id].get("columns", []), 1)
        ):
            column_id = self._relation_column_nodes.get((result_id, position))
            if not column_id:
                continue
            leaf_ids, paths = trace(column_id, incoming, include_paths)
            item: dict[str, Any] = {
                "output": column,
                "output_column_id": column_id,
                "base_sources": [
                    {
                        "id": leaf_id,
                        "label": self._nodes[leaf_id]["label"],
                        "kind": self._nodes[leaf_id]["kind"],
                    }
                    for leaf_id in leaf_ids
                ],
            }
            if include_paths:
                item["paths"] = paths
                _, item["relation_paths"] = trace(column_id, direct_incoming, True)
            lineage.append(item)
        return lineage

    def _analyze_query(
        self,
        query: exp.Expression,
        *,
        visible_ctes: Mapping[str, str],
        outer_sources: Mapping[str, _Source],
        name: str | None,
        parent_query_id: str | None,
        subquery_context: str | None = None,
        rendered_sql: str | None = None,
    ) -> str:
        """Analyze a Select/SetOperation and return its query-block node ID."""

        self._handled_query_expressions.add(id(query))
        self._query_count += 1
        query_id = f"query:{self._query_count}"
        query_type = "SELECT" if isinstance(query, exp.Select) else query.key.upper()
        label = name or f"{query_type.lower()}_{self._query_count}"
        rendered_sql = rendered_sql if rendered_sql is not None else query.sql(dialect="oracle")
        query_node = {
            "id": query_id,
            "kind": "query_block",
            "label": label,
            "query_type": query_type,
            "sql": rendered_sql,
            "parent_query_id": parent_query_id,
            "subquery_context": subquery_context,
        }
        self._nodes[query_id] = query_node

        query_info: dict[str, Any] = {
            "id": query_id,
            "name": label,
            "type": query_type,
            "sql": rendered_sql,
            "sources": [],
            "from_syntax": [],
            "joins": [],
            "filters": [],
            "select_items": [],
            "group_by": [],
            "order_by": [],
            "windows": [],
            "case_expressions": [],
            "source_modifiers": [],
            "set_operation": None,
            "correlations": [],
            "has_with": bool(query.args.get("with_")),
        }
        self._query_blocks.append(query_info)
        self._query_info_by_id[query_id] = query_info

        local_ctes = self._analyze_ctes(query.args.get("with_"), visible_ctes, outer_sources, query_id)

        if isinstance(query, exp.SetOperation):
            self._analyze_set_operation(
                query,
                query_id=query_id,
                query_info=query_info,
                visible_ctes=local_ctes,
                outer_sources=outer_sources,
            )
        elif isinstance(query, exp.Select):
            self._analyze_select(
                query,
                query_id=query_id,
                query_info=query_info,
                visible_ctes=local_ctes,
                outer_sources=outer_sources,
                subquery_context=subquery_context,
            )
        else:  # Defensive: _is_query keeps this unreachable today.
            self._add_warning("unsupported_query", f"Unsupported query node {type(query).__name__}")

        return query_id

    def _analyze_ctes(
        self,
        with_clause: exp.With | None,
        visible_ctes: Mapping[str, str],
        outer_sources: Mapping[str, _Source],
        parent_query_id: str | None,
    ) -> Mapping[str, str]:
        if not with_clause:
            return visible_ctes
        local_ctes = dict(visible_ctes)
        for cte in with_clause.expressions:
            cte_name, cte_columns = self._cte_name_and_columns(cte)
            cte_id = self._add_node(
                "cte",
                cte_name,
                name=cte_name,
                declared_columns=cte_columns,
                sql=cte.sql(dialect="oracle"),
            )
            # A CTE can reference preceding CTEs and outer CTEs. Its own
            # name is not injected until its definition is analysed.
            cte_query = self._unwrap_query(cte.this)
            if cte_query is None:
                self._add_warning(
                    "unsupported_cte",
                    f"CTE {cte_name!r} does not contain a SELECT query.",
                )
            else:
                cte_query_id = self._analyze_query(
                    cte_query,
                    visible_ctes=local_ctes,
                    outer_sources=outer_sources,
                    name=f"cte:{cte_name}",
                    parent_query_id=parent_query_id,
                )
                if self._is_single_row_parameter_query(cte_query, self._query_info_by_id[cte_query_id]):
                    self._nodes[cte_id]["single_row_parameter_source"] = True
                self._add_edge(cte_query_id, cte_id, "PRODUCES", role="cte_definition")
                declared = cte.args.get("alias")
                declared_identifiers = declared.args.get("columns") or [] if declared else []
                self._materialize_query_outputs(
                    cte_query_id, cte_id, cte_columns or None,
                    [_oracle_identifier(column) or column.name.upper() for column in declared_identifiers],
                )
            local_ctes[self._source_alias_key(cte) or cte_name.upper()] = cte_id
        return local_ctes

    @staticmethod
    def _is_single_row_parameter_query(query: exp.Expression, info: Mapping[str, Any]) -> bool:
        """Recognize a plain SELECT of binds from Oracle's built-in DUAL."""
        if not isinstance(query, exp.Select) or any(
            value for key, value in query.args.items() if key not in {"expressions", "from_"}
        ):
            return False
        sources = info["sources"]
        if len(sources) != 1 or sources[0]["kind"] != "table":
            return False
        table = query.args["from_"].this
        if not isinstance(table, exp.Table) or any(
            value for key, value in table.args.items() if key not in {"this", "db", "alias"}
        ):
            return False
        for key, expected in (("this", "DUAL"), ("db", "SYS")):
            identifier = table.args.get(key)
            if key == "db" and identifier is None:
                continue
            if not isinstance(identifier, exp.Identifier):
                return False
            name = identifier.name if identifier.quoted else identifier.name.upper()
            if name != expected:
                return False
        return bool(query.expressions) and all(
            isinstance(item.unalias().unnest(), (exp.Placeholder, exp.Parameter))
            for item in query.expressions
        )

    @staticmethod
    def _unwrap_query(expression: exp.Expression | None) -> exp.Expression | None:
        if isinstance(expression, exp.Subquery):
            return expression.this if isinstance(expression.this, exp.Expression) else None
        return expression if isinstance(expression, exp.Expression) else None

    def _cte_name_and_columns(self, cte: exp.CTE) -> tuple[str, list[str]]:
        alias_expression = cte.args.get("alias")
        name = cte.alias_or_name
        columns: list[str] = []
        if alias_expression:
            columns = [column.name for column in alias_expression.args.get("columns") or []]
        if not name:
            name = f"anonymous_cte_{len(self._query_blocks) + 1}"
            self._add_warning("anonymous_cte", "A CTE without a name was encountered.")
        return name, columns

    def _analyze_set_operation(
        self,
        query: exp.SetOperation,
        *,
        query_id: str,
        query_info: dict[str, Any],
        visible_ctes: Mapping[str, str],
        outer_sources: Mapping[str, _Source],
    ) -> None:
        # SQLGlot's tree represents a flat UNION or INTERSECT chain as
        # left-nested binary nodes. An equivalent multi-input operation keeps
        # the report compact and avoids repeatedly serializing each prefix.
        distinct = query.args.get("distinct") is not False
        plain_keys = {"this", "expression", "distinct"}
        can_flatten = isinstance(query, (exp.Union, exp.Intersect)) and not any(
            query.args.get(key) for key in ("by_name", "on", "side", "kind", "order", "limit", "offset")
        )
        members: list[tuple[str, exp.Expression]] = []
        pending = [(query.expression, "right"), (query.this, "left")]
        while pending:
            operand, branch = pending.pop()
            if (
                can_flatten
                and type(operand) is type(query)
                and (operand.args.get("distinct") is not False) == distinct
                and not any(value for key, value in operand.args.items() if key not in plain_keys)
            ):
                self._handled_query_expressions.add(id(operand))
                pending.append((operand.expression, "right"))
                pending.append((operand.this, "left"))
            elif self._is_query(member := self._unwrap_query(operand)):
                members.append((branch, member))

        member_ids: list[str] = []
        for index, (branch, member) in enumerate(members, start=1):
            if len(members) > 2:
                branch = f"branch_{index}"
            member_id = self._analyze_query(
                member,
                visible_ctes=visible_ctes,
                outer_sources=outer_sources,
                name=f"{query.key.lower()}_{branch}",
                parent_query_id=query_id,
            )
            member_ids.append(member_id)
            self._add_edge(member_id, query_id, "SET_MEMBER", branch=branch)

        operation = "MINUS" if isinstance(query, exp.Except) else query.key.upper()
        query_info["set_operation"] = {
            "operation": operation,
            "distinct": distinct,
            "members": member_ids,
        }
        self._nodes[query_id]["set_operation"] = query_info["set_operation"]

        # SQL set operations return the left branch's output names. Exact
        # column pairing is represented explicitly so a CTE built from UNION,
        # MINUS, or INTERSECT still has recursive column lineage.
        first_outputs = self._query_output_nodes.get(member_ids[0], []) if member_ids else []
        output_columns = [output["name"] for output in first_outputs]
        output_nodes: list[dict[str, Any]] = []
        for index, output_name in enumerate(output_columns, start=1):
            output_id = self._add_node(
                "output_column",
                f"{query_info['name']}.{output_name}",
                query_id=query_id,
                name=output_name,
                position=index,
                expression=f"{operation} output column {index}",
            )
            for member_id in member_ids:
                member_outputs = self._query_output_nodes.get(member_id, [])
                if index <= len(member_outputs):
                    self._add_edge(
                        member_outputs[index - 1]["id"],
                        output_id,
                        "SET_DERIVES_FROM",
                        operation=operation,
                        branch_query_id=member_id,
                        position=index,
                    )
            output_nodes.append({
                "id": output_id, "name": output_name, "position": index,
                "lookup_key": first_outputs[index - 1].get("lookup_key"),
            })
        self._query_output_columns[query_id] = output_columns
        self._query_output_nodes[query_id] = output_nodes
        self._nodes[query_id]["output_columns"] = output_columns
        aliases = {
            self._normalise_name(output["name"]): {
                "alias": output["name"], "output": output["name"], "output_id": output["id"], "source_columns": [],
            }
            for output in output_nodes
        }
        self._record_order_limit(query, query_id, query_info, {}, [], select_aliases=aliases)

    def _analyze_select(
        self,
        select: exp.Select,
        *,
        query_id: str,
        query_info: dict[str, Any],
        visible_ctes: Mapping[str, str],
        outer_sources: Mapping[str, _Source],
        subquery_context: str | None,
    ) -> None:
        alias_map: dict[str, _Source] = {}
        source_order: list[_Source] = []
        comma_joins: list[tuple[list[_Source], _Source]] = []

        from_clause = select.args.get("from_")
        if from_clause and from_clause.this:
            source = self._register_source(
                from_clause.this,
                query_id=query_id,
                visible_ctes=visible_ctes,
                outer_sources=outer_sources,
                source_index=len(source_order) + 1,
            )
            if source:
                self._remember_source(source, alias_map, source_order, query_id, query_info)
                self._record_source_modifiers(query_info, source, from_clause.this)

        joins = select.args.get("joins") or []
        for join in joins:
            right_source = self._register_source(
                join.this,
                query_id=query_id,
                visible_ctes=visible_ctes,
                # APPLY and JSON_TABLE-like sources may legally reference a
                # preceding FROM source. Make that scope available while the
                # right source is registered; ordinary derived tables simply
                # do not use it.
                outer_sources={**outer_sources, **alias_map},
                source_index=len(source_order) + 1,
            )
            if right_source:
                if self._join_type(join) == "COMMA":
                    # ``FROM a, b WHERE a.id = b.id`` has its real relationship
                    # in WHERE.  Delay a comma edge until that predicate has
                    # been inspected, otherwise the UI shows a duplicate join.
                    comma_joins.append((list(source_order), right_source))
                    query_info["from_syntax"].append(
                        {
                            "syntax": "COMMA_FROM",
                            "left_relation_ids": [source.relation_id for source in source_order],
                            "right_relation_id": right_source.relation_id,
                        }
                    )
                else:
                    self._record_explicit_join(
                        join,
                        query_id=query_id,
                        query_info=query_info,
                        left_sources=source_order,
                        right_source=right_source,
                        # ON is resolved before _remember_source adds the
                        # right table to alias_map, so include it explicitly.
                        alias_map={
                            **outer_sources,
                            **alias_map,
                            right_source.lookup_alias: right_source,
                        },
                    )
                self._remember_source(right_source, alias_map, source_order, query_id, query_info)
                self._record_source_modifiers(query_info, right_source, join.this)

        reference_sources = {**outer_sources, **alias_map}
        where = select.args.get("where")
        legacy_join_predicates: set[int] = set()
        if where:
            query_info["where_boolean_tree"] = self._boolean_tree(
                where.this, alias_map=reference_sources, current_sources=source_order
            )
            legacy_join_predicates = self._record_where_joins(
                where.this,
                query_id=query_id,
                query_info=query_info,
                alias_map=reference_sources,
                current_sources=source_order,
                subquery_context=subquery_context,
            )
            for predicate in self._split_and(where.this):
                if id(predicate) not in legacy_join_predicates:
                    filter_info = self._record_filter(
                        query_id,
                        query_info,
                        clause="WHERE",
                        predicate=predicate,
                        alias_map=reference_sources,
                        current_sources=source_order,
                    )
                    self._register_filter_subqueries(
                        predicate,
                        parent_query_id=query_id,
                        filter_info=filter_info,
                    )

        self._record_unmatched_comma_joins(query_info, comma_joins)

        having = select.args.get("having")
        if having:
            query_info["having_boolean_tree"] = self._boolean_tree(
                having.this, alias_map=reference_sources, current_sources=source_order
            )
            for predicate in self._split_and(having.this):
                filter_info = self._record_filter(
                    query_id,
                    query_info,
                    clause="HAVING",
                    predicate=predicate,
                    alias_map=reference_sources,
                    current_sources=source_order,
                )
                self._register_filter_subqueries(
                    predicate, parent_query_id=query_id, filter_info=filter_info
                )

        qualify = select.args.get("qualify")
        if qualify:
            query_info["qualify_boolean_tree"] = self._boolean_tree(
                qualify.this, alias_map=reference_sources, current_sources=source_order
            )
            for predicate in self._split_and(qualify.this):
                filter_info = self._record_filter(
                    query_id,
                    query_info,
                    clause="QUALIFY",
                    predicate=predicate,
                    alias_map=reference_sources,
                    current_sources=source_order,
                )
                self._register_filter_subqueries(
                    predicate, parent_query_id=query_id, filter_info=filter_info
                )

        hierarchy_node_id = self._record_hierarchy(
            select,
            query_id=query_id,
            query_info=query_info,
            alias_map=reference_sources,
            current_sources=source_order,
        )

        output_columns: list[str] = []
        output_nodes: list[dict[str, Any]] = []
        select_aliases: dict[str, dict[str, Any]] = {}
        pivoted_sources = {
            modifier["source_alias"] for modifier in query_info["source_modifiers"]
            if modifier["kind"] in {"PIVOT", "UNPIVOT"}
        }
        merged_join_columns = any(
            join.args.get("using") or join.args.get("method") == "NATURAL" for join in joins
        )
        output_position = 0
        for projection in select.expressions:
            expanded_star = self._expand_star_projection(
                projection, alias_map=reference_sources, current_sources=source_order,
                unexpandable_aliases=pivoted_sources,
                merged_join_columns=merged_join_columns,
            )
            if expanded_star:
                projection_specs = expanded_star
            else:
                projection_sql = projection.sql(dialect="oracle")
                value_sql = projection_sql
                if isinstance(projection, exp.Alias):
                    alias_sql = projection.args["alias"].sql(dialect="oracle")
                    value_sql = projection_sql.removesuffix(f" AS {alias_sql}")
                    if value_sql == projection_sql:
                        # A trailing comment can follow the rendered alias.
                        value_sql = projection.unalias().sql(dialect="oracle")
                projection_specs = [{
                    "name": projection.alias_or_name or f"expression_{output_position + 1}",
                    "label": projection.alias_or_name or projection_sql,
                    "lookup_key": _oracle_identifier(
                        projection.args.get("alias") if isinstance(projection, exp.Alias) else projection.this
                    ) if isinstance(projection, (exp.Alias, exp.Column)) else None,
                    "expression": projection_sql,
                    "value_expression": value_sql,
                    "references": self._references(
                        projection,
                        alias_map=reference_sources,
                        current_sources=source_order,
                        hierarchy_node_id=hierarchy_node_id,
                    ),
                    "expanded_from_star": False,
                }]
            for spec in projection_specs:
                output_position += 1
                output_name = spec["name"]
                output_columns.append(output_name)
                output_id = self._add_node(
                    "output_column",
                    f"{query_info['name']}.{spec['label']}",
                    query_id=query_id,
                    name=output_name,
                    position=output_position,
                    expression=spec["expression"],
                    expanded_from_star=spec["expanded_from_star"],
                )
                references = spec["references"]
                for reference in references:
                    source_column_id = reference.get("column_node_id")
                    if source_column_id:
                        self._add_edge(
                            source_column_id,
                            output_id,
                            "DERIVES_FROM",
                            column=reference["column"],
                            qualifier=reference.get("qualifier"),
                            ambiguous=reference.get("ambiguous", False),
                            correlated=reference.get("correlated", False),
                            dependency_type=reference.get("dependency_type", "COLUMN"),
                        )
                    elif reference.get("relation_id"):
                        # Generic source expressions have no named columns.
                        self._add_edge(
                            reference["relation_id"],
                            output_id,
                            "DERIVES_FROM",
                            column=reference["column"],
                            qualifier=reference.get("qualifier"),
                            ambiguous=reference.get("ambiguous", False),
                            correlated=reference.get("correlated", False),
                            dependency_type=reference.get("dependency_type", "COLUMN"),
                        )
                select_item = {
                    "node_id": output_id,
                    "output": output_name,
                    "expression": spec["expression"],
                    "value_expression": spec.get("value_expression", spec["expression"]),
                    "source_columns": references,
                    "is_aggregate": self._contains_aggregate(projection),
                    "is_computed": not isinstance(projection.unalias(), (exp.Column, exp.Star)),
                    "is_star": bool(expanded_star) or bool(list(projection.find_all(exp.Star))),
                    "expanded_from_star": spec["expanded_from_star"],
                }
                query_info["select_items"].append(select_item)
                output_nodes.append(
                    {"id": output_id, "name": output_name, "position": output_position,
                     "lookup_key": spec.get("lookup_key")}
                )
                if not spec["expanded_from_star"] and isinstance(projection, exp.Alias):
                    select_aliases[self._normalise_name(projection.alias)] = {
                        "alias": projection.alias,
                        "output": output_name,
                        "output_id": output_id,
                        "expression": spec["expression"],
                        "source_columns": references,
                    }
                self._remember_hierarchy_pseudocolumns(query_info, references)
                self._record_cases_and_windows(
                    projection, query_info, reference_sources, source_order,
                    output_node_id=output_id, output_name=output_name, projection_references=references,
                )
                if not spec["expanded_from_star"]:
                    self._register_expression_subqueries(
                        projection, parent_query_id=query_id, target_node_id=output_id,
                        scalar_kind="SCALAR", clause="SELECT", output_name=output_name,
                    )

        self._query_output_columns[query_id] = output_columns
        self._query_output_nodes[query_id] = output_nodes
        self._nodes[query_id]["output_columns"] = output_columns

        group = select.args.get("group")
        if group:
            query_info["group_by"] = [
                self._clause_expression(expression, reference_sources, source_order)
                for expression in group.expressions
            ]

        self._record_order_limit(
            select,
            query_id,
            query_info,
            reference_sources,
            source_order,
            select_aliases=select_aliases,
        )
        self._analyze_non_source_subqueries(
            select,
            query_id=query_id,
            visible_ctes=visible_ctes,
            outer_sources=reference_sources,
        )

    def _expand_star_projection(
        self,
        projection: exp.Expression,
        *,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
        unexpandable_aliases: set[str],
        merged_join_columns: bool,
    ) -> list[dict[str, Any]] | None:
        """Expand ``*``/``alias.*`` when the source columns are known.

        CTE and derived-table outputs are always known after their definitions
        are analysed. Physical table stars can also expand when ``schema`` was
        supplied. Unknown source metadata deliberately retains one ``*`` node
        rather than inventing columns.
        """

        qualifier_name: str | None = None
        qualifier_key: str | None = None
        is_star = isinstance(projection, exp.Star)
        if is_star:
            qualifier = projection.args.get("this")
            qualifier_name = qualifier.name if isinstance(qualifier, exp.Identifier) else None
            qualifier_key = _oracle_identifier(qualifier)
        elif isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star):
            is_star = True
            qualifier_name = projection.table or None
            qualifier_key = _oracle_identifier(projection.args.get("table"))
        if not is_star:
            return None

        if qualifier_name:
            source = alias_map.get(qualifier_key or qualifier_name.upper())
            sources = [source] if source else []
        else:
            sources = list(current_sources)
        if any(source.alias in unexpandable_aliases for source in sources):
            return None
        if not sources or any(
            not self._relation_columns.get(source.relation_id) or "*" in self._relation_columns[source.relation_id]
            for source in sources
        ):
            self._add_warning(
                "unexpanded_star",
                "SELECT * could not be expanded because source column metadata is unavailable.",
            )
            return None
        if any(
            source.relation_id in self._column_names_by_key
            and len(self._column_names_by_key[source.relation_id]) != len(self._relation_columns[source.relation_id])
            for source in sources
        ):
            self._add_warning("unexpanded_star", "SELECT * could not be expanded because a derived source has ambiguous column names.")
            return None
        if not qualifier_name and merged_join_columns:
            self._add_warning(
                "unexpanded_join_star",
                "SELECT * remains unexpanded because NATURAL or USING joins merge shared output columns.",
            )
            return None

        specs: list[dict[str, Any]] = []
        for source in sources:
            names_by_key = self._column_names_by_key.get(source.relation_id)
            entries = names_by_key.items() if names_by_key is not None else (
                (column.upper(), column) for column in self._relation_columns[source.relation_id]
            )
            for lookup_key, column in entries:
                column_sql = column
                alias_sql = source.alias
                if names_by_key is not None:
                    column_sql = exp.to_identifier(
                        column, quoted=lookup_key != column.upper() or not _ORACLE_BARE_IDENTIFIER_RE.fullmatch(column),
                    ).sql(dialect="oracle")
                    if source.lookup_alias != source.alias.upper() or not _ORACLE_BARE_IDENTIFIER_RE.fullmatch(source.alias):
                        alias_sql = exp.to_identifier(source.alias, quoted=True).sql(dialect="oracle")
                specs.append(
                    {
                        "name": column,
                        "label": column,
                        "lookup_key": lookup_key,
                        "expression": f"{alias_sql}.{column_sql}",
                        "references": [
                            {
                                "column": column,
                                "qualifier": qualifier_name,
                                "relation_id": source.relation_id,
                                "column_node_id": self._relation_column_node(
                                    source.relation_id, column, lookup_key=lookup_key
                                ),
                                "relation": source.relation_name,
                                "alias": source.alias,
                        "ambiguous": False,
                                "correlated": False,
                                "expanded_star": True,
                            }
                        ],
                        "expanded_from_star": True,
                    }
                )
        return specs

    def _remember_source(
        self,
        source: _Source,
        alias_map: dict[str, _Source],
        source_order: list[_Source],
        query_id: str,
        query_info: dict[str, Any],
    ) -> None:
        alias_key = source.lookup_alias
        if alias_key in alias_map:
            self._add_warning(
                "duplicate_alias",
                f"Alias {source.alias!r} occurs more than once in query block {query_id}.",
            )
        alias_map[alias_key] = source
        source_order.append(source)
        query_info["sources"].append(
            {
                "relation_id": source.relation_id,
                "alias": source.alias,
                "name": source.relation_name,
                "kind": source.kind,
            }
        )
        self._add_edge(
            source.relation_id,
            query_id,
            "READS_FROM",
            alias=source.alias,
            source_kind=source.kind,
        )

    def _record_source_modifiers(
        self, query_info: dict[str, Any], source: _Source, expression: exp.Expression,
    ) -> None:
        partition_by = expression.meta.get("oracle_partition_by")
        if partition_by:
            query_info["source_modifiers"].append({
                "kind": "PARTITIONED SOURCE",
                "sql": f"PARTITION BY ({partition_by})",
                "source_relation_id": source.relation_id,
                "source_alias": source.alias,
                "partition_by": partition_by,
            })
        modifiers = [
            ("UNPIVOT" if pivot.args.get("unpivot") else "PIVOT", pivot)
            for pivot in expression.args.get("pivots") or []
        ]
        sample = expression.args.get("sample")
        if isinstance(sample, exp.TableSample):
            modifiers.append(("SAMPLE", sample))
        for kind, modifier in modifiers:
            query_info["source_modifiers"].append({
                "kind": kind, "sql": modifier.sql(dialect="oracle"), "source_relation_id": source.relation_id,
                "source_alias": source.alias,
            })
            if kind in {"PIVOT", "UNPIVOT"}:
                self._add_warning(
                    "pivot_output_lineage_unresolved",
                    f"Output column lineage after {kind} on {source.alias!r} is unresolved.",
                )

    def _register_source(
        self,
        source_expression: exp.Expression | None,
        *,
        query_id: str | None,
        visible_ctes: Mapping[str, str],
        outer_sources: Mapping[str, _Source],
        source_index: int,
    ) -> _Source | None:
        if source_expression is None:
            return None

        if isinstance(source_expression, exp.Lateral):
            return self._register_lateral_source(
                source_expression,
                query_id=query_id,
                visible_ctes=visible_ctes,
                outer_sources=outer_sources,
                source_index=source_index,
            )

        if isinstance(source_expression, exp.Table):
            name = source_expression.name
            link = self._table_link(source_expression)
            alias = name if link else source_expression.alias_or_name or name
            table_key = _oracle_identifier(source_expression.this)
            cte_id = None
            if not (source_expression.db or source_expression.catalog or link is not None):
                cte_id = visible_ctes.get(table_key)
            alias_key = self._source_alias_key(source_expression)
            if cte_id:
                return _Source(cte_id, alias, name, "cte", alias_key=alias_key)
            relation_id = self._table_relation(source_expression)
            return _Source(relation_id, alias, name, "table", alias_key=alias_key)

        if isinstance(source_expression, exp.Subquery):
            alias = source_expression.alias_or_name or f"subquery_{source_index}"
            relation_id = self._add_node(
                "subquery",
                alias,
                alias=alias,
                sql=source_expression.sql(dialect="oracle"),
            )
            nested = self._unwrap_query(source_expression)
            child_id = None
            if nested and self._is_query(nested):
                child_id = self._analyze_query(
                    nested,
                    visible_ctes=visible_ctes,
                    outer_sources=outer_sources,
                    name=f"subquery:{alias}",
                    parent_query_id=query_id,
                )
                self._add_edge(child_id, relation_id, "PRODUCES", role="derived_table")
                self._materialize_query_outputs(child_id, relation_id)
            else:
                self._add_warning(
                    "unsupported_source",
                    f"Derived source {alias!r} does not contain a SELECT query.",
                )
            return _Source(relation_id, alias, alias, "subquery", child_id,
                           alias_key=self._source_alias_key(source_expression))

        alias = source_expression.alias_or_name or f"source_{source_index}"
        relation_id = self._add_node(
            "source_expression",
            alias,
            alias=alias,
            expression_type=type(source_expression).__name__,
            sql=source_expression.sql(dialect="oracle"),
        )
        self._add_warning(
            "source_expression",
            f"Source {source_expression.sql()} is represented as a generic source expression.",
        )
        return _Source(relation_id, alias, alias, "expression", alias_key=self._source_alias_key(source_expression))

    def _register_lateral_source(
        self,
        lateral: exp.Lateral,
        *,
        query_id: str,
        visible_ctes: Mapping[str, str],
        outer_sources: Mapping[str, _Source],
        source_index: int,
    ) -> _Source:
        """Register Oracle CROSS/OUTER APPLY as a correlated derived source."""

        alias = lateral.alias_or_name or f"lateral_{source_index}"
        is_cross_apply = bool(lateral.args.get("cross_apply"))
        apply_type = "CROSS APPLY" if is_cross_apply else "OUTER APPLY"
        relation_id = self._add_node(
            "lateral_subquery",
            alias,
            alias=alias,
            apply_type=apply_type,
            sql=lateral.sql(dialect="oracle"),
        )
        nested = self._unwrap_query(lateral.this)
        if nested and self._is_query(nested):
            child_id = self._analyze_query(
                nested,
                visible_ctes=visible_ctes,
                outer_sources=outer_sources,
                name=f"lateral:{alias}",
                parent_query_id=query_id,
                subquery_context="CROSS_APPLY" if is_cross_apply else "OUTER_APPLY",
            )
            self._add_edge(child_id, relation_id, "PRODUCES", role="lateral_source")
            self._materialize_query_outputs(child_id, relation_id)
        else:
            self._add_warning(
                "unsupported_lateral_source",
                f"APPLY source {alias!r} does not contain a SELECT query.",
            )
        return _Source(relation_id, alias, alias, "lateral_subquery", alias_key=self._source_alias_key(lateral))

    def _record_explicit_join(
        self,
        join: exp.Join,
        *,
        query_id: str,
        query_info: dict[str, Any],
        left_sources: list[_Source],
        right_source: _Source,
        alias_map: Mapping[str, _Source],
    ) -> None:
        condition = join.args.get("on")
        using = join.args.get("using") or []
        join_type = self._join_type(join)
        condition_sql = condition.sql(dialect="oracle") if condition else None
        join_sources = [*left_sources, right_source]
        using_sources = {}
        if condition:
            source_columns = self._references(condition, alias_map=alias_map, current_sources=join_sources)
        else:
            source_columns, using_sources = self._using_references(using, left_sources, right_source)
        boolean_tree = (
            self._boolean_tree(condition, alias_map=alias_map, current_sources=join_sources)
            if condition
            else None
        )
        self._join_count += 1
        join_id = f"join:{self._join_count}"
        partitioned_sources = []
        unassigned_partitions = [
            modifier for modifier in query_info["source_modifiers"]
            if modifier.get("kind") == "PARTITIONED SOURCE" and not modifier.get("join_id")
        ]
        if unassigned_partitions:
            left_aliases = {self._normalise_name(source.alias) for source in left_sources}
            for modifier in unassigned_partitions:
                if self._normalise_name(modifier.get("source_alias", "")) not in left_aliases:
                    continue
                modifier["join_id"] = join_id
                partitioned_sources.append({
                    "alias": modifier["source_alias"],
                    "partition_by": modifier["partition_by"],
                })
        join_info = {
            "id": join_id,
            "type": join_type,
            "legacy_oracle_outer_join": False,
            "left_relation_ids": [source.relation_id for source in left_sources],
            "right_relation_id": right_source.relation_id,
            "is_cartesian": join_type == "CROSS",
            "condition": condition_sql,
            # ``conditions`` is the canonical predicate collection.  The
            # singular field below is only a display/backwards-compatible
            # rendering of it.
            "conditions": [condition_sql] if condition_sql else [],
            "using": [item.sql(dialect="oracle") for item in using],
            "source_columns": source_columns,
            "boolean_tree": boolean_tree,
            "partitioned_sources": partitioned_sources,
        }
        query_info["joins"].append(join_info)
        join_condition_node_id = self._record_join_condition_node(
            query_id=query_id,
            join_info=join_info,
        )

        if condition:
            self._register_expression_subqueries(
                condition, parent_query_id=query_id, target_node_id=join_condition_node_id, scalar_kind="SCALAR_FILTER",
                clause="JOIN ON",
            )
            matched = self._comparison_pairs(
                condition, alias_map, join_sources, allow_or=True, single_source_operands=True,
            )
            left_refs = {
                (left if right == right_source else right): []
                for left, right in matched if right_source in (left, right)
            }
        else:
            left_refs = using_sources
        for left, columns in left_refs.items():
            self._add_edge(
                left.relation_id,
                right_source.relation_id,
                "JOIN",
                join_id=join_info["id"],
                join_type=join_type,
                condition=condition_sql,
                using=columns,
                left_alias=left.alias,
                right_alias=right_source.alias,
                legacy_oracle_outer_join=False,
                join_condition_node_id=join_condition_node_id,
                partitioned_sources=join_info["partitioned_sources"],
            )

        resolved_using = {column for columns in using_sources.values() for column in columns}
        unresolved_using = [column for column in join_info["using"] if column not in resolved_using]
        if left_sources and (not left_refs or unresolved_using):
            self._record_structural_join(
                query_id, join_info, left_sources, right_source, unresolved_using,
            )

    def _record_structural_join(
        self,
        query_id: str,
        join_info: dict[str, Any],
        left_sources: list[_Source],
        right_source: _Source,
        using: list[str],
    ) -> None:
        if len(left_sources) == 1:
            left_id, left_alias = left_sources[0].relation_id, left_sources[0].alias
        else:
            aliases = ", ".join(source.alias for source in left_sources)
            left_id = self._add_node(
                "join_operand",
                f"Joined rows · {aliases}",
                query_id=query_id,
                members=[{"relation_id": source.relation_id, "alias": source.alias} for source in left_sources],
            )
            left_alias = None
        self._add_edge(
            left_id,
            right_source.relation_id,
            "JOIN_INPUT",
            join_id=join_info["id"],
            join_type=join_info["type"],
            condition=join_info["condition"],
            using=using,
            left_alias=left_alias,
            right_alias=right_source.alias,
            join_condition_node_id=join_info.get("condition_node_id"),
            partitioned_sources=join_info["partitioned_sources"],
        )

    @staticmethod
    def _join_type(join: exp.Join) -> str:
        if isinstance(join.this, exp.Lateral):
            return "CROSS APPLY" if join.this.args.get("cross_apply") else "OUTER APPLY"
        parts = [join.args.get("method"), join.args.get("side"), join.args.get("kind")]
        rendered = " ".join(str(part).upper() for part in parts if part)
        if rendered:
            return rendered
        if join.args.get("on") is None and not join.args.get("using"):
            return "COMMA"
        return "INNER"

    def _using_references(
        self,
        using: Sequence[exp.Expression],
        left_sources: Sequence[_Source],
        right_source: _Source,
    ) -> tuple[list[dict[str, Any]], dict[_Source, list[str]]]:
        """Resolve both sides of an ANSI ``USING`` join.

        The right source is explicit. Record a left table only when its
        identity can be resolved inside the accumulated left row set.
        """

        references: list[dict[str, Any]] = []
        resolved: dict[_Source, list[str]] = {}
        for item in using:
            column = item.name
            candidates = self._unqualified_candidates(item, left_sources)
            left_participants = candidates if len(candidates) == 1 else []
            for source in left_participants:
                resolved.setdefault(source, []).append(item.sql(dialect="oracle"))
            for source in [*left_participants, right_source]:
                references.append(
                    {
                        "column": column,
                        "qualifier": source.alias,
                        "relation_id": source.relation_id,
                        "column_node_id": self._source_column_node(item, source),
                        "dependency_type": "COLUMN",
                        "relation": source.relation_name,
                        "alias": source.alias,
                        "ambiguous": False,
                        "correlated": False,
                        "join_using": True,
                    }
                )
        return self._unique_references(references), resolved

    def _comparison_pairs(
        self,
        predicate: exp.Expression,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
        *,
        allow_or: bool = False,
        single_source_operands: bool = False,
    ) -> list[tuple[_Source, _Source]]:
        def referenced_sources(operand: exp.Expression) -> list[_Source]:
            references = self._references(operand, alias_map=alias_map, current_sources=current_sources)
            if single_source_operands and any(ref.get("unresolved") or ref.get("correlated") for ref in references):
                return []
            aliases = {reference.get("alias") for reference in references if reference.get("relation_id")}
            return [source for source in current_sources if source.alias in aliases]

        comparison_types = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.NullSafeEQ, exp.NullSafeNEQ)
        pairs: list[tuple[_Source, _Source]] = []
        pending = [predicate]
        while pending:
            operand = pending.pop().unnest()
            if isinstance(operand, exp.And) or (allow_or and isinstance(operand, exp.Or)):
                pending.extend((operand.expression, operand.this))
                continue
            if not isinstance(operand, comparison_types):
                continue
            left_sources = referenced_sources(operand.this)
            right_sources = referenced_sources(operand.expression)
            if single_source_operands and (len(left_sources) != 1 or len(right_sources) != 1):
                continue
            pairs.extend(
                (left, right) for left in left_sources for right in right_sources if left != right
            )
        return pairs

    def _record_join_condition_node(
        self,
        *,
        query_id: str,
        join_info: dict[str, Any],
    ) -> str | None:
        """Add graph edges for the individual dependencies of a join predicate."""

        self._synchronise_join_condition(join_info)
        if not join_info["condition"] and not join_info["using"]:
            return None
        rendered_condition = join_info["condition"] or f"USING ({', '.join(join_info['using'])})"
        node_id = self._add_node(
            "join_condition",
            f"{join_info['type']} JOIN ON {rendered_condition}",
            query_id=query_id,
            join_id=join_info["id"],
            join_type=join_info["type"],
            condition=join_info["condition"],
            using=join_info["using"],
            source_columns=join_info["source_columns"],
            boolean_tree=join_info["boolean_tree"],
            conditions=join_info.get("conditions", []),
            predicates=join_info.get("predicates", []),
            partitioned_sources=join_info.get("partitioned_sources", []),
        )
        join_info["condition_node_id"] = node_id
        for reference in join_info["source_columns"]:
            dependency_node_id = reference.get("column_node_id") or reference.get("relation_id")
            if dependency_node_id:
                self._add_edge(
                    dependency_node_id,
                    node_id,
                    "JOIN_USES",
                    column=reference.get("column"),
                    qualifier=reference.get("qualifier"),
                    dependency_type=reference.get("dependency_type", "COLUMN"),
                )
        return node_id

    @staticmethod
    def _synchronise_join_condition(join_info: dict[str, Any]) -> None:
        """Render a join's canonical predicate list into its display field."""

        if "conditions" in join_info:
            join_info["condition"] = " AND ".join(join_info["conditions"]) or None

    def _refresh_join_condition_node(self, *, query_id: str, join_info: dict[str, Any]) -> None:
        """Synchronise an existing join graph node after an extra legacy predicate."""

        self._synchronise_join_condition(join_info)
        node_id = join_info.get("condition_node_id")
        if not node_id:
            self._record_join_condition_node(query_id=query_id, join_info=join_info)
            return
        node = self._nodes[node_id]
        rendered_condition = join_info["condition"]
        node.update(
            {
                "label": f"{join_info['type']} JOIN ON {rendered_condition}",
                "condition": join_info["condition"],
                "conditions": join_info["conditions"],
                "predicates": join_info["predicates"],
                "source_columns": join_info["source_columns"],
                "boolean_tree": join_info["boolean_tree"],
                "partitioned_sources": join_info.get("partitioned_sources", []),
            }
        )
        existing_dependencies = {
            edge["source"]
            for edge in self._edges
            if edge["kind"] == "JOIN_USES" and edge["target"] == node_id
        }
        for reference in join_info["source_columns"]:
            dependency_node_id = reference.get("column_node_id") or reference.get("relation_id")
            if dependency_node_id and dependency_node_id not in existing_dependencies:
                self._add_edge(
                    dependency_node_id,
                    node_id,
                    "JOIN_USES",
                    column=reference.get("column"),
                    qualifier=reference.get("qualifier"),
                    dependency_type=reference.get("dependency_type", "COLUMN"),
                )
        for edge in self._edges:
            if edge["kind"] == "JOIN" and edge.get("join_id") == join_info["id"]:
                edge["condition"] = join_info["condition"]
                edge["conditions"] = join_info["conditions"]
                edge["predicate_count"] = len(join_info["predicates"])
                edge["partitioned_sources"] = join_info.get("partitioned_sources", [])

    def _record_where_joins(
        self,
        condition: exp.Expression,
        *,
        query_id: str,
        query_info: dict[str, Any],
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
        subquery_context: str | None,
    ) -> set[int]:
        recorded: set[int] = set()
        for predicate in self._split_and(condition):
            marked_columns = [
                column for column in predicate.find_all(exp.Column) if column.args.get("join_mark")
            ]
            if not marked_columns:
                references = self._references(
                    predicate, alias_map=alias_map, current_sources=current_sources
                )
                if self._record_correlation(
                    predicate,
                    query_id=query_id,
                    query_info=query_info,
                    references=references,
                    subquery_context=subquery_context,
                ):
                    recorded.add(id(predicate))
                    continue
                pairs = self._comparison_pairs(predicate, alias_map, current_sources) if query_info["from_syntax"] else []
                if len(pairs) == 1:
                    left_source, right_source = pairs[0]
                    self._join_count += 1
                    join_info = {
                        "id": f"join:{self._join_count}",
                        "type": "IMPLICIT INNER",
                        "legacy_oracle_outer_join": False,
                        "left_relation_ids": [left_source.relation_id],
                        "right_relation_id": right_source.relation_id,
                        "condition": predicate.sql(dialect="oracle"),
                        "conditions": [predicate.sql(dialect="oracle")],
                        "using": [],
                        "source_columns": references,
                        "boolean_tree": self._boolean_tree(
                            predicate, alias_map=alias_map, current_sources=current_sources
                        ),
                    }
                    query_info["joins"].append(join_info)
                    join_condition_node_id = self._record_join_condition_node(
                        query_id=query_id, join_info=join_info
                    )
                    self._add_edge(
                        left_source.relation_id,
                        right_source.relation_id,
                        "JOIN",
                        join_id=join_info["id"],
                        join_type="IMPLICIT INNER",
                        condition=join_info["condition"],
                        using=[],
                        left_alias=left_source.alias,
                        right_alias=right_source.alias,
                        legacy_oracle_outer_join=False,
                        join_condition_node_id=join_condition_node_id,
                    )
                    recorded.add(id(predicate))
                continue

            refs = self._references(predicate, alias_map=alias_map, current_sources=current_sources)
            source_roles = list(dict.fromkeys(
                (reference["relation_id"], reference["alias"]) for reference in refs if reference.get("relation_id")
            ))
            marked_roles = {
                (reference["relation_id"], reference["alias"])
                for reference in refs
                if reference.get("relation_id")
                and any(
                    column.name == reference["column"]
                    and self._normalise_name(column.table or "")
                    == self._normalise_name(reference.get("qualifier") or "")
                    and column.args.get("join_mark")
                    for column in marked_columns
                )
            }
            if len(source_roles) < 2:
                if self._attach_legacy_outer_predicate(
                    predicate,
                    query_id=query_id,
                    query_info=query_info,
                    marked_aliases={alias for _, alias in marked_roles},
                    references=refs,
                    alias_map=alias_map,
                    current_sources=current_sources,
                ):
                    recorded.add(id(predicate))
                    continue
                self._add_warning(
                    "legacy_outer_join_unresolved",
                    f"Could not resolve every relation in legacy outer join: {predicate.sql()}.",
                )
                continue

            self._join_count += 1
            join_type = self._legacy_join_type(predicate)
            left_roles = [role for role in source_roles if role not in marked_roles]
            right_roles = [role for role in source_roles if role in marked_roles]
            join_info = {
                "id": f"join:{self._join_count}",
                "type": join_type,
                "syntax": "LEGACY_ORACLE",
                "legacy_oracle_outer_join": True,
                "left_relation_ids": self._ordered_unique(relation_id for relation_id, _ in left_roles),
                "right_relation_ids": self._ordered_unique(relation_id for relation_id, _ in right_roles),
                "right_aliases": [alias for _, alias in right_roles],
                "condition": predicate.sql(dialect="oracle"),
                "conditions": [predicate.sql(dialect="oracle")],
                "using": [],
                "source_columns": refs,
                "boolean_tree": self._boolean_tree(
                    predicate, alias_map=alias_map, current_sources=current_sources
                ),
            }
            join_info["predicates"] = [
                self._join_predicate_detail(
                    join_info["id"],
                    predicate,
                    position=1,
                    clause="WHERE",
                    outer_join=True,
                    references=refs,
                    boolean_tree=join_info["boolean_tree"],
                )
            ]
            query_info["joins"].append(join_info)
            join_condition_node_id = self._record_join_condition_node(
                query_id=query_id, join_info=join_info
            )
            for left_id, left_alias in left_roles:
                for right_id, right_alias in right_roles:
                    self._add_edge(
                        left_id,
                        right_id,
                        "JOIN",
                        join_id=join_info["id"],
                        join_type=join_type,
                        condition=join_info["condition"],
                        using=[],
                        left_alias=left_alias,
                        right_alias=right_alias,
                        legacy_oracle_outer_join=True,
                        join_condition_node_id=join_condition_node_id,
                    )
            recorded.add(id(predicate))
        return recorded

    def _attach_legacy_outer_predicate(
        self,
        predicate: exp.Expression,
        *,
        query_id: str,
        query_info: dict[str, Any],
        marked_aliases: set[str],
        references: list[dict[str, Any]],
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
    ) -> bool:
        """Attach ``optional_table.column(+) = literal`` to its legacy join.

        Oracle permits predicates on the nullable side of a legacy outer join,
        for example ``a.id = b.id(+) AND b.status(+) = 'ACTIVE'``. The latter
        is part of the outer join's ON semantics, not an after-join WHERE
        filter. A one-table marker is therefore resolvable when exactly one
        preceding legacy join has that table on its optional side.
        """

        if not marked_aliases:
            return False
        candidates = [
            join
            for join in query_info["joins"]
            if join.get("legacy_oracle_outer_join")
            and marked_aliases.issubset(join.get("right_aliases", []))
        ]
        if len(candidates) != 1:
            return False

        join_info = candidates[0]
        predicate_tree = self._boolean_tree(
            predicate, alias_map=alias_map, current_sources=current_sources
        )
        join_info.setdefault("conditions", [join_info["condition"]]).append(
            predicate.sql(dialect="oracle")
        )
        join_info.setdefault("predicates", []).append(
            self._join_predicate_detail(
                join_info["id"],
                predicate,
                position=len(join_info.get("predicates", [])) + 1,
                clause="WHERE",
                outer_join=True,
                references=references,
                boolean_tree=predicate_tree,
            )
        )
        join_info["source_columns"] = self._unique_references(
            [*join_info["source_columns"], *references]
        )
        join_info["boolean_tree"] = self._and_boolean_trees(
            join_info["boolean_tree"], predicate_tree
        )
        self._refresh_join_condition_node(query_id=query_id, join_info=join_info)
        return True

    @staticmethod
    def _join_predicate_detail(
        join_id: str,
        predicate: exp.Expression,
        *,
        position: int,
        clause: str,
        outer_join: bool,
        references: list[dict[str, Any]],
        boolean_tree: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "id": f"{join_id}:predicate:{position}",
            "clause": clause,
            "condition": predicate.sql(dialect="oracle"),
            "outer_join": outer_join,
            "source_columns": references,
            "boolean_tree": boolean_tree,
        }

    @staticmethod
    def _and_boolean_trees(
        left: dict[str, Any], right: dict[str, Any]
    ) -> dict[str, Any]:
        left_children = left["children"] if left.get("operator") == "AND" else [left]
        right_children = right["children"] if right.get("operator") == "AND" else [right]
        return {"type": "BOOLEAN", "operator": "AND", "children": [*left_children, *right_children]}

    def _record_correlation(
        self,
        predicate: exp.Expression,
        *,
        query_id: str,
        query_info: dict[str, Any],
        references: list[dict[str, Any]],
        subquery_context: str | None,
    ) -> bool:
        """Record an outer-reference predicate without mislabelling it JOIN."""

        outer_columns = [reference for reference in references if reference.get("correlated")]
        inner_columns = [
            reference
            for reference in references
            if reference.get("relation_id") and not reference.get("correlated")
        ]
        if not outer_columns or not inner_columns:
            return False

        correlation_type = {
            "EXISTS": "CORRELATED_EXISTS",
            "NOT_EXISTS": "CORRELATED_NOT_EXISTS",
            "IN": "CORRELATED_IN",
            "NOT_IN": "CORRELATED_NOT_IN",
        }.get(subquery_context, "CORRELATED_SUBQUERY")
        correlation = {
            "type": correlation_type,
            "condition": predicate.sql(dialect="oracle"),
            "inner_columns": self._unique_references(inner_columns),
            "outer_columns": self._unique_references(outer_columns),
            "inner_query_id": query_id,
        }
        query_info["correlations"].append(correlation)
        for inner in correlation["inner_columns"]:
            for outer in correlation["outer_columns"]:
                if inner.get("column_node_id") and outer.get("column_node_id"):
                    self._add_edge(
                        inner["column_node_id"],
                        outer["column_node_id"],
                        correlation_type,
                        condition=correlation["condition"],
                        inner_query_id=query_id,
                    )
        return True

    def _record_unmatched_comma_joins(
        self,
        query_info: dict[str, Any],
        comma_joins: list[tuple[list[_Source], _Source]],
    ) -> None:
        """Emit a cross join only when a comma source has no predicate relationship.

        A comma in ``FROM a, b, c`` is syntax, not automatically an ``a -> c``
        relationship. The SQL can establish a connected chain such as
        ``a -> b -> c`` entirely in WHERE predicates. ``from_syntax`` retains
        the original comma syntax; only a genuinely unconnected source gets a
        semantic CROSS_JOIN graph edge. Treat a proven one-row bind-only CTE
        as a parameter input when it has no recorded join of its own.
        """

        if not comma_joins:
            return
        join_groups = [
            set(join.get("left_relation_ids", []))
            | set(join.get("right_relation_ids", []))
            | ({join["right_relation_id"]} if join.get("right_relation_id") else set())
            for join in query_info["joins"]
        ]
        joined = set().union(*join_groups)
        sources = query_info["sources"]
        parameters = {
            source["relation_id"] for source in sources
            if source["relation_id"] not in joined
            and self._nodes[source["relation_id"]].get("single_row_parameter_source")
        }
        if parameters and any(source["relation_id"] not in parameters for source in sources):
            query_info["parameter_inputs"] = [source for source in sources if source["relation_id"] in parameters]
        else:
            parameters.clear()

        for left_sources, right_source in comma_joins:
            if right_source.relation_id in parameters:
                continue
            left_sources = [source for source in left_sources if source.relation_id not in parameters]
            has_predicate_relationship = any(
                right_source.relation_id in group
                and any(source.relation_id in group for source in left_sources)
                for group in join_groups
            )
            if has_predicate_relationship or not left_sources:
                continue
            self._join_count += 1
            join_info = {
                "id": f"join:{self._join_count}",
                "type": "CROSS",
                "syntax": "COMMA_FROM",
                "is_cartesian": True,
                "legacy_oracle_outer_join": False,
                "left_relation_ids": [left_sources[-1].relation_id],
                "right_relation_id": right_source.relation_id,
                "condition": None,
                "using": [],
            }
            query_info["joins"].append(join_info)
            join_groups.append({left_sources[-1].relation_id, right_source.relation_id})
            self._add_edge(
                left_sources[-1].relation_id,
                right_source.relation_id,
                "CROSS_JOIN",
                join_id=join_info["id"],
                join_type="CROSS",
                syntax="COMMA_FROM",
                condition=None,
                using=[],
                legacy_oracle_outer_join=False,
            )

    def _record_hierarchy(
        self,
        select: exp.Select,
        *,
        query_id: str,
        query_info: dict[str, Any],
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
    ) -> str | None:
        """Capture Oracle ``START WITH … CONNECT BY`` as a first-class node."""

        connect = select.args.get("connect")
        if not connect:
            return None

        hierarchy_id = self._add_node(
            "hierarchy",
            "CONNECT BY hierarchy",
            query_id=query_id,
            hierarchy_type="CONNECT_BY",
            nocycle=bool(connect.args.get("nocycle")),
        )
        self._add_edge(hierarchy_id, query_id, "HIERARCHY")

        start_expression = connect.args.get("start")
        connect_expression = connect.args.get("connect")
        start_columns = (
            self._references(
                start_expression, alias_map=alias_map, current_sources=current_sources
            )
            if start_expression
            else []
        )
        connect_columns = (
            self._references(
                connect_expression, alias_map=alias_map, current_sources=current_sources
            )
            if connect_expression
            else []
        )

        prior_columns: list[dict[str, Any]] = []
        if connect_expression:
            for prior in self._local_expressions(connect_expression, exp.Prior):
                prior_columns.extend(
                    self._references(
                        prior.this, alias_map=alias_map, current_sources=current_sources
                    )
                )
        prior_keys = {
            (reference.get("relation_id"), reference.get("column"), reference.get("qualifier"))
            for reference in prior_columns
        }
        child_columns = [
            reference
            for reference in connect_columns
            if (reference.get("relation_id"), reference.get("column"), reference.get("qualifier"))
            not in prior_keys
        ]
        hierarchy = {
            "type": "CONNECT_BY",
            "nocycle": bool(connect.args.get("nocycle")),
            "start_with": start_expression.sql(dialect="oracle") if start_expression else None,
            "connect_by": connect_expression.sql(dialect="oracle") if connect_expression else None,
            "start_with_columns": start_columns,
            "prior_columns": self._unique_references(prior_columns),
            "child_columns": self._unique_references(child_columns),
            "hierarchy_expressions": self._hierarchy_expressions(select),
            "order_siblings_by": self._order_siblings_by(
                select, alias_map=alias_map, current_sources=current_sources
            ),
            "pseudocolumns": [],
        }
        query_info["hierarchy"] = hierarchy
        self._nodes[hierarchy_id]["hierarchy"] = hierarchy

        for reference in start_columns:
            if reference.get("column_node_id"):
                self._add_edge(
                    reference["column_node_id"], hierarchy_id, "HIERARCHY_START_WITH"
                )
        for reference in hierarchy["prior_columns"]:
            if reference.get("column_node_id"):
                self._add_edge(reference["column_node_id"], hierarchy_id, "HIERARCHY_PRIOR")
        for reference in hierarchy["child_columns"]:
            if reference.get("column_node_id"):
                self._add_edge(reference["column_node_id"], hierarchy_id, "HIERARCHY_CHILD")
        return hierarchy_id

    @staticmethod
    def _hierarchy_expressions(select: exp.Select) -> list[str]:
        expressions: list[str] = []
        for projection in select.expressions:
            has_hierarchy_expression = any(
                isinstance(node, exp.ConnectByRoot)
                or (
                    isinstance(node, exp.Anonymous)
                    and node.name.upper() in {"SYS_CONNECT_BY_PATH"}
                )
                for node in projection.walk()
            )
            if has_hierarchy_expression:
                expressions.append(projection.sql(dialect="oracle"))
        return expressions

    def _order_siblings_by(
        self,
        select: exp.Select,
        *,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
    ) -> list[dict[str, Any]]:
        order = select.args.get("order")
        if not order or not order.args.get("siblings"):
            return []
        return [
            self._clause_expression(expression, alias_map, current_sources)
            for expression in order.expressions
        ]

    @staticmethod
    def _is_hierarchy_pseudocolumn(column: exp.Column, hierarchy_node_id: str | None) -> bool:
        return bool(
            hierarchy_node_id
            and not column.table
            and column.name.upper() in {"LEVEL", "CONNECT_BY_ISLEAF", "CONNECT_BY_ISCYCLE"}
        )

    @staticmethod
    def _remember_hierarchy_pseudocolumns(
        query_info: dict[str, Any], references: Iterable[dict[str, Any]]
    ) -> None:
        hierarchy = query_info.get("hierarchy")
        if not hierarchy:
            return
        for reference in references:
            if reference.get("type") != "ORACLE_PSEUDOCOLUMN":
                continue
            pseudocolumn = {
                "column": reference["column"],
                "type": "ORACLE_PSEUDOCOLUMN",
                "source": "CONNECT_BY",
            }
            if pseudocolumn not in hierarchy["pseudocolumns"]:
                hierarchy["pseudocolumns"].append(pseudocolumn)

    @staticmethod
    def _legacy_join_type(predicate: exp.Expression) -> str:
        # In Oracle's old syntax, the side containing (+) is optional.
        # ``a.id = b.id(+)`` therefore behaves like a LEFT OUTER JOIN.
        if isinstance(predicate, exp.EQ):
            left_marked = any(column.args.get("join_mark") for column in predicate.this.find_all(exp.Column))
            right_marked = any(
                column.args.get("join_mark") for column in predicate.expression.find_all(exp.Column)
            )
            if right_marked and not left_marked:
                return "LEGACY LEFT OUTER"
            if left_marked and not right_marked:
                return "LEGACY RIGHT OUTER"
        return "LEGACY OUTER"

    def _record_filter(
        self,
        query_id: str,
        query_info: dict[str, Any],
        *,
        clause: str,
        predicate: exp.Expression,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
    ) -> dict[str, Any]:
        self._filter_count += 1
        references = self._references(
            predicate, alias_map=alias_map, current_sources=current_sources
        )
        filter_info = {
            "id": f"filter:{self._filter_count}",
            "clause": clause,
            "condition": predicate.sql(dialect="oracle"),
            "source_columns": references,
            "boolean_tree": self._boolean_tree(
                predicate, alias_map=alias_map, current_sources=current_sources
            ),
            "subqueries": [],
        }
        if any(reference.get("source") == "ROWNUM" for reference in references):
            filter_info["uses_rownum"] = True
        query_info["filters"].append(filter_info)
        filter_node_id = self._add_node(
            "filter",
            f"{clause}: {filter_info['condition']}",
            query_id=query_id,
            clause=clause,
            condition=filter_info["condition"],
        )
        for reference in references:
            dependency_node_id = reference.get("column_node_id") or reference.get("relation_id")
            if dependency_node_id:
                self._add_edge(
                    dependency_node_id,
                    filter_node_id,
                    "FILTER_USES",
                    column=reference["column"],
                    qualifier=reference.get("qualifier"),
                    ambiguous=reference.get("ambiguous", False),
                    dependency_type=reference.get("dependency_type", "COLUMN"),
                )
        self._add_edge(filter_node_id, query_id, "FILTERS", clause=clause)
        filter_info["node_id"] = filter_node_id
        return filter_info

    @staticmethod
    def _split_and(expression: exp.Expression) -> list[exp.Expression]:
        return OracleLineageAnalyzer._boolean_operands(expression, exp.And, keep_parentheses=True)

    def _boolean_tree(
        self,
        expression: exp.Expression,
        *,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
    ) -> dict[str, Any]:
        """Return a JSON Boolean AST that preserves Oracle operator precedence.

        SQLGlot already reflects the parser's precedence rules, including
        ``AND`` binding more tightly than ``OR``. Adjacent identical operators
        are flattened only because AND/OR are associative; mixed operators and
        NOT boundaries are always retained.
        """

        if isinstance(expression, exp.Paren):
            return self._boolean_tree(
                expression.this, alias_map=alias_map, current_sources=current_sources
            )
        if isinstance(expression, (exp.And, exp.Or)):
            operator = "AND" if isinstance(expression, exp.And) else "OR"
            children = [
                self._boolean_tree(child, alias_map=alias_map, current_sources=current_sources)
                for child in self._boolean_operands(expression, type(expression))
            ]
            return {"type": "BOOLEAN", "operator": operator, "children": children}
        if isinstance(expression, exp.Not):
            return {
                "type": "BOOLEAN",
                "operator": "NOT",
                "children": [
                    self._boolean_tree(
                        expression.this, alias_map=alias_map, current_sources=current_sources
                    )
                ],
            }
        return {
            "type": "PREDICATE",
            "condition": expression.sql(dialect="oracle"),
            "source_columns": self._references(
                expression, alias_map=alias_map, current_sources=current_sources
            ),
        }

    @staticmethod
    def _boolean_operands(
        expression: exp.Expression, operator_type: type[exp.Expression], *, keep_parentheses: bool = False
    ) -> list[exp.Expression]:
        """Flatten contiguous same-type boolean operators without losing meaning."""

        operands: list[exp.Expression] = []
        pending = [expression]
        while pending:
            operand = pending.pop()
            inner = operand.unnest()
            if isinstance(inner, operator_type):
                pending.extend((inner.expression, inner.this))
            else:
                operands.append(operand if keep_parentheses else inner)
        return operands

    def _references(
        self,
        expression: exp.Expression,
        *,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
        hierarchy_node_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return relation/column references used by an expression.

        SQL alone cannot resolve an unqualified column against multiple source
        tables.  Those references are marked ambiguous rather than guessed.
        Passing ``schema`` to :func:`analyze_oracle_sql` narrows them safely.
        """

        references: list[dict[str, Any]] = []
        for column in self._local_expressions(expression, exp.Column):
            if column.is_star:
                continue
            if not column.table and column.name.upper() == "ROWNUM" and not column.this.args.get("quoted"):
                node_id = self._oracle_pseudocolumn_nodes.get("ROWNUM")
                if node_id is None:
                    node_id = self._add_node("oracle_pseudocolumn", "ROWNUM", name="ROWNUM")
                    self._oracle_pseudocolumn_nodes["ROWNUM"] = node_id
                references.append({
                    "column": "ROWNUM", "qualifier": None, "relation_id": None, "column_node_id": node_id,
                    "dependency_type": "EXPRESSION", "source": "ROWNUM", "pseudocolumn": True,
                })
                continue
            if self._is_hierarchy_pseudocolumn(column, hierarchy_node_id):
                references.append(
                    {
                        "column": column.name.upper(),
                        "qualifier": None,
                        "relation_id": hierarchy_node_id,
                        "column_node_id": hierarchy_node_id,
                        "relation": "CONNECT_BY hierarchy",
                        "type": "ORACLE_PSEUDOCOLUMN",
                        "dependency_type": "EXPRESSION",
                        "source": "CONNECT_BY",
                        "pseudocolumn": True,
                        "ambiguous": False,
                    }
                )
                continue
            qualifier = column.table or None
            candidates: list[_Source]
            correlated = False
            if qualifier:
                source = alias_map.get(_oracle_identifier(column.args.get("table")) or qualifier.upper())
                if source:
                    candidates = [source]
                    correlated = source not in current_sources
                elif not column.db and _oracle_identifier(column.args.get("table")) in self.plsql_variables:
                    references.append(self._expression_value(column, "plsql_variable"))
                    continue
                elif not column.this.args.get("quoted") and column.name.partition("@")[0].upper() in {"NEXTVAL", "CURRVAL"}:
                    references.append(self._expression_value(column, "oracle_sequence"))
                    continue
                else:
                    candidates = []
                    self._add_warning(
                        "unresolved_qualifier",
                        f"Could not resolve qualifier {qualifier!r} for {column.sql()}.",
                    )
            else:
                candidates = self._unqualified_candidates(column, current_sources)
                lookup = self._column_lookup_name(column)
                if lookup in self.plsql_variables and not any(self._has_known_column(source, lookup) for source in candidates):
                    # Physical columns take precedence. Keep candidates when the catalog is incomplete.
                    reference = self._expression_value(column, "plsql_variable")
                    reference["candidate_relation_ids"] = self._ordered_unique(source.relation_id for source in candidates)
                    references.append(reference)
                    continue
                if len(candidates) > 1:
                    self._add_warning(
                        "ambiguous_column",
                        f"Column {column.name!r} is unqualified in a query with multiple possible sources.",
                    )
                elif not candidates:
                    self._add_warning("unresolved_column", f"Could not resolve column {column.name!r}.")

            if len(candidates) != 1:
                candidate_ids = tuple(self._ordered_unique(source.relation_id for source in candidates))
                key = (column.name, qualifier, candidate_ids)
                node_id = self._unresolved_column_nodes.get(key)
                if node_id is None:
                    node_id = self._add_node(
                        "unresolved_column", column.sql(dialect="oracle"), name=column.name,
                        qualifier=qualifier, candidate_relation_ids=list(candidate_ids),
                    )
                    self._unresolved_column_nodes[key] = node_id
                references.append(
                    {
                        "column": column.name,
                        "qualifier": qualifier,
                        "relation_id": None,
                        "column_node_id": node_id,
                        "candidate_relation_ids": list(candidate_ids),
                        "dependency_type": "COLUMN",
                        "unresolved": True,
                        "ambiguous": len(candidates) > 1,
                    }
                )
            else:
                for source in candidates:
                    references.append(
                        {
                            "column": column.name,
                            "qualifier": qualifier,
                            "relation_id": source.relation_id,
                            "column_node_id": self._source_column_node(column, source),
                            "dependency_type": "COLUMN",
                            "relation": source.relation_name,
                            "alias": source.alias,
                            "ambiguous": not qualifier and len(candidates) > 1,
                            "correlated": correlated,
                        }
                    )

        # A bare * contains no exp.Column. COUNT(*) is row-sensitive, while
        # SELECT * remains a column wildcard/dependency.
        for star in self._local_expressions(expression, exp.Star):
            qualifier_name = star.parent.table if isinstance(star.parent, exp.Column) else None
            source = alias_map.get(
                _oracle_identifier(star.parent.args.get("table")) or qualifier_name.upper()
            ) if qualifier_name else None
            sources = ([source] if source else []) if qualifier_name else current_sources
            for source in sources:
                if self._is_count_star(star):
                    references.append(
                        {
                            "column": None,
                            "relation_id": source.relation_id,
                            "column_node_id": self._row_dependency_node(source.relation_id),
                            "relation": source.relation_name,
                            "alias": source.alias,
                            "dependency_type": "ROW",
                            "row_dependency": True,
                            "ambiguous": False,
                        }
                    )
                else:
                    references.append(
                        {
                            "column": "*",
                            "qualifier": qualifier_name,
                            "relation_id": source.relation_id,
                            "column_node_id": self._relation_column_node(source.relation_id, "*"),
                            "relation": source.relation_name,
                            "alias": source.alias,
                            "dependency_type": "COLUMN",
                            "ambiguous": False,
                            "star": True,
                        }
                    )
        return self._unique_references(references)

    def _expression_value(self, column: exp.Column, kind: str) -> dict[str, Any]:
        label = column.sql(dialect="oracle")
        key = (kind, label)
        node_id = self._expression_value_nodes.get(key)
        if node_id is None:
            node_id = self._add_node(kind, label, name=column.name)
            self._expression_value_nodes[key] = node_id
        return {
            "column": column.name, "qualifier": column.table or None, "relation_id": None,
            "column_node_id": node_id, "dependency_type": "EXPRESSION", "source": kind,
        }

    @staticmethod
    def _is_count_star(star: exp.Star) -> bool:
        """Whether this wildcard is the argument of COUNT(*)."""

        ancestor = star.parent
        while isinstance(ancestor, exp.Paren):
            ancestor = ancestor.parent
        return isinstance(ancestor, exp.Count)

    def _local_expressions(
        self, expression: exp.Expression, expression_type: type[exp.Expression]
    ) -> Iterable[exp.Expression]:
        """Yield expressions belonging to this query level only.

        ``find_all`` descends into scalar subqueries. That would falsely turn
        ``a.id IN (SELECT b.id ...)`` into a join between ``a`` and ``b`` in
        the outer block, so query descendants are deliberately not traversed.
        """

        # Use an explicit iterator stack so broad CASE expressions and deeply
        # nested expressions do not consume Python's call stack. Descendant
        # SELECTs remain separate query scopes, just as in the recursive walk.
        stack = [iter((expression,))]
        while stack:
            try:
                node = next(stack[-1])
            except StopIteration:
                stack.pop()
                continue
            if node is not expression and self._is_query(node):
                continue
            if isinstance(node, expression_type):
                yield node
            stack.append(iter(node.iter_expressions()))

    @staticmethod
    def _column_lookup_name(column: exp.Expression) -> str:
        identifier = column.this if isinstance(column, (exp.Column, exp.ColumnDef)) else column
        return _oracle_identifier(identifier) or column.name.upper()

    def _source_column_node(self, column: exp.Expression, source: _Source) -> str:
        names = self._column_names_by_key.get(source.relation_id)
        if names is None:
            return self._relation_column_node(source.relation_id, column.name)
        lookup = self._column_lookup_name(column)
        return self._relation_column_node(source.relation_id, names.get(lookup, lookup), lookup_key=lookup)

    def _has_known_column(self, source: _Source, lookup: str) -> bool:
        names = self._column_names_by_key.get(source.relation_id)
        if names is not None:
            return lookup in names
        return any(name.upper() == lookup.upper() for name in self._relation_columns.get(source.relation_id, ()))

    def _unqualified_candidates(self, column: exp.Expression, sources: Sequence[_Source]) -> list[_Source]:
        lookup = self._column_lookup_name(column)
        candidates: list[_Source] = []
        for source in sources:
            names = self._column_names_by_key.get(source.relation_id)
            if names is not None:
                if lookup in names or "*" in names:
                    candidates.append(source)
                continue
            columns = self._relation_columns.get(source.relation_id)
            if not columns or "*" in columns or lookup.upper() in {item.upper() for item in columns}:
                candidates.append(source)
        return candidates

    @staticmethod
    def _unique_references(references: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for reference in references:
            key = (
                reference.get("relation_id"),
                reference.get("column"),
                reference.get("qualifier"),
                reference.get("star", False),
            )
            if key not in seen:
                seen.add(key)
                output.append(reference)
        return output

    @staticmethod
    def _ordered_unique(values: Iterable[str]) -> list[str]:
        seen: set[str] = set()
        return [value for value in values if not (value in seen or seen.add(value))]

    def _relation_pairs(
        self,
        expression: exp.Expression,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
    ) -> list[tuple[str, str]]:
        refs = self._references(expression, alias_map=alias_map, current_sources=current_sources)
        relation_ids = self._ordered_unique(
            reference["relation_id"] for reference in refs if reference.get("relation_id")
        )
        return [
            (relation_ids[index], relation_ids[next_index])
            for index in range(len(relation_ids))
            for next_index in range(index + 1, len(relation_ids))
        ]

    def _clause_expression(
        self,
        expression: exp.Expression,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
    ) -> dict[str, Any]:
        return {
            "expression": expression.sql(dialect="oracle"),
            "source_columns": self._references(
                expression, alias_map=alias_map, current_sources=current_sources
            ),
        }

    def _record_cases_and_windows(
        self,
        expression: exp.Expression,
        query_info: dict[str, Any],
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
        *,
        output_node_id: str,
        output_name: str | None = None,
        projection_references: list[dict[str, Any]] | None = None,
    ) -> None:
        # Keep only outermost CASE expressions as records. Their SQL already
        # contains all nested CASE branches; recording each nested CASE again
        # repeats serialization and reference scans quadratically for generated
        # SQL with many nested conditions.
        cases: list[exp.Case] = []
        nested_case_counts: dict[int, int] = {}
        windows: list[exp.Window] = []
        stack = [(expression, None, None, True)]
        while stack:
            node, outer_case, outer_window, is_root = stack.pop()
            if not is_root and self._is_query(node):
                continue

            current_case = outer_case
            current_window = outer_window
            if isinstance(node, exp.Case):
                if current_case is None:
                    cases.append(node)
                    nested_case_counts[id(node)] = 0
                    current_case = node
                else:
                    nested_case_counts[id(current_case)] += 1
            if isinstance(node, exp.Window):
                if current_window is None:
                    windows.append(node)
                    current_window = node

            children = list(node.iter_expressions())
            stack.extend((child, current_case, current_window, False) for child in reversed(children))

        for position, case in enumerate(cases, start=1):
            # The projection already owns the full expression and resolved
            # references. Retain short branch previews and avoid rendering a
            # second copy of a potentially enormous nested expression.
            case_id = f"{output_node_id}:case:{position}"
            self._case_ids[id(case)] = case_id
            branches = case.args.get("ifs") or []
            case_info = {
                "id": case_id,
                "output_node_id": output_node_id,
                "expression": f"CASE expression in {output_name}" if output_name else "CASE expression",
                "source_columns": projection_references or [],
                "branch_count": len(branches),
                "branches": [
                    {"when": self._case_preview(branch.this), "then": self._case_preview(branch.args["true"])}
                    for branch in branches[:8]
                ],
            }
            if case.this is not None:
                case_info["operand"] = self._case_preview(case.this)
            if case.args.get("default") is not None:
                case_info["else"] = self._case_preview(case.args["default"])
            if output_name:
                case_info["output"] = output_name
            nested_count = nested_case_counts[id(case)]
            if nested_count:
                case_info["nested_case_count"] = nested_count
            query_info["case_expressions"].append(case_info)

        for window in windows:
            partition_by = window.args.get("partition_by") or []
            order = window.args.get("order")
            query_info["windows"].append(
                {
                    "expression": window.sql(dialect="oracle"),
                    "partition_by": [
                        self._clause_expression(item, alias_map, current_sources)
                        for item in partition_by
                    ],
                    "order_by": [
                        self._clause_expression(item, alias_map, current_sources)
                        for item in (order.expressions if order else [])
                    ],
                }
            )

    @staticmethod
    def _case_preview(expression: exp.Expression) -> str:
        for index, node in enumerate(expression.walk(bfs=False)):
            if isinstance(node, exp.Case):
                return "Nested CASE expression"
            if index >= 40:
                return "See the SQL expression"
        sql = expression.sql(dialect="oracle")
        return sql if len(sql) <= 160 else sql[:159].rstrip() + "…"

    def _record_order_limit(
        self,
        query: exp.Expression,
        query_id: str,
        query_info: dict[str, Any],
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
        *,
        select_aliases: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        order = query.args.get("order")
        if order:
            query_info["order_by"] = []
            for item in order.expressions:
                order_info = self._order_by_expression(
                    item,
                    query_id=query_id,
                    alias_map=alias_map,
                    current_sources=current_sources,
                    select_aliases=select_aliases or {},
                )
                query_info["order_by"].append(order_info)
                if isinstance(query, exp.Select):
                    self._register_expression_subqueries(
                        item, parent_query_id=query_id, target_node_id=order_info["node_id"],
                        scalar_kind="SCALAR", clause="ORDER BY",
                    )
        limit = query.args.get("limit")
        offset = query.args.get("offset")
        if limit or offset:
            limit_value = (limit.args.get("count") if isinstance(limit, exp.Fetch) else limit.expression) if limit else None
            query_info["row_limiting"] = {
                "limit": limit_value.sql(dialect="oracle") if limit_value is not None else None,
                "offset": offset.expression.sql(dialect="oracle") if offset and offset.expression else None,
            }
        if query.args.get("distinct"):
            query_info["distinct"] = True
        # query_id makes the signature uniform with filters and joins. It is
        # kept for callers that later want ORDER BY as a graph node.
        _ = query_id

    def _order_by_expression(
        self,
        expression: exp.Expression,
        *,
        query_id: str,
        alias_map: Mapping[str, _Source],
        current_sources: list[_Source],
        select_aliases: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Resolve ORDER BY aliases before attempting physical-column lookup."""

        ordered_expression = expression.this if isinstance(expression, exp.Ordered) else expression
        if (
            isinstance(ordered_expression, exp.Column)
            and not ordered_expression.table
            and self._normalise_name(ordered_expression.name) in select_aliases
        ):
            alias_info = select_aliases[self._normalise_name(ordered_expression.name)]
            order_info = {
                "expression": expression.sql(dialect="oracle"),
                "reference_type": "SELECT_ALIAS",
                "alias": alias_info["alias"],
                "target_output": alias_info["output"],
                "target_output_id": alias_info["output_id"],
                "resolved_source_columns": alias_info["source_columns"],
                # This contains the physical/CTE inputs of the output alias,
                # never a fabricated table column named after the alias.
                "source_columns": alias_info["source_columns"],
            }
            order_node_id = self._add_node(
                "order_by",
                f"ORDER BY {order_info['expression']}",
                query_id=query_id,
                **order_info,
            )
            self._add_edge(
                alias_info["output_id"],
                order_node_id,
                "ORDERS_BY",
                reference_type="SELECT_ALIAS",
                alias=alias_info["alias"],
            )
        else:
            source_columns = self._references(
                expression, alias_map=alias_map, current_sources=current_sources
            )
            order_info = {
                "expression": expression.sql(dialect="oracle"),
                "reference_type": "COLUMN_EXPRESSION",
                "source_columns": source_columns,
            }
            order_node_id = self._add_node(
                "order_by",
                f"ORDER BY {order_info['expression']}",
                query_id=query_id,
                **order_info,
            )
            for reference in source_columns:
                if reference.get("column_node_id"):
                    self._add_edge(
                        reference["column_node_id"],
                        order_node_id,
                        "ORDERS_BY",
                        reference_type="COLUMN_EXPRESSION",
                    )
        self._add_edge(order_node_id, query_id, "ORDERS")
        order_info["node_id"] = order_node_id
        return order_info

    def _register_filter_subqueries(
        self,
        predicate: exp.Expression,
        *,
        parent_query_id: str,
        filter_info: dict[str, Any],
    ) -> None:
        self._register_expression_subqueries(
            predicate, parent_query_id=parent_query_id, target_node_id=filter_info["node_id"],
            scalar_kind="SCALAR_FILTER", clause=filter_info["clause"], filter_info=filter_info,
        )

    def _register_expression_subqueries(
        self,
        expression: exp.Expression,
        *,
        parent_query_id: str,
        target_node_id: str,
        scalar_kind: str,
        clause: str,
        output_name: str | None = None,
        filter_info: dict[str, Any] | None = None,
    ) -> None:
        """Keep each nested query tied to the expression that consumes it."""

        classified = {}
        for expression_type, arg, kind in ((exp.Exists, "this", "EXISTS"), (exp.In, "query", "IN")):
            for predicate in self._local_expressions(expression, expression_type):
                nested = self._unwrap_query(predicate.args.get(arg))
                if self._is_query(nested):
                    classified[id(nested)] = f"NOT_{kind}" if self._is_negated_predicate(predicate) else kind
        for nested in self._direct_subqueries(expression):
            case_context = self._subquery_case_context(nested, expression)
            if case_context:
                case_context["clause"] = clause
                if output_name:
                    case_context["output"] = output_name
            self._register_subquery_consumer(
                nested, kind=classified.get(id(nested), scalar_kind), parent_query_id=parent_query_id,
                target_node_id=target_node_id, filter_info=filter_info, case_context=case_context,
            )

    def _subquery_case_context(
        self, nested: exp.Expression, expression: exp.Expression,
    ) -> dict[str, Any] | None:
        """Walk through local enclosing expressions to find the actual CASE branches."""

        branches = []
        case_id = None
        child = nested
        while child is not expression and child.parent is not None:
            parent = child.parent
            if isinstance(parent, exp.Case):
                branch = {"this": "CASE operand", "default": "ELSE"}.get(child.arg_key)
                if branch:
                    branches.append(branch)
                case_id = self._case_ids.get(id(parent))
            elif isinstance(parent, exp.If) and isinstance(parent.parent, exp.Case) and parent.arg_key == "ifs":
                branch = {"this": "WHEN", "true": "THEN"}.get(child.arg_key)
                if branch:
                    branches.append(f"{branch} {parent.index + 1}")
            child = parent
        if not branches:
            return None
        branches.reverse()
        path = branches if len(branches) <= 12 else [*branches[:6], "…", *branches[-6:]]
        context = {"path": path}
        if case_id:
            context["case_id"] = case_id
        return context

    @staticmethod
    def _is_negated_predicate(predicate: exp.Expression) -> bool:
        ancestor = predicate.parent
        while isinstance(ancestor, exp.Paren):
            ancestor = ancestor.parent
        return isinstance(ancestor, exp.Not)

    def _direct_subqueries(self, expression: exp.Expression) -> Iterable[exp.Expression]:
        pending = [iter(expression.iter_expressions())]
        while pending:
            child = next(pending[-1], None)
            if child is None:
                pending.pop()
                continue
            if self._is_query(child):
                yield child
            else:
                pending.append(iter(child.iter_expressions()))

    def _register_subquery_consumer(
        self,
        nested: exp.Expression,
        *,
        kind: str,
        parent_query_id: str,
        target_node_id: str,
        filter_info: dict[str, Any] | None = None,
        case_context: dict[str, Any] | None = None,
    ) -> None:
        consumer = {
            "kind": kind,
            "parent_query_id": parent_query_id,
            "target_node_id": target_node_id,
            "filter_info": filter_info,
            "case_context": case_context,
        }
        consumers = self._subquery_consumers.setdefault(id(nested), [])
        if consumer not in consumers:
            consumers.append(consumer)

    def _analyze_non_source_subqueries(
        self,
        select: exp.Select,
        *,
        query_id: str,
        visible_ctes: Mapping[str, str],
        outer_sources: Mapping[str, _Source],
    ) -> None:
        # Direct FROM/JOIN subqueries have already been processed by
        # _register_source. Remaining query expressions are scalar, EXISTS,
        # IN, or correlated subqueries.
        for nested in self._direct_subqueries(select):
            if id(nested) in self._handled_query_expressions:
                continue
            consumers = self._subquery_consumers.get(id(nested), [])
            context = consumers[0]["kind"] if consumers else "SCALAR"
            child_id = self._analyze_query(
                nested,
                visible_ctes=visible_ctes,
                outer_sources=outer_sources,
                name=f"{context.lower()}_subquery",
                parent_query_id=query_id,
                subquery_context=context,
            )
            if not consumers:
                self._add_edge(child_id, query_id, "SCALAR_SUBQUERY")
                continue
            for consumer in consumers:
                if consumer["kind"] in {"EXISTS", "NOT_EXISTS", "IN", "NOT_IN"}:
                    self._link_predicate_subquery(child_id, consumer)
                else:
                    self._link_scalar_subquery(child_id, consumer)

    def _link_scalar_subquery(self, child_id: str, consumer: Mapping[str, Any]) -> None:
        """Flow a scalar SELECT's projected value into its enclosing expression."""

        outputs = self._query_output_nodes.get(child_id, [])
        if not outputs:
            self._add_warning("scalar_subquery_no_output", f"Scalar query {child_id} has no output.")
            return
        output = outputs[0]
        self._add_edge(
            child_id,
            consumer["target_node_id"],
            "SCALAR_SUBQUERY",
            parent_query_id=consumer["parent_query_id"],
            **self._subquery_case_attributes(consumer),
        )
        self._add_edge(
            output["id"],
            consumer["target_node_id"],
            "SCALAR_SUBQUERY_DERIVES_FROM",
            parent_query_id=consumer["parent_query_id"],
            child_query_id=child_id,
            position=1,
        )
        filter_info = consumer.get("filter_info")
        if filter_info is not None:
            filter_info["subqueries"].append(
                {"type": "SCALAR", "query_id": child_id, "output_column_id": output["id"]}
            )

    def _link_predicate_subquery(self, child_id: str, consumer: Mapping[str, Any]) -> None:
        """Attach a membership or existence query to its predicate."""

        target_node_id = consumer["target_node_id"]
        predicate_type = consumer["kind"]
        self._add_edge(
            child_id,
            target_node_id,
            f"{predicate_type}_SUBQUERY",
            parent_query_id=consumer["parent_query_id"],
            **self._subquery_case_attributes(consumer),
        )
        filter_info = consumer.get("filter_info")
        child_info = self._query_info_by_id[child_id]
        correlations = child_info["correlations"]
        if filter_info is not None:
            filter_info["subqueries"].append(
                {"type": predicate_type, "query_id": child_id, "correlations": correlations}
            )
            for correlation in correlations:
                for outer in correlation["outer_columns"]:
                    if outer not in filter_info["source_columns"]:
                        filter_info["source_columns"].append(outer)
                    if outer.get("column_node_id"):
                        self._add_edge(
                            outer["column_node_id"],
                            target_node_id,
                            "FILTER_USES",
                            column=outer["column"],
                            qualifier=outer.get("qualifier"),
                            via=correlation["type"],
                        )

    @staticmethod
    def _subquery_case_attributes(consumer: Mapping[str, Any]) -> dict[str, Any]:
        context = consumer.get("case_context")
        return {"case_context": context} if context else {}

    def _contains_aggregate(self, expression: exp.Expression) -> bool:
        window_functions = set()
        for window in self._local_expressions(expression, exp.Window):
            function = window.this
            while isinstance(function, (exp.IgnoreNulls, exp.RespectNulls, exp.Filter, exp.WithinGroup)):
                function = function.this
            window_functions.add(id(function))
        return any(
            id(aggregate) not in window_functions
            for aggregate in self._local_expressions(expression, exp.AggFunc)
        )

    def _summary(self) -> dict[str, Any]:
        node_values = list(self._nodes.values())
        joins = [join for block in self._query_blocks for join in block["joins"]]
        filters = [filter_ for block in self._query_blocks for filter_ in block["filters"]]
        correlations = [
            correlation for block in self._query_blocks for correlation in block["correlations"]
        ]
        return {
            "base_table_count": sum(node["kind"] == "table" for node in node_values),
            "base_tables": [
                {
                    "id": node["id"],
                    "name": node["label"],
                    "schema": node.get("schema"),
                    "table": node.get("table"),
                }
                for node in node_values
                if node["kind"] == "table"
            ],
            "cte_count": sum(node["kind"] == "cte" for node in node_values),
            "ctes": [
                {"id": node["id"], "name": node["name"], "columns": node.get("columns", [])}
                for node in node_values
                if node["kind"] == "cte"
            ],
            "query_block_count": len(self._query_blocks),
            "join_count": len(joins),
            "joins": joins,
            "filter_count": len(filters),
            "filters": filters,
            "correlation_count": len(correlations),
            "correlations": correlations,
        }
