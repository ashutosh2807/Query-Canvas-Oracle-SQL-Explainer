"""Parse SQL into flow and relationship graphs, optionally using catalog metadata."""

import re

import sqlglot
from sqlglot import exp


MAX_SQL_LENGTH = 100_000
_NODE_ORIGIN_DEFAULTS = {
    "TABLE": "unverified",
    "VIEW": "unverified",
    "CTE": "query",
    "INLINE VIEW": "query",
    "LATERAL INLINE VIEW": "query",
    "ROW SOURCE": "query",
    "QUERY RESULT": "query",
    "EXISTING ROWS": "query",
}
SUPPORTED_DIALECTS = {
    "oracle": "Oracle",
    "postgres": "PostgreSQL",
    "mysql": "MySQL",
    "sqlite": "SQLite",
    "tsql": "SQL Server",
    "snowflake": "Snowflake",
}


def _key(value):
    return str(value or "").strip().strip('"`[]').casefold()


def _display_table(table):
    parts = [getattr(table, part, None) for part in ("catalog", "db", "name")]
    return ".".join(str(part) for part in parts if part)


class SQLGraphAnalyzer:
    def __init__(self, dialect="oracle"):
        dialect = (dialect or "oracle").lower()
        if dialect not in SUPPORTED_DIALECTS:
            raise ValueError("Choose a supported SQL dialect.")
        self.dialect = dialect
        self.nodes = []
        self.edges = []
        self.relationships = []
        self.source_tables = set()
        self.target_tables = set()
        self.table_columns = {}
        self.unqualified_columns = set()
        self.operations = []
        self.bind_variables = set()
        self._ids = 0
        self._edge_keys = set()
        self._table_nodes = {}

    def _node(self, label, kind, detail="", **extra):
        self._ids += 1
        node = {
            "id": f"n{self._ids}",
            "label": str(label),
            "type": kind,
            "detail": detail or "",
        }
        if kind in _NODE_ORIGIN_DEFAULTS:
            node["origin"] = _NODE_ORIGIN_DEFAULTS[kind]
        node.update(extra)
        self.nodes.append(node)
        return node["id"]

    def _edge(self, source, target, label="", kind="FLOW"):
        if not source or not target:
            return
        key = (source, target, label, kind)
        if key in self._edge_keys:
            return
        self._edge_keys.add(key)
        self.edges.append({"from": source, "to": target, "label": label, "type": kind})

    def _operation(self, label, detail="", **extra):
        self.operations.append(label.split(" · ", 1)[0])
        return self._node(label, "OPERATION", detail, **extra)

    @staticmethod
    def _nearest_select(expression):
        parent = expression.parent
        while parent is not None:
            if isinstance(parent, exp.CTE):
                return None
            if isinstance(parent, exp.Select):
                return parent
            parent = parent.parent
        return None

    @staticmethod
    def _inside_cte(expression):
        parent = expression.parent
        while parent is not None:
            if isinstance(parent, exp.CTE):
                return True
            parent = parent.parent
        return False

    def _table_node(self, table, ctes):
        name = _display_table(table)
        cte_node = ctes.get(_key(table.name))
        if cte_node:
            return cte_node, table.alias_or_name
        key = _key(name)
        existing = self._table_nodes.get(key)
        if existing:
            return existing, table.alias_or_name
        if key == "dual" and self.dialect == "oracle":
            node_id = self._node("DUAL · one-row source", "ROW SOURCE", "Oracle's built-in one-row source.", shape="cte")
            self._table_nodes[key] = node_id
            return node_id, table.alias_or_name
        self.source_tables.add(name)
        node_id = self._node(name, "TABLE", "Source table")
        self._table_nodes[key] = node_id
        return node_id, table.alias_or_name

    def _query_tables(self, query, ctes):
        """Return direct FROM/JOIN inputs, excluding tables inside nested SELECTs."""
        inputs = []
        aliases = {}
        from_clause = query.args.get("from_")
        joins = query.args.get("joins") or []
        containers = []
        if from_clause is not None:
            containers.append(from_clause)
        containers.extend(joins)
        seen = set()

        for container in containers:
            for table in container.find_all(exp.Table):
                if self._nearest_select(table) is not query or id(table) in seen:
                    continue
                seen.add(id(table))
                node_id, alias = self._table_node(table, ctes)
                inputs.append((node_id, alias, table))
                aliases[_key(alias)] = _display_table(table)
                aliases[_key(table.name)] = _display_table(table)

        return inputs, aliases

    def _direct_nested_queries(self, query):
        nested = []
        for candidate in query.find_all(exp.Select):
            if candidate is query or self._nearest_select(candidate) is not query:
                continue
            nested.append(candidate)
        return nested

    @staticmethod
    def _nested_role(query):
        parent = query.parent
        while parent is not None:
            if isinstance(parent, exp.In):
                return "IN subquery"
            if isinstance(parent, exp.Exists):
                return "EXISTS subquery"
            if isinstance(parent, exp.From):
                return "derived table"
            if isinstance(parent, exp.Select):
                break
            parent = parent.parent
        return "subquery"

    def _build_ctes(self, with_clause, inherited_ctes=None):
        ctes = dict(inherited_ctes or {})
        if not with_clause:
            return ctes
        for cte in with_clause.expressions:
            name = cte.alias_or_name
            output = self._node(f"CTE · {name}", "CTE", cte.this.sql(dialect=self.dialect), shape="cte")
            ctes[_key(name)] = output
            cte_final = self._build_query(cte.this, f"CTE {name}", ctes)
            if cte_final:
                self._edge(cte_final, output, "produces", "CTE")
        return ctes

    def _condition_relationships(self, join, aliases, join_kind):
        condition = join.args.get("on")
        if condition is not None:
            details = condition.sql(dialect=self.dialect)
            pairs = []
            for equality in condition.find_all(exp.EQ):
                left = equality.this
                right = equality.expression
                if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
                    continue
                left_table = aliases.get(_key(left.table))
                right_table = aliases.get(_key(right.table))
                if not left_table or not right_table or left_table == right_table:
                    continue
                pairs.append((left_table, right_table, f"{left.table}.{left.name} = {right.table}.{right.name}"))
            if not pairs:
                target = join.args.get("this")
                target_alias = target.alias_or_name if isinstance(target, exp.Table) else ""
                right_table = aliases.get(_key(target_alias))
                left_tables = list(dict.fromkeys(value for value in aliases.values() if value != right_table))
                if left_tables and right_table:
                    pairs.append((left_tables[-1], right_table, f"{join_kind} JOIN condition"))
        else:
            using = join.args.get("using") or []
            target = join.args.get("this")
            target_alias = target.alias_or_name if isinstance(target, exp.Table) else ""
            right_table = aliases.get(_key(target_alias))
            left_tables = list(dict.fromkeys(value for value in aliases.values() if value != right_table))
            if not using or not right_table or not left_tables:
                return
            left_table = left_tables[-1]
            details = f"USING ({', '.join(item.sql(dialect=self.dialect) for item in using)})"
            pairs = [(left_table, right_table, f"{left_table}.{item.name} = {right_table}.{item.name}") for item in using]

        for left_table, right_table, label in pairs:
            relationship = {
                "from": left_table,
                "to": right_table,
                "label": label,
                "join": join_kind,
                "detail": details,
            }
            self.relationships.append(relationship)

    def _collect_table_columns(self, query, aliases):
        """Collect columns referenced by each table alias in this SELECT."""
        known_tables = set(aliases.values())
        only_table = next(iter(known_tables)) if len(known_tables) == 1 else None
        for column in query.find_all(exp.Column):
            if self._nearest_select(column) is not query or not column.name:
                continue
            if column.name == "*":
                if column.table:
                    table_name = aliases.get(_key(column.table))
                    if table_name:
                        self.table_columns.setdefault(table_name, set()).add("*")
                else:
                    for table_name in known_tables:
                        self.table_columns.setdefault(table_name, set()).add("*")
                continue
            table_name = aliases.get(_key(column.table)) if column.table else only_table
            if table_name:
                self.table_columns.setdefault(table_name, set()).add(column.name)
            elif not column.table:
                self.unqualified_columns.add(column.name)

    def _build_query(self, query, block="SELECT", inherited_ctes=None):
        ctes = self._build_ctes(query.args.get("with_"), inherited_ctes)

        if isinstance(query, exp.SetOperation):
            left = self._build_query(query.this, f"{block} · left", ctes)
            right = self._build_query(query.expression, f"{block} · right", ctes)
            operation = self._operation(query.key.upper(), query.sql(dialect=self.dialect))
            self._edge(left, operation, "left input")
            self._edge(right, operation, "right input")
            return operation

        if not isinstance(query, exp.Select):
            nested = query.find(exp.Select)
            return self._build_query(nested, block, ctes) if nested else None

        direct_inputs, aliases = self._query_tables(query, ctes)
        nested_outputs = []
        for nested in self._direct_nested_queries(query):
            nested_final = self._build_query(nested, f"{block} · {self._nested_role(nested)}", ctes)
            if not nested_final:
                continue
            role = self._nested_role(nested)
            if role == "derived table":
                alias = getattr(nested.parent, "alias_or_name", None) or "Unnamed subquery"
                derived = self._node(alias, "INLINE VIEW", "Subquery used as a table source", shape="cte")
                self._edge(nested_final, derived, "produces", "OUTPUT")
                direct_inputs.append((derived, alias, None))
                aliases[_key(alias)] = alias
            else:
                nested_outputs.append((nested_final, role))

        self._collect_table_columns(query, aliases)

        joins = query.args.get("joins") or []
        joined_table_ids = set()
        for join in joins:
            target = join.args.get("this")
            if target is not None:
                joined_table_ids.update(
                    id(table) for table in target.find_all(exp.Table)
                    if self._nearest_select(table) is query
                )
        flow = [item[0] for item in direct_inputs if item[2] is None or id(item[2]) not in joined_table_ids]

        if not joins and len(flow) > 1:
            cross_join = self._operation("JOIN · CROSS", "Multiple tables are listed in the FROM clause")
            for upstream in flow:
                self._edge(upstream, cross_join, "cross join input")
            flow = [cross_join]

        for join in joins:
            join_target = join.args.get("this")
            join_inputs = []
            if join_target is not None:
                for table in join_target.find_all(exp.Table):
                    if self._nearest_select(table) is query:
                        existing = next((item[0] for item in direct_inputs if item[2] is table), None)
                        if existing:
                            join_inputs.append(existing)
                        else:
                            node_id, _ = self._table_node(table, ctes)
                            join_inputs.append(node_id)
            kind = join.args.get("kind") or join.args.get("side") or "INNER"
            label = f"JOIN · {str(kind).upper()}".strip()
            detail = join.args.get("on").sql(dialect=self.dialect) if join.args.get("on") else "Join condition not specified"
            operation = self._operation(label, detail)
            for upstream in flow + join_inputs:
                self._edge(upstream, operation, "join input")
            self._condition_relationships(join, aliases, str(kind).upper())
            flow = [operation]

        steps = []
        where = query.args.get("where")
        if where:
            steps.append((f"FILTER · WHERE", where.sql(dialect=self.dialect)))
        group = query.args.get("group")
        aggregates = [
            aggregate for aggregate in query.find_all(exp.AggFunc)
            if self._nearest_select(aggregate) is query
        ]
        if group:
            group_count = len(group.expressions)
            steps.append((f"GROUP BY · {group_count} key(s)", group.sql(dialect=self.dialect)))
        if aggregates:
            aggregate_detail = ", ".join(aggregate.sql(dialect=self.dialect) for aggregate in aggregates)
            steps.append((f"AGGREGATE · {len(aggregates)} function(s)", aggregate_detail))
        having = query.args.get("having")
        if having:
            steps.append(("FILTER · HAVING", having.sql(dialect=self.dialect)))
        windows = [
            window for window in query.find_all(exp.Window)
            if self._nearest_select(window) is query
        ]
        if windows:
            steps.append((f"WINDOW · {len(windows)} function(s)", ", ".join(window.sql(dialect=self.dialect) for window in windows)))
        qualify = query.args.get("qualify")
        if qualify:
            steps.append(("FILTER · QUALIFY", qualify.sql(dialect=self.dialect)))
        connect_by = query.args.get("connect")
        if connect_by:
            steps.append(("HIERARCHY · CONNECT BY", connect_by.sql(dialect=self.dialect)))
        start_with = query.args.get("start")
        if start_with:
            steps.append(("HIERARCHY · START WITH", start_with.sql(dialect=self.dialect)))
        projection = query.args.get("expressions") or []
        projection_index = len(steps)
        steps.append((f"PROJECT · {len(projection)} field(s)", ", ".join(item.sql(dialect=self.dialect) for item in projection)))
        if query.args.get("distinct"):
            steps.append(("DISTINCT", "Remove duplicate rows"))
        order = query.args.get("order")
        if order:
            steps.append(("SORT · ORDER BY", order.sql(dialect=self.dialect)))
        limit = query.args.get("limit") or query.args.get("fetch")
        if limit:
            steps.append(("LIMIT", limit.sql(dialect=self.dialect)))
        offset = query.args.get("offset")
        if offset:
            steps.append(("OFFSET", offset.sql(dialect=self.dialect)))

        first_operation = None
        for index, (label, detail) in enumerate(steps):
            if index == projection_index:
                fields = [
                    {"name": item.alias_or_name or f"expression_{position}",
                     "expression": item.unalias().sql(dialect=self.dialect)}
                    for position, item in enumerate(projection, start=1)
                ]
                operation = self._operation(label, detail, projection_fields=fields)
            else:
                operation = self._operation(label, detail)
            if not first_operation:
                first_operation = operation
                for upstream in flow:
                    self._edge(upstream, operation, "input")
            elif flow:
                self._edge(flow[-1], operation, "then")
            remaining_nested = []
            for nested_final, role in nested_outputs:
                is_filter_query = role in {"IN subquery", "EXISTS subquery"}
                if (is_filter_query and label.startswith("FILTER · WHERE")) or (
                    not is_filter_query and label.startswith("PROJECT")
                ):
                    self._edge(nested_final, operation, role, "SUBQUERY")
                else:
                    remaining_nested.append((nested_final, role))
            nested_outputs = remaining_nested
            flow = [operation]

        return flow[-1] if flow else None

    @staticmethod
    def _target_table(statement):
        target = statement.args.get("this")
        while isinstance(target, (exp.Schema, exp.Subquery)):
            target = target.this
        if isinstance(target, exp.Table):
            return _display_table(target)
        if target is not None:
            return target.sql()
        return ""

    def _build_statement(self, statement):
        for bind in statement.find_all(exp.Placeholder):
            self.bind_variables.add(bind.sql(dialect=self.dialect))

        dml_types = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create)
        if not isinstance(statement, dml_types):
            return self._build_query(statement)

        operation_name = statement.key.upper()
        if isinstance(statement, exp.Create):
            create_kind = statement.args.get("kind")
            if create_kind:
                operation_name = f"CREATE {str(create_kind).upper()}"
        target_name = self._target_table(statement)
        target_id = self._node(target_name or "Target", "TABLE", f"Target of {operation_name}")
        if target_name:
            self.target_tables.add(target_name)
        existing_rows_id = None
        if operation_name in {"UPDATE", "DELETE", "MERGE"}:
            existing_rows_id = self._node(
                target_name or "Existing rows", "TABLE", "Existing rows before the change"
            )

        ctes = self._build_ctes(statement.args.get("with_"))
        payload = statement.args.get("expression")
        final = self._build_query(payload, inherited_ctes=ctes) if isinstance(payload, exp.Query) else None
        nested_outputs = []
        if not final and isinstance(statement, (exp.Update, exp.Delete, exp.Merge)):
            for nested in statement.find_all(exp.Select):
                if self._nearest_select(nested) is None and not self._inside_cte(nested):
                    nested_final = self._build_query(nested, f"{operation_name} subquery", ctes)
                    if nested_final:
                        nested_outputs.append((nested_final, self._nested_role(nested)))
        if not final and isinstance(statement, (exp.Update, exp.Delete, exp.Merge)):
            source_ids = []
            for table in statement.find_all(exp.Table):
                if self._nearest_select(table) is not None or self._inside_cte(table):
                    continue
                if _display_table(table) == target_name:
                    continue
                source_name = _display_table(table)
                self.source_tables.add(source_name)
                source_id = self._node(source_name, "TABLE", "Source table")
                source_ids.append(source_id)
            where = statement.args.get("where")
            if where:
                filter_id = self._operation("FILTER · WHERE", where.sql(dialect=self.dialect))
                for source_id in [existing_rows_id] + source_ids:
                    self._edge(source_id, filter_id, "rows to check")
                for nested_final, role in nested_outputs:
                    self._edge(nested_final, filter_id, role, "SUBQUERY")
                nested_outputs = []
                final = filter_id
            elif source_ids:
                final = source_ids[0]

        if not final and isinstance(statement, exp.Insert):
            final = self._operation("VALUES", statement.sql(dialect=self.dialect))

        operation = self._operation(operation_name, statement.sql(dialect=self.dialect))
        if final:
            self._edge(final, operation, "rows")
        for nested_final, role in nested_outputs:
            self._edge(nested_final, operation, role, "SUBQUERY")
        if existing_rows_id:
            self._edge(existing_rows_id, operation, "existing rows")
        self._edge(operation, target_id, "writes", "OUTPUT")
        return target_id

    def analyze(self, sql):
        if not sql or not sql.strip():
            raise ValueError("Enter a SQL query to build its graph.")
        if len(sql) > MAX_SQL_LENGTH:
            raise ValueError(f"Queries must be {MAX_SQL_LENGTH:,} characters or shorter.")

        statements = sqlglot.parse(sql, read=self.dialect)
        statements = [statement for statement in statements if statement is not None]
        if not statements:
            raise ValueError("No SQL statement was found.")
        for statement in statements:
            self._build_statement(statement)

        # Record bind variables even when their syntax differs by dialect.
        for bind in re.findall(r"(?<!:):[A-Za-z_][A-Za-z0-9_$#]*|\$\d+|\?[0-9]*", sql):
            self.bind_variables.add(bind)

        # Relationship endpoints are table cards in the ER view.
        unique_relationships = []
        seen_relationships = set()
        for relation in self.relationships:
            key = (relation["from"], relation["to"], relation["label"])
            if key not in seen_relationships:
                seen_relationships.add(key)
                unique_relationships.append(relation)
        self.relationships = unique_relationships

        relation_origins = {
            node["label"]: node["origin"]
            for node in self.nodes if node.get("origin") in {"database", "query", "unverified"}
            and node.get("type") in {"TABLE", "VIEW", "CTE", "INLINE VIEW", "LATERAL INLINE VIEW", "ROW SOURCE"}
        }

        return {
            "nodes": self.nodes,
            "edges": self.edges,
            "relationships": self.relationships,
            "table_columns": {
                table: sorted(columns, key=str.casefold)
                for table, columns in sorted(self.table_columns.items(), key=lambda item: item[0].casefold())
            },
            "relation_origins": relation_origins,
            "catalog_columns": {},
            "unqualified_columns": sorted(self.unqualified_columns, key=str.casefold),
            "source_tables": sorted(self.source_tables),
            "target_tables": sorted(self.target_tables),
            "operations": list(dict.fromkeys(self.operations)),
            "bind_variables": sorted(self.bind_variables),
            "statement_count": len(statements),
            "dialect": SUPPORTED_DIALECTS[self.dialect],
        }


def _is_oracle_dual(relation):
    return relation.get("kind") == "table" and relation.get("catalog_lookup") in ([None, "DUAL"], ["SYS", "DUAL"])


def _oracle_lineage_to_report(lineage, *, metadata_requested=False):
    """Project one Oracle lineage model into the report's flow and ER views."""
    graph = lineage.get("graph") or {}
    graph_nodes = graph.get("nodes") or []
    graph_edges = graph.get("edges") or []
    query_blocks = lineage.get("query_blocks") or []
    raw_nodes = {node.get("id"): node for node in graph_nodes if node.get("id")}
    blocks = {block.get("id"): block for block in query_blocks if block.get("id")}
    parent_by_block = {
        node["id"]: node.get("parent_query_id")
        for node in graph_nodes if node.get("kind") == "query_block"
    }
    relation_kinds = {"table", "cte", "subquery", "source_expression", "lateral_subquery", "join_operand"}
    relations = {node["id"]: node for node in graph_nodes if node.get("kind") in relation_kinds and node.get("id")}

    relation_names = {}
    used_names = set()
    next_suffix = {}
    # Physical table names take priority over local aliases that reuse them.
    for relation_id, relation in sorted(
        relations.items(), key=lambda item: (item[1]["kind"] == "join_operand", item[1]["kind"] != "table"),
    ):
        name = str(relation.get("label") or relation.get("table") or "") if relation["kind"] == "table" else str(
            relation.get("alias") or relation.get("name") or relation.get("label") or ""
        )
        if not name:
            continue
        unique_name = name
        name_key = _key(name)
        suffix = next_suffix.get(name_key, 2)
        while _key(unique_name) in used_names:
            unique_name = f"{name} ({suffix})"
            suffix += 1
        next_suffix[name_key] = suffix
        used_names.add(_key(unique_name))
        relation_names[relation_id] = unique_name

    def is_dual(relation_id):
        return _is_oracle_dual(relations.get(relation_id, {}))

    def relation_origin(relation_id):
        relation = relations[relation_id]
        if relation["kind"] != "table":
            return "query"
        if relation.get("columns"):
            return "database"
        return "metadata-unavailable" if metadata_requested and not is_dual(relation_id) else "unverified"

    parents_with_subqueries = {parent for parent in parent_by_block.values() if parent}
    modifiers = ("distinct", "has_with", "joins", "filters", "group_by", "hierarchy",
                 "windows", "order_by", "row_limiting", "source_modifiers")

    def literal_block(block):
        sources = block.get("sources") or []
        projections = block.get("select_items") or []
        if len(sources) != 1 or not is_dual(sources[0].get("relation_id")) or not projections:
            return False
        if block["id"] in parents_with_subqueries:
            return False
        return all(not (item.get("source_columns") or item.get("is_aggregate")) for item in projections)

    # Query blocks are recorded before their children. Count constant rows
    # bottom up, using zero for branches that must remain in the diagram.
    constant_rows = {}
    for block_id, block in reversed(blocks.items()):
        if any(block.get(modifier) for modifier in modifiers):
            continue
        operation = block.get("set_operation") or {}
        members = operation.get("members") or []
        if not operation:
            if literal_block(block):
                constant_rows[block_id] = 1
        elif (
            len(members) >= 2
            and operation.get("operation") == "UNION"
            and operation.get("distinct") is False
            and all(member in constant_rows for member in members)
        ):
            constant_rows[block_id] = sum(constant_rows[member] for member in members)

    collapsed_roots = []
    for block_id in blocks:
        parent = parent_by_block.get(block_id)
        if block_id in constant_rows and parent not in constant_rows:
            collapsed_roots.append(block_id)
    collapsed_to = {}

    ui_nodes = []
    ui_edges = []
    operation_labels = []
    edge_keys = set()
    operation_index = 0

    def diagram_text(value, limit=6000):
        text = str(value or "")
        if len(text) <= limit:
            return text
        suffix = "\n… preview shortened; the complete SQL is available in the editor below."
        return text[: max(0, limit - len(suffix))].rstrip() + suffix

    def add_node(label, node_type, detail="", shape=None, **extra):
        nonlocal operation_index
        operation_index += 1
        node = {
            "id": f"oracle-map-{operation_index}", "label": diagram_text(label, 240),
            "type": node_type, "detail": diagram_text(detail),
        }
        if node_type in _NODE_ORIGIN_DEFAULTS:
            node["origin"] = _NODE_ORIGIN_DEFAULTS[node_type]
        if shape:
            node["shape"] = shape
        node.update(extra)
        ui_nodes.append(node)
        if node_type == "OPERATION":
            operation_labels.append(str(label).split(" · ", 1)[0])
        return node["id"]

    def add_edge(source, target, label="", edge_type="FLOW"):
        if not source or not target or source == target:
            return
        key = (source, target, label, edge_type)
        if key in edge_keys:
            return
        edge_keys.add(key)
        edge_label = diagram_text(label, 1200)
        ui_edges.append({
            "id": f"oracle-edge-{len(ui_edges) + 1}", "from": source, "to": target,
            "label": edge_label, "type": edge_type, "detail": diagram_text(label or edge_type, 1200),
        })

    relation_columns = {}
    for node in graph_nodes:
        if node.get("kind") in {"source_column", "relation_column"} and node.get("relation_id") and node.get("name") not in {None, "", "*"}:
            relation_columns.setdefault(node["relation_id"], set()).add(str(node["name"]))

    def collect_references(items):
        references = []
        for item in items or []:
            if isinstance(item, dict):
                if "source_columns" in item and isinstance(item["source_columns"], list):
                    references.extend(item["source_columns"])
                for key in ("prior_columns", "child_columns", "start_with_columns", "connect_by_columns"):
                    references.extend(item.get(key) or [])
        return references

    # A derived relation has a column node for every defined output. Its used
    # columns come only from SQL clauses that consume those outputs.
    derived_used_columns = {}
    for block in query_blocks:
        references = collect_references([block.get("hierarchy")])
        for clause in ("select_items", "filters", "joins", "group_by", "order_by"):
            references.extend(collect_references(block.get(clause)))
        for reference in references:
            node = raw_nodes.get(reference.get("column_node_id"), {})
            if node.get("kind") != "relation_column" or node.get("relation_id") not in relations:
                continue
            relation_id = node["relation_id"]
            column = node.get("name")
            used = derived_used_columns.setdefault(relation_id, set())
            if column == "*" and reference.get("star"):
                used.update(name for name in relations[relation_id].get("columns", []) if name != "*")
            elif column and column != "*":
                used.add(column)

    lineage_input_kinds = {
        "DERIVES_FROM", "SET_DERIVES_FROM", "SCALAR_SUBQUERY_DERIVES_FROM", "MATERIALIZES",
    }
    lineage_inputs = {}
    for edge in graph_edges:
        if edge.get("kind") in lineage_input_kinds:
            lineage_inputs.setdefault(edge.get("target"), []).append(edge)

    def base_column_sources(start_id, alias_hint=None):
        """Follow a derived column back to its physical table columns."""
        if not start_id:
            return []
        found = {}
        pending = [(start_id, alias_hint or "")]
        visited = set()
        while pending:
            node_id, alias = pending.pop()
            visit_key = (node_id, alias)
            if not node_id or visit_key in visited:
                continue
            visited.add(visit_key)
            node = raw_nodes.get(node_id) or {}
            if node.get("kind") == "source_column" and node.get("name") not in {None, "", "*"}:
                table = relation_names.get(node.get("relation_id")) or node.get("relation_name") or ""
                column = str(node["name"])
                label = f"{table}.{column}" if table else str(node.get("label") or column)
                source = {"table": table, "alias": alias or None, "column": column, "label": label}
                found[(table.casefold(), column.casefold(), (alias or "").casefold())] = source
                continue
            for edge in reversed(lineage_inputs.get(node_id, [])):
                pending.append((edge.get("source"), edge.get("qualifier") or alias))
        return list(found.values())

    def distinct_column_sources(sources):
        unique = {}
        for source in sources:
            key = (source["label"].casefold(), (source.get("alias") or "").casefold())
            unique.setdefault(key, source)
        return list(unique.values())

    def input_column_mappings(references):
        mappings = []
        for reference in references or []:
            column_id = reference.get("column_node_id")
            sources = base_column_sources(column_id, reference.get("alias"))
            if not sources and reference.get("column") and reference.get("column") != "*":
                relation_id = reference.get("relation_id")
                table = relation_names.get(relation_id) or reference.get("relation") or ""
                column = str(reference["column"])
                alias = reference.get("alias") or reference.get("qualifier")
                label = f"{table}.{column}" if table else column
                sources = [{"table": table, "alias": alias, "column": column, "label": label}]
            mappings.extend(sources)
        return distinct_column_sources(mappings)

    def projection_column_sources(item):
        sources = input_column_mappings(item.get("source_columns") or [])
        # The local expression intentionally excludes child SELECT scopes.
        # Use the analyzer's scalar value edges to include those inputs too.
        for edge in lineage_inputs.get(item["node_id"], []):
            if edge["kind"] == "SCALAR_SUBQUERY_DERIVES_FROM":
                sources.extend(base_column_sources(edge["source"]))
        return distinct_column_sources(sources)

    def output_mapping(output, output_id, expression=None):
        return {
            "output": str(output or "expression"),
            "expression": str(expression or ""),
            "sources": base_column_sources(output_id),
        }

    def mapped_references(items):
        return input_column_mappings(collect_references(items))

    def query_relation_column_mappings():
        by_relation = {}
        for node in graph_nodes:
            if node.get("kind") != "relation_column" or not node.get("relation_id"):
                continue
            sources = base_column_sources(node.get("id"))
            if sources:
                by_relation.setdefault(node["relation_id"], []).append({
                    "output": str(node.get("name") or node.get("label") or "column"),
                    "expression": "",
                    "sources": sources,
                })
        return by_relation

    derived_column_mappings = query_relation_column_mappings()

    # Inline constant SELECT/UNION chains (often SELECT ... FROM DUAL) are
    # shown as one derived row source instead of dozens of fake DUAL tables.
    for root_id in collapsed_roots:
        block = blocks[root_id]
        rows = constant_rows[root_id]
        columns = raw_nodes.get(root_id, {}).get("output_columns") or []
        set_info = block.get("set_operation") or {}
        operation = "UNION ALL" if set_info else "SELECT"
        detail = f"{rows} inline row(s) · {operation}"
        if columns:
            detail += "\nColumns: " + ", ".join(str(column) for column in columns)
        if block.get("sql"):
            detail += "\n\n" + block["sql"]
        inline_id = add_node(f"INLINE DATA · {rows} ROW{'S' if rows != 1 else ''}", "OPERATION", detail, shape="operation", origin="query")
        pending = [root_id]
        while pending:
            block_id = pending.pop()
            collapsed_to[block_id] = inline_id
            operation = blocks[block_id].get("set_operation") or {}
            pending.extend(operation.get("members") or [])

    visible_sources = {
        source.get("relation_id")
        for block_id, block in blocks.items() if block_id not in collapsed_to
        for source in block.get("sources") or []
    }
    statement_records = lineage.get("statements") or [{
        "kind": "SELECT", "root_query_id": lineage.get("root_query_id"), "result_id": "result:1",
    }]
    standalone_sources = {relation_id for statement in statement_records
                          for relation_id in statement.get("source_relation_ids") or []}
    target_ids = {statement["target_relation_id"] for statement in statement_records if statement.get("target_relation_id")}
    columns_by_relation = {}
    report_relation_nodes = {}
    query_source_roles = {
        "cte": ("CTE", "Common table expression defined in WITH"),
        "subquery": ("INLINE VIEW", "Subquery used as a table source"),
        "lateral_subquery": ("LATERAL INLINE VIEW", "Inline view that can reference other sources in its scope"),
        "source_expression": ("ROW SOURCE", "Table source provided by an expression"),
    }
    for relation_id, relation in relations.items():
        kind = relation["kind"]
        if kind == "join_operand":
            continue
        is_dual_relation = is_dual(relation_id)
        if is_dual_relation and relation_id not in visible_sources:
            continue
        name = "DUAL · one-row source" if is_dual_relation else relation_names.get(relation_id)
        if not name:
            continue
        known_columns = relation.get("columns") or []
        origin = relation_origin(relation_id)
        referenced_columns = relation_columns.get(relation_id, set())
        if kind == "table" and known_columns:
            columns = [*known_columns, *sorted(referenced_columns - set(known_columns), key=str.casefold)]
        else:
            columns = sorted(set(known_columns) | referenced_columns, key=str.casefold)
        columns_by_relation[relation_id] = columns
        if relation_id in target_ids and relation_id not in visible_sources | standalone_sources:
            continue
        if is_dual_relation:
            ui_type, detail = "ROW SOURCE", "Oracle's built-in one-row source."
        elif kind == "table":
            ui_type, detail = "TABLE", "Source table"
        else:
            ui_type, detail = query_source_roles[kind]
        shape = "strong-entity" if ui_type == "TABLE" else "cte"
        report_relation_nodes[relation_id] = add_node(
            name, ui_type, detail, shape=shape, columns=columns, origin=origin,
            used_columns=sorted(referenced_columns if kind == "table" else derived_used_columns.get(relation_id, ()),
                                key=str.casefold),
            **({"column_mappings": derived_column_mappings[relation_id]}
               if relation_id in derived_column_mappings else {}),
            **({"catalog_columns": list(known_columns)} if origin == "database" else {}),
        )

    def mapped_relation(relation_id):
        return report_relation_nodes.get(relation_id)

    block_entries = {}
    block_finals = {}
    block_stages = {}
    block_project_steps = {}
    block_case_steps = {}
    case_display_names = {}
    parameter_steps = {}
    consumer_steps = {}

    def append_step(block_id, label, detail="", **extra):
        node_id = add_node(label, "OPERATION", detail, shape="operation", **extra)
        block_stages.setdefault(block_id, []).append((node_id,))
        return node_id

    def add_order_and_limit(block_id, block):
        order_by = block.get("order_by") or []
        if order_by:
            hierarchy = block.get("hierarchy") or {}
            sort = "ORDER SIBLINGS BY" if hierarchy.get("order_siblings_by") else "ORDER BY"
            step = append_step(
                block_id, f"SORT · {sort}", ", ".join(item["expression"] for item in order_by),
                column_inputs=mapped_references(order_by),
            )
            for item in order_by:
                consumer_steps[item.get("node_id")] = step
        row_limiting = block.get("row_limiting") or {}
        if row_limiting:
            limit_detail = ", ".join(f"{key.upper()} {value}" for key, value in row_limiting.items() if value is not None)
            append_step(block_id, "ROW LIMIT", limit_detail)

    def add_filters(block_id, filters, clause):
        for item in filters:
            if item.get("clause") != clause:
                continue
            label = f"FILTER · {clause}"
            if clause == "WHERE" and item.get("uses_rownum"):
                label = "FILTER · ROWNUM"
            step = append_step(
                block_id, label, item.get("condition") or "",
                column_inputs=input_column_mappings(item.get("source_columns") or []),
            )
            consumer_steps[item.get("node_id")] = step

    def join_label(join_type, condition, using):
        if condition:
            return condition
        if using:
            return f"USING ({', '.join(using)})"
        return join_type if join_type.endswith("APPLY") else f"{join_type} JOIN"

    def case_detail(cases):
        outputs = list(dict.fromkeys(str(case["output"]) for case in cases if case.get("output")))
        lines = ["CASE outputs: " + ", ".join(outputs)] if outputs else ["CASE branches"]
        for case in cases[:8]:
            if case.get("output"):
                lines.append(f"\n{case['output']}")
            if case.get("operand"):
                lines.append(f"CASE {case['operand']}")
            for index, branch in enumerate(case.get("branches", [])[:6], start=1):
                lines.extend((f"WHEN {index}: {branch['when']}", f"THEN {index}: {branch['then']}"))
            branch_count = case.get("branch_count", len(case.get("branches", [])))
            if branch_count > 6:
                lines.append(f"+{branch_count - 6} more WHEN branches")
            if case.get("else"):
                lines.append(f"ELSE: {case['else']}")
            else:
                lines.append("ELSE: NULL (implicit)")
            if case.get("nested_case_count"):
                lines.append(f"Nested CASE expressions: {case['nested_case_count']}")
        if len(cases) > 8:
            lines.append(f"+{len(cases) - 8} more CASE expressions")
        return "\n".join(lines)

    for block_id, block in blocks.items():
        if block_id in collapsed_to:
            continue
        set_info = block.get("set_operation") or {}
        if set_info:
            label = f"SET · {str(set_info.get('operation') or 'UNION').upper()}"
            if set_info.get("distinct") is False:
                label += " ALL"
            append_step(block_id, label, block.get("sql") or "Set operation combines query branches.")
            add_order_and_limit(block_id, block)
            continue

        for join in block.get("joins") or []:
            join_type = str(join.get("type") or "JOIN").upper()
            condition = join_label(join_type, join.get("condition"), join.get("using"))
            partition_details = [
                f"{source.get('alias')}: PARTITION BY ({source.get('partition_by')})"
                for source in join.get("partitioned_sources") or []
            ]
            if partition_details:
                condition += "\n" + "\n".join(partition_details)
            step = append_step(
                block_id, f"JOIN · {join_type}", condition,
                column_inputs=input_column_mappings(join.get("source_columns") or []),
            )
            consumer_steps[join.get("condition_node_id")] = step
        for source in block.get("parameter_inputs") or []:
            relation_id = source["relation_id"]
            name = relation_names[relation_id]
            columns = columns_by_relation[relation_id]
            detail = "Values supplied to the query."
            if columns:
                detail += "\n" + ", ".join(columns)
            step = append_step(block_id, f"Query inputs · {name}", detail)
            parameter_steps.setdefault(block_id, []).append((relation_id, step))
        hierarchy = block.get("hierarchy") or {}
        if hierarchy:
            hierarchy_detail = "\n".join(part for part in [
                f"START WITH {hierarchy.get('start_with')}" if hierarchy.get("start_with") else "",
                f"CONNECT BY {hierarchy.get('connect_by')}" if hierarchy.get("connect_by") else "",
                "NOCYCLE" if hierarchy.get("nocycle") else "",
            ] if part)
            append_step(block_id, "HIERARCHY · CONNECT BY", hierarchy_detail or "Oracle hierarchical query")
        filters = block.get("filters") or []
        add_filters(block_id, filters, "WHERE")
        groups = block.get("group_by") or []
        if groups:
            expressions = [str(item.get("expression") if isinstance(item, dict) else item) for item in groups]
            append_step(
                block_id, f"GROUP BY · {len(expressions)} key(s)", ", ".join(expressions),
                column_inputs=mapped_references(groups),
            )
        aggregates = [item for item in block.get("select_items") or [] if item.get("is_aggregate")]
        if aggregates:
            append_step(
                block_id, f"AGGREGATE · {len(aggregates)} expression(s)",
                ", ".join(f"{item.get('output')}: {item.get('expression')}" for item in aggregates),
                column_inputs=mapped_references(aggregates),
            )
        add_filters(block_id, filters, "HAVING")
        windows = block.get("windows") or []
        if windows:
            append_step(
                block_id, f"WINDOW · {len(windows)} function(s)",
                ", ".join(item.get("expression", "") for item in windows),
                column_inputs=mapped_references(windows),
            )
        add_filters(block_id, filters, "QUALIFY")
        projection_cards = []
        cases = block.get("case_expressions") or []
        if cases:
            counts = {}
            for case in cases:
                output = case.get("output") or "CASE"
                counts[output] = counts.get(output, 0) + 1
            positions = {}
            for case in cases:
                output = case.get("output") or "CASE"
                positions[output] = positions.get(output, 0) + 1
                if case.get("id"):
                    case_display_names[case["id"]] = f"{output} (CASE {positions[output]})" if counts[output] > 1 else output
            projection_cards.append((
                f"CASE · {len(cases)} expression(s)", case_detail(cases),
                {"column_inputs": mapped_references(cases)},
            ))
        projections = block.get("select_items") or []
        case_outputs = {case["output_node_id"] for case in cases}
        computed = [item for item in projections if item["is_computed"] and item["node_id"] not in case_outputs]
        if computed:
            computed_outputs = ", ".join(str(item.get("output") or "expression") for item in computed)
            projection_cards.append((
                f"COMPUTE · {len(computed)} expression(s)", f"Computed output fields: {computed_outputs}",
                {"column_inputs": mapped_references(computed)},
            ))
        direct = [item for item in projections if not item["is_computed"]]
        if projection_cards and direct:
            direct_detail = "\n".join(f"{item['output']}: {item['expression']}" for item in direct)
            projection_cards.append((
                f"COLUMNS · {len(direct)} field(s)", direct_detail,
                {"column_inputs": mapped_references(direct)},
            ))
        if projection_cards:
            # These cards describe sibling SELECT expressions, even when
            # only one card has additional dependencies such as subqueries.
            metadata = {"projection_group": block_id} if len(projection_cards) > 1 else {}
            stage = tuple(
                add_node(label, "OPERATION", detail, shape="operation", **metadata, **extra)
                for label, detail, extra in projection_cards
            )
            block_stages.setdefault(block_id, []).append(stage)
            if cases:
                block_case_steps[block_id] = stage[0]
        projection_detail = "\n".join(f"{item.get('output')}: {item.get('expression')}" for item in projections)
        projection_fields = [
            {
                "name": item["output"],
                "expression": diagram_text(item["value_expression"]),
                "sources": projection_column_sources(item),
            }
            for item in projections
        ]
        block_project_steps[block_id] = append_step(
            block_id, f"PROJECT · {len(projections)} field(s)",
            projection_detail or block.get("sql") or "Query projection",
            projection_fields=projection_fields,
            column_inputs=distinct_column_sources(source for field in projection_fields for source in field["sources"]),
        )
        if block.get("distinct"):
            append_step(block_id, "DISTINCT", "Remove duplicate projected rows")
        add_order_and_limit(block_id, block)

    for node in graph_nodes:
        if node["kind"] == "output_column" and node.get("query_id") in block_project_steps:
            consumer_steps[node["id"]] = block_project_steps[node["query_id"]]

    for block_id, stages in block_stages.items():
        block_entries[block_id], block_finals[block_id] = stages[0][0], stages[-1][0]
    for block_id, replacement in collapsed_to.items():
        if block_id in blocks:
            block_entries[block_id] = replacement
            block_finals[block_id] = replacement

    # Wire relational inputs through each stage and its parallel cards.
    for block_id, block in blocks.items():
        stages = block_stages.get(block_id) or []
        if not stages:
            continue
        for previous, current in zip(stages, stages[1:]):
            label = "then"
            if len(previous) > 1:
                label = "output field"
            elif len(current) > 1:
                label = "select input"
            for source in previous:
                for target in current:
                    add_edge(source, target, label)
        if block.get("set_operation"):
            for member in (block.get("set_operation") or {}).get("members") or []:
                add_edge(block_finals.get(member), stages[0][0], "set input", "SUBQUERY")
            continue

        unused_inputs = {source["relation_id"]: mapped_relation(source["relation_id"])
                         for source in block.get("sources") or []}
        for modifier in block.get("source_modifiers") or []:
            relation_id = modifier["source_relation_id"]
            modifier_node = add_node(modifier["kind"], "OPERATION", modifier["sql"], shape="operation")
            add_edge(unused_inputs.get(relation_id), modifier_node, "input")
            unused_inputs[relation_id] = modifier_node

        for index, join in enumerate(block.get("joins") or []):
            left = join.get("left_relation_ids") or []
            right = join.get("right_relation_ids") or [join.get("right_relation_id")]
            for relation_id in dict.fromkeys([*left, *right]):
                if relation_id in unused_inputs:
                    add_edge(unused_inputs.pop(relation_id), stages[index][0], "join input")
        for relation_id, step in parameter_steps.get(block_id, []):
            unused_inputs.pop(relation_id, None)
            add_edge(mapped_relation(relation_id), step, "supplies values")
        for input_node in unused_inputs.values():
            for step in stages[0]:
                add_edge(input_node, step, "input")

    for edge in graph_edges:
        kind = edge.get("kind")
        source, target = edge.get("source"), edge.get("target")
        if kind == "PRODUCES" and source in block_finals:
            target_id = mapped_relation(target)
            add_edge(block_finals.get(source), target_id, "produces", "OUTPUT")
        elif source in block_finals and kind in {"SCALAR_SUBQUERY", "EXISTS_SUBQUERY", "NOT_EXISTS_SUBQUERY", "IN_SUBQUERY", "NOT_IN_SUBQUERY"}:
            target_id = consumer_steps.get(target) or block_project_steps.get(target) or block_entries.get(target)
            context = raw_nodes.get(source, {}).get("subquery_context") or kind.removesuffix("_SUBQUERY")
            label = "scalar subquery" if context.startswith("SCALAR") else context.replace("_", " ")
            case = edge.get("case_context") or {}
            path = case.get("path") or []
            if path:
                if case.get("clause") == "SELECT":
                    target_id = block_case_steps.get(edge.get("parent_query_id")) or target_id
                if len(path) > 5:
                    path = [*path[:2], "…", *path[-2:]]
                branch = " → ".join(path)
                output = case_display_names.get(case.get("case_id")) or case.get("output") or "CASE"
                predicate = kind.removesuffix("_SUBQUERY")
                if predicate != "SCALAR":
                    branch += f" ({predicate.replace('_', ' ')})"
                label = f"{output} · {branch}"
                # The canvas shortens edge labels, so put the branch first if
                # an output alias would otherwise hide it.
                if len(label) > 32:
                    label = f"{branch} · {output}"
            add_edge(block_finals[source], target_id, label, "SUBQUERY")

    source_ids = visible_sources | standalone_sources
    for index, statement in enumerate(statement_records, start=1):
        kind = statement["kind"]
        root_id = statement.get("root_query_id")
        root_final = block_finals.get(root_id)
        if kind == "SELECT":
            result_id = statement.get("result_id")
            output_columns = raw_nodes.get(result_id, {}).get("columns") or []
            result_mappings = [
                output_mapping(node.get("name"), node.get("id"))
                for node in graph_nodes
                if node.get("kind") == "relation_column" and node.get("relation_id") == result_id
            ]
            title = "QUERY RESULT" if len(statement_records) == 1 else f"QUERY RESULT · {index}"
            result_node = add_node(
                title, "QUERY RESULT", "Final result", shape="cte", columns=output_columns,
                column_mappings=result_mappings,
            )
            add_edge(root_final, result_node, "result", "OUTPUT")
            continue

        inputs = list(statement.get("source_relation_ids") or [])
        target_id = statement.get("target_relation_id")
        target_node = None
        if target_id:
            if target_id not in columns_by_relation or not relations[target_id].get("columns"):
                target_columns = statement.get("target_columns") or []
                columns_by_relation[target_id] = sorted(
                    set(target_columns) | set(columns_by_relation.get(target_id, [])), key=str.casefold,
                )
            target_node = add_node(relation_names[target_id], "TABLE", f"Target table of {kind}",
                                   shape="strong-entity", columns=columns_by_relation[target_id],
                                   used_columns=sorted(set(statement.get("target_columns") or []), key=str.casefold),
                                   origin=relation_origin(target_id),
                                   **({"catalog_columns": list(relations[target_id]["columns"])}
                                      if relations[target_id].get("columns") else {}))

        steps = [add_node(item["label"], "OPERATION", item.get("detail"), shape="operation",
                          **({"column_inputs": input_column_mappings(item["source_columns"])}
                             if item.get("source_columns") else {}))
                 for item in statement.get("operations") or []]
        if not steps:
            continue
        if not inputs:
            add_edge(root_final, steps[0], "query input")
        for relation_id in inputs:
            add_edge(mapped_relation(relation_id), steps[0], "source rows")
        if kind in {"MERGE", "UPDATE", "DELETE"} and target_id:
            existing_rows = add_node(f"{relation_names[target_id]} · existing rows", "EXISTING ROWS", "Rows before the write", shape="cte")
            add_edge(existing_rows, steps[0], "existing rows")
        for query_id in statement.get("subquery_ids") or []:
            add_edge(block_finals.get(query_id), steps[0], "subquery", "SUBQUERY")
        for previous, step in zip(steps, steps[1:]):
            add_edge(previous, step, "then")
        add_edge(steps[-1], target_node, "writes", "OUTPUT")

    relationships = []
    relationship_keys = set()
    relation_details = {}
    for edge in graph_edges:
        kind = edge.get("kind")
        if kind not in {"JOIN", "JOIN_INPUT"}:
            continue
        left, right = edge["source"], edge["target"]
        if left not in relation_names or right not in relation_names or is_dual(left) or is_dual(right):
            continue
        join_type = edge.get("join_type") or "JOIN"
        label = join_label(join_type, edge.get("condition"), edge.get("using"))
        partitioned_sources = edge.get("partitioned_sources") or []
        if partitioned_sources:
            partition_summary = ", ".join(
                f"{item.get('alias')}: PARTITION BY ({item.get('partition_by')})"
                for item in partitioned_sources
            )
            label += f" · {partition_summary}"
        left_alias, right_alias = edge.get("left_alias"), edge.get("right_alias")
        key = (left, right, label, join_type, kind, left_alias, right_alias)
        if key in relationship_keys:
            continue
        relationship_keys.add(key)
        relationship = {
            "from": relation_names[left], "to": relation_names[right],
            "label": diagram_text(label, 1200), "join": join_type, "detail": diagram_text(label, 1200),
            "relationship_kind": "predicate" if kind == "JOIN" else "structural",
            "from_alias": left_alias, "to_alias": right_alias,
            "partitioned_sources": partitioned_sources,
        }
        if relations[left]["kind"] == "join_operand":
            operand = relations[left]
            members = [
                {"name": relation_names[member["relation_id"]], "alias": member["alias"]}
                for member in operand["members"] if member["relation_id"] in relation_names
            ]
            relation_details[relation_names[left]] = {"members": members, "query_id": operand["query_id"]}
            relationship["from_members"] = [member["name"] for member in members]
        relationships.append(relationship)
        source_ids.update(relation_id for relation_id in (left, right) if relation_id not in target_ids)

    # Physical sources and joined/outer derived relations are the ER entities.
    root_source_ids = {source.get("relation_id") for statement in statement_records
                       for source in blocks.get(statement.get("root_query_id"), {}).get("sources") or []}
    related_names = {pair[endpoint] for pair in relationships for endpoint in ("from", "to")}
    related_names.update(member["name"] for details in relation_details.values() for member in details["members"])
    source_tables = {
        relation_names[relation_id] for relation_id in source_ids
        if relation_id in relation_names and not is_dual(relation_id)
        and relations[relation_id]["kind"] != "join_operand"
        and (relations[relation_id]["kind"] == "table" or relation_id in root_source_ids
             or relation_names[relation_id] in related_names)
    }
    target_tables = {relation_names[relation_id] for relation_id in target_ids if relation_id in relation_names}
    diagram_tables = source_tables | target_tables
    table_columns = {
        relation_names[relation_id]: columns for relation_id, columns in columns_by_relation.items()
        if relation_names.get(relation_id) in diagram_tables
    }
    table_columns.update({name: [] for name in relation_details})
    relation_origins = {
        relation_names[relation_id]: relation_origin(relation_id)
        for relation_id in relations
        if relation_names.get(relation_id) in diagram_tables
        and relations[relation_id]["kind"] != "join_operand"
    }
    catalog_columns = {
        relation_names[relation_id]: list(relations[relation_id].get("columns") or [])
        for relation_id in relations
        if relation_names.get(relation_id) in diagram_tables
        and relations[relation_id]["kind"] == "table"
        and relations[relation_id].get("columns")
    }
    unqualified_columns = {
        str(ref["column"])
        for block in query_blocks for clause in ("select_items", "filters", "joins", "group_by", "order_by")
        for ref in collect_references(block.get(clause))
        if ref.get("column") and ref.get("dependency_type", "COLUMN") == "COLUMN"
        and (ref.get("ambiguous") or not ref.get("relation_id"))
    }
    return {
        "nodes": ui_nodes,
        "edges": ui_edges,
        "relationships": relationships,
        "table_columns": table_columns,
        "relation_kinds": {name: relations[relation_id]["kind"] for relation_id, name in relation_names.items()
                           if name in table_columns},
        "relation_origins": relation_origins,
        "catalog_columns": catalog_columns,
        "relation_details": relation_details,
        "unqualified_columns": sorted(unqualified_columns, key=str.casefold),
        "source_tables": sorted(source_tables, key=str.casefold),
        "target_tables": sorted(target_tables, key=str.casefold),
        "operations": list(dict.fromkeys(operation_labels)),
        "bind_variables": lineage.get("bind_variables") or [],
        "statement_count": len(statement_records),
        "dialect": "Oracle",
        "warnings": lineage.get("warnings") or [],
        "column_lineage": lineage.get("column_lineage") or [],
    }


def _analyze_oracle_report(sql, schema_lookup):
    from oracle_model import analyze_oracle_sql

    lineage = analyze_oracle_sql(sql, include_lineage_paths=False)
    if not lineage.get("success"):
        raise ValueError(lineage.get("error") or "The Oracle query could not be analyzed.")
    if schema_lookup is None:
        return _oracle_lineage_to_report(lineage)

    # Use the parser's scoped physical sources rather than treating aliases,
    # CTE names, SQL literals, or text in comments as database identifiers.
    tables = [node for node in lineage["graph"]["nodes"] if node["kind"] == "table"]
    references = tuple(dict.fromkeys(
        tuple(node["catalog_lookup"]) for node in tables if node.get("catalog_lookup")
    ))
    catalog = schema_lookup(references) if references else {}
    if catalog:
        enriched = analyze_oracle_sql(sql, include_lineage_paths=False, oracle_catalog=catalog)
        if enriched.get("success"):
            lineage = enriched
        else:
            catalog = {}

    report = _oracle_lineage_to_report(lineage, metadata_requested=True)
    report["oracle_metadata"] = {
        "resolved": len(catalog),
        "unresolved": list(dict.fromkeys(
            node["label"] for node in tables
            if not _is_oracle_dual(node) and tuple(node.get("catalog_lookup") or ()) not in catalog
        )),
    }
    return report


def analyze_sql(sql, dialect="oracle", *, oracle_schema_lookup=None):
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("Enter a SQL query to build its graph.")
    if len(sql) > MAX_SQL_LENGTH:
        raise ValueError(f"Queries must be {MAX_SQL_LENGTH:,} characters or shorter.")
    dialect = (dialect or "oracle").lower()
    if dialect == "oracle":
        return _analyze_oracle_report(sql, oracle_schema_lookup)
    return SQLGraphAnalyzer(dialect).analyze(sql)
