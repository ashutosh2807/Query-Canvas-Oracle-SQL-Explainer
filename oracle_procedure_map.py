"""Stream a schema's Oracle catalog and statement-local data flows.

Only Oracle dictionary queries run on the connection. PL/SQL source is parsed
one unit at a time and never returned as part of the database map.
"""

from collections import Counter
from hashlib import sha256
from itertools import groupby, islice
import re
from time import monotonic

from etl.oracle import OracleOperationError
from oracle_procedure_catalog import _MVIEW_SQL, _VIEW_SQL, read_procedure_columns
from oracle_dynamic_sql import analysis_text, runtime_name
from oracle_procedure_lineage import MAX_SQL_SIZE, _display_identifier, _names, _sql_lineage
from oracle_procedure_parser import _tokenize, parse_procedure_source
from oracle_procedure_writes import write_details


_BATCH = 256
_DEFINITION_BATCH = 8
_MAX_UNIT_BYTES = 1024 ** 2
_MAX_BRANCH_COLUMNS = 48
_KINDS = """('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'SYNONYM', 'PACKAGE', 'PACKAGE BODY',
             'FUNCTION', 'PROCEDURE', 'TRIGGER', 'TYPE', 'TYPE BODY', 'SEQUENCE')"""
_OBJECTS = f"""
    SELECT object_name, object_type FROM SYS.ALL_OBJECTS
    WHERE owner = :owner AND subobject_name IS NULL AND object_type IN {_KINDS}
"""
_DEPENDENCIES = f"""
    SELECT name, type, referenced_owner, referenced_name, referenced_type, referenced_link_name
    FROM SYS.ALL_DEPENDENCIES
    WHERE owner = :owner AND type IN {_KINDS} AND referenced_name IS NOT NULL
      AND referenced_type IN {_KINDS}
"""
_SYNONYMS = """
    SELECT owner, synonym_name, table_owner, table_name, db_link FROM SYS.ALL_SYNONYMS
    WHERE (owner = :owner OR (owner = 'PUBLIC' AND table_owner = :owner))
      AND table_name IS NOT NULL
"""
_PUBLIC_SYNONYMS = """
    SELECT owner, synonym_name, table_owner, table_name, db_link FROM SYS.ALL_SYNONYMS
    WHERE owner = 'PUBLIC' AND table_name IS NOT NULL
"""
_FOREIGN_KEYS = """
    SELECT c.table_name, p.owner, p.table_name FROM SYS.ALL_CONSTRAINTS c
    JOIN SYS.ALL_CONSTRAINTS p ON p.owner = c.r_owner AND p.constraint_name = c.r_constraint_name
    WHERE c.owner = :owner AND c.constraint_type = 'R'
"""
_TRIGGERS = """
    SELECT trigger_name, table_owner, table_name, base_object_type FROM SYS.ALL_TRIGGERS
    WHERE owner = :owner AND table_name IS NOT NULL AND base_object_type IN ('TABLE', 'VIEW')
"""
_SOURCE = """
    SELECT name, type, line, text FROM SYS.ALL_SOURCE
    WHERE owner = :owner AND type IN ('PACKAGE BODY', 'PROCEDURE', 'FUNCTION', 'TRIGGER')
"""
# Full dictionary scans of SYS can examine tens of thousands of Java objects
# before Oracle applies its visibility checks. For non-dictionary users the
# set of granted SYS names gives selective index probes on the same views.
_DICTIONARY_ACCESS = """
    SELECT 1 FROM SYS.SESSION_PRIVS
    WHERE privilege = 'SELECT ANY DICTIONARY' OR SYS_CONTEXT('USERENV','SESSION_USER') = :owner
    FETCH FIRST 1 ROW ONLY
"""
_SYS_NAMES = f"""
    SELECT table_name FROM SYS.ALL_TAB_PRIVS_RECD WHERE owner = :owner AND type IN {_KINDS}
    UNION SELECT table_name FROM SYS.ALL_COL_PRIVS_RECD WHERE owner = :owner
    UNION SELECT synonym_name FROM SYS.ALL_SYNONYMS WHERE owner = :owner
"""


def _rows(session, query, binds):
    # The view text columns are LONG. Fetch a few definitions at a time,
    # separately from the much smaller object and dependency records.
    batch_size = min(_BATCH, _DEFINITION_BATCH) if query in (_VIEW_SQL, _MVIEW_SQL) else _BATCH
    with session.operation("database map lookup"), session.connection.cursor() as cursor:
        session.connection.call_timeout = min(20000, session.profile.call_timeout_ms)
        cursor.arraysize = cursor.prefetchrows = batch_size
        cursor.execute(query, binds)
        while batch := cursor.fetchmany(batch_size):
            yield from batch


def _batches(rows):
    iterator = iter(rows)
    while batch := list(islice(iterator, _BATCH)):
        yield batch


def _catalog_rows(session, owner, query, probes):
    if query in (_VIEW_SQL, _MVIEW_SQL):
        yield from _rows(session, query, {"owner": owner, "max_length": MAX_SQL_SIZE})
        return
    order = " ORDER BY name, type, line" if query == _SOURCE else ""
    if probes is None or query not in (_OBJECTS, _DEPENDENCIES, _SOURCE):
        yield from _rows(session, query + order, {"owner": owner})
        return
    column = "object_name" if query == _OBJECTS else "name"
    for names in _batches(probes):
        params = {f"n{i}": name for i, name in enumerate(names)}
        placeholders = ", ".join(f":{key}" for key in params)
        statement = f"{query} AND {column} IN ({placeholders}){order}"
        yield from _rows(session, statement, {"owner": owner, **params})


class _Relations:
    """Resolve SQL names in the routine owner's namespace, then PUBLIC."""

    def __init__(self, session, owner):
        self.session = session
        self.owner = owner
        self.types = {}
        self.aliases = {}
        self.lookup_error = None
        self.excluded = getattr(session, "_map_excluded_owners", set())
        self.alias_visibility = {}
        self.columns = {}
        self.column_deadline = None

    def insert_columns(self, key):
        """Only enrich implicit local targets, with a per-owner lookup budget."""
        owner, table = key
        if owner not in (None, self.owner) or self.types.get(table) not in {"TABLE", "VIEW", "MATERIALIZED VIEW"}:
            return None
        if self.column_deadline is None:
            self.column_deadline = monotonic() + 3
        if table not in self.columns and len(self.columns) < 64 and monotonic() < self.column_deadline:
            fields = read_procedure_columns(self.session, self.owner, [table], deadline=self.column_deadline)
            self.columns[table] = fields.get(table)
        return self.columns.get(table)

    def _public(self, name):
        # Read once per scan session, and emit only referenced aliases in
        # addition to those directly targeting this schema.
        if not hasattr(self.session, "_map_public_synonyms"):
            try:
                self.session._map_public_synonyms = {
                    row[1]: row for row in _rows(self.session, _PUBLIC_SYNONYMS, {})
                }
            except OracleOperationError as exc:
                if exc.uncertain:
                    raise
                self.session._map_public_synonyms = {}
                self.session._map_public_error = str(exc)
        self.lookup_error = getattr(self.session, "_map_public_error", None)
        return self.session._map_public_synonyms.get(name)

    def node(self, owner, name):
        kind = self.types.get(name, "RELATION") if owner == self.owner else "RELATION"
        if (owner, name) in self.aliases:
            kind = "SYNONYM"
        return [owner, name, kind]

    def register(self, row):
        alias_owner, alias, parent, source, link = row
        if link:
            source += "@" + link
        key = alias_owner, alias
        self.aliases[key] = (parent or self.owner, source)
        return key

    def alias_edge(self, key):
        return [*self.node(*self.aliases[key]), *key, "SYNONYM", "Synonym target"]

    def visible(self, owner, name, kind):
        if owner in self.excluded:
            return False
        if kind != "SYNONYM":
            return True
        # A PUBLIC or private alias can re-export a system object through
        # several names. Follow known targets once, retaining cycles and
        # unresolved aliases rather than hiding genuine application objects.
        path = set()
        key = owner, name
        while key not in path and key not in self.alias_visibility and key[0] not in self.excluded:
            path.add(key)
            if key in self.aliases:
                key = self.aliases[key]
            elif key[0] == "PUBLIC" and (row := self._public(key[1])):
                key = row[2], row[3]
            else:
                break
        visible = self.alias_visibility.get(key, key[0] not in self.excluded)
        for alias in path:
            self.alias_visibility[alias] = visible
        return visible

    def resolve(self, name):
        link = re.search(r'@[^"]+$', name)
        parts = _names(name[:link.start()] if link else name)
        owner = parts[0] if len(parts) > 1 else self.owner
        table = parts[-1]
        if link:
            return [owner, table + link[0], "RELATION"]
        if len(parts) == 1 and table not in self.types and (owner, table) not in self.aliases:
            if table == "DUAL":
                return ["SYS", table, "TABLE"]
            if ("PUBLIC", table) in self.aliases:
                owner = "PUBLIC"
            elif row := self._public(table):
                yield self.alias_edge(self.register(row))
                owner = "PUBLIC"
        return self.node(owner, table)

    def write_targets(self, node):
        # Keep the name as written, but also connect the statement to the
        # actual destination so that upstream traces find its writer.
        seen = set()
        while (key := tuple(node[:2])) not in seen:
            seen.add(key)
            yield node
            if key not in self.aliases:
                break
            node = self.node(*self.aliases[key])


def _statement_evidence(unit, routine, statement, digest, warnings, hidden_target, relations):
    """Only send names and source coordinates in the map. SQL stays in Oracle."""
    owner, name, kind = unit
    sql = statement["sql"]
    evidence = {
        "kind": statement["kind"], "line": statement["line"], "end_line": statement["end_line"],
        "routine": f"{_display_identifier(owner)}.{routine[1]}",
        "unit_name": name, "unit_kind": kind, "statement_hash": digest,
    }
    if statement.get("dynamic"):
        evidence["dynamic"] = True
        evidence["dynamic_sql"] = statement["dynamic_sql"]
    if statement.get("record_inputs"):
        evidence["record_inputs"] = statement["record_inputs"]
    notes = []
    if any(code in {"analysis_limit", "sql_lineage_failed"} for code, _ in warnings):
        notes.append("Only part of the statement could be traced.")
    if hidden_target:
        notes.append("A destination is outside the selected map.")
    elif statement["kind"] in {"INSERT", "MERGE", "UPDATE"}:
        details = []
        partial = statement.get("dynamic_sql", {}).get("unresolved")
        def column_lookup(key):
            if partial and any(runtime_name(part) for part in key if part):
                return None
            return relations.insert_columns(key)

        for action in write_details(analysis_text(sql, statement.get("dynamic_sql")), summary_only=True,
                                    column_lookup=column_lookup):
            columns = [item["column"] for item in action["assignments"]
                       if item["column"] and not (partial and runtime_name(item["column"]))]
            if len(columns) > _MAX_BRANCH_COLUMNS:
                notes.append(f"Only the first {_MAX_BRANCH_COLUMNS} target columns per branch are shown.")
            details.append({
                "action": action["action"], "branch": action["branch"],
                "assignments": [{"column": column} for column in columns[:_MAX_BRANCH_COLUMNS]],
                **({"note": action["note"]} if action.get("note") else {}),
            })
        if details:
            evidence["write_details"] = details
        elif statement["kind"] == "MERGE":
            notes.append("The MERGE branches could not be resolved.")
    if notes:
        evidence["warning"] = " ".join(dict.fromkeys(notes))
    return evidence


def _statement_edges(unit, routine, statements, relations, problems, evidence, counts):
    owner = unit[0]
    for statement, digest in statements:
        kind, text, line = statement["kind"], statement["sql"], statement["line"]
        if len(text) > MAX_SQL_SIZE:
            problems["oversized SQL"] += 1
            continue
        sources, existing, targets, _, warnings = _sql_lineage(text, kind, dynamic_sql=statement.get("dynamic_sql"))
        sources = [*sources, *(item["table"] for item in statement.get("record_inputs", ()))]
        if any(code == "sql_lineage_failed" for code, _ in warnings):
            problems["unsupported SQL"] += 1
        if not (sources or existing or targets):
            continue
        # Separate adjacent writes, even when several appear on one line.
        counts[routine[1], kind, line] += 1
        occurrence = counts[routine[1], kind, line]
        suffix = f" #{occurrence}" if occurrence > 1 else ""
        step = [owner, f"{routine[1]} · {kind} (line {line}){suffix}", "STATEMENT"]
        destinations = []
        for target in targets:
            node = yield from relations.resolve(target)
            destinations.append(node)
        hidden = relations.excluded and any(not relations.visible(*node) for node in destinations)
        evidence.append([owner, step[1], _statement_evidence(unit, routine, statement, digest, warnings, hidden, relations)])
        yield [*routine, *step, "Contains"]
        # Existing target rows are a mutation prerequisite. Treating this as
        # an ordinary input would make every UPDATE and MERGE a data cycle.
        for source in sorted(set(sources).union(existing)):
            node = yield from relations.resolve(source)
            yield [*node, *step, "Reads" if source in sources else "Existing rows"]
        label = "Writes"
        if kind == "DELETE":
            label = "Deletes"
        elif kind in {"DROP", "ALTER", "TRUNCATE"} or (kind == "CREATE" and not sources):
            label = "Modifies"
        for node in destinations:
            for destination in relations.write_targets(node):
                yield [*step, *destination, label]


def parse_map_unit(text, kind):
    """Parse one ALL_SOURCE unit while preserving its Oracle line numbers."""
    if kind == "TRIGGER":
        # DECLARE or BEGIN in a comment or string does not start the body.
        first = next((token for token in _tokenize(text)[0]
                      if token.kind == "word" and token.value in {"DECLARE", "BEGIN"}), None)
        if first is None:
            return None
        text = "\n" * (first.line - 1) + text[first.start:]
    return parse_procedure_source(text)


def map_routines(parsed, source):
    """Identify even identical statements in different branches of the same line.

    A change anywhere in the unit can affect the meaning of an unchanged SQL
    statement (for example a surrounding IF), so validate the whole unit.
    """
    fingerprint = sha256(source.encode()).hexdigest()
    ordinal = 0
    for unit in parsed["units"]:
        for routine in unit["routines"]:
            if routine["declaration_only"]:
                continue
            statements = []
            for statement in routine["statements"]:
                ordinal += 1
                digest = sha256(f"{fingerprint}:{ordinal}:{statement['sql']}".encode()).hexdigest()
                statements.append((statement, digest))
            yield unit, routine, statements


def _unit_edges(owner, name, kind, text, relations, problems, evidence):
    parsed = parse_map_unit(text, kind)
    if parsed is None:
        problems["unreadable trigger"] += 1
        return
    for warning in parsed["warnings"]:
        if warning["message"].startswith(("Dynamic SQL", "Dynamic PL/SQL")):
            problems[f"runtime SQL at line {warning['line']}"] += 1
        elif warning.get("code") == "external_implementation":
            problems[f"external {warning['language']} implementation at line {warning['line']}"] += 1
        else:
            problems["parser warnings"] += 1
    parent = [owner, name, kind]
    counts = Counter()
    for unit, record, statements in map_routines(parsed, text):
        routine = parent
        if record["name"] != unit["name"]:
            path = name + record["name"][len(unit["name"]):]
            routine = [owner, path, record["kind"]]
            yield [*parent, *routine, "Contains"]
        yield from _statement_edges(parent, routine, statements, relations, problems, evidence, counts)


def read_map_unit(lines):
    """Reassemble ordered ALL_SOURCE rows with a bounded buffer."""
    size = 0
    source = []
    for _, _, number, text in lines:
        line = (text or "").rstrip("\r\n")
        size += len(line.encode()) + max(1, number - len(source))
        if size > _MAX_UNIT_BYTES:
            return None
        source.extend([""] * (number - len(source) - 1))
        source.append(line)
    return "\n".join(source)


def _source_pages(owner, rows, relations):
    for (name, kind), lines in groupby(rows, key=lambda row: row[:2]):
        source = read_map_unit(lines)
        label = f"{owner}.{name}"
        if source is None:
            yield {"warnings": [f"{label} exceeds the per-unit source limit. Only dictionary evidence is available."]}
            continue
        problems = Counter()
        try:
            # Evidence travels once with each statement's Contains edge.
            evidence = []
            edges = _unit_edges(owner, name, kind, source, relations, problems, evidence)
            for batch in _batches(edges):
                page = {"edges": batch}
                if evidence:
                    page["statements"] = evidence.copy()
                    evidence.clear()
                yield page
        except (ValueError, RecursionError, IndexError):
            problems["unreadable PL/SQL"] += 1
        if problems:
            details = ", ".join(f"{reason} ({count})" for reason, count in problems.items())
            yield {"warnings": [f"{label} has incomplete statement lineage due to {details}."]}


def _definition_edges(owner, name, kind, sources, relations):
    label = "View input" if kind == "VIEW" else "Materialized view input"
    for source in sources:
        node = yield from relations.resolve(source)
        yield [*node, owner, name, kind, label]


def _definition_pages(owner, kind, rows, relations):
    # ALL_DEPENDENCIES can bypass a synonym or omit a remote reference. Keep
    # that evidence and add the names used directly by each defining SELECT.
    missing = {name for name, obj_type in relations.types.items() if obj_type == kind}
    for name, _, sql in rows:
        missing.discard(name)
        relations.types[name] = kind
        if not sql or not sql.strip() or len(sql.encode("utf-8")) > MAX_SQL_SIZE:
            yield {"warnings": [f"{owner}.{name} has an unavailable or oversized definition. "
                                "Only dictionary evidence is available."]}
            continue
        try:
            sources, _, _, _, warnings = _sql_lineage(sql, "SELECT")
            if any(code in {"sql_lineage_failed", "analysis_limit"} for code, _ in warnings):
                yield {"warnings": [f"{owner}.{name} has incomplete {kind.lower()} input lineage."]}
            batches = _batches(_definition_edges(owner, name, kind, sources, relations))
            yield {"definitions": [[owner, name, kind, sha256(sql.encode()).hexdigest()]],
                   "edges": next(batches, [])}
            for batch in batches:
                yield {"edges": batch}
        except (ValueError, RecursionError, IndexError):
            yield {"warnings": [f"{owner}.{name} has an unreadable {kind.lower()} definition."]}
    if missing:
        examples = ", ".join(islice(missing, 5))
        yield {"warnings": [f"{owner} has {len(missing)} unavailable or oversized {kind.lower()} "
                            f"definitions ({examples}). Only dictionary evidence is available."]}


def _dependency_edges(owner, query, rows, relations):
    for row in rows:
        if query == _DEPENDENCIES:
            name, kind, parent, source, source_kind, link = row
            if link:
                source += "@" + link
            yield [parent or owner, source, source_kind, owner, name, kind, "Oracle dependency"]
        elif query == _SYNONYMS:
            key = relations.register(row)
            if not relations.excluded:
                yield relations.alias_edge(key)
        elif query == _FOREIGN_KEYS:
            child, parent, table = row
            yield [parent, table, "TABLE", owner, child, "TABLE", "Foreign key"]
        elif query == _TRIGGERS:
            trigger, parent, table, kind = row
            yield [parent, table, kind, owner, trigger, "TRIGGER", "Trigger target"]
    if query == _SYNONYMS and relations.excluded:
        for key in relations.aliases:
            yield relations.alias_edge(key)


def iter_schema_map(session, owner):
    """Yield bounded map fragments. The caller validates owner and owns the session."""
    relations = _Relations(session, owner)
    for batch in _schema_pages(session, owner, relations):
        if relations.excluded:
            if "objects" in batch:
                batch["objects"] = [node for node in batch["objects"] if relations.visible(*node)]
            if "edges" in batch:
                batch["edges"] = [edge for edge in batch["edges"]
                                  if relations.visible(*edge[:3]) and relations.visible(*edge[3:6])]
            for key in ("statements", "definitions"):
                if key in batch:
                    batch[key] = [record for record in batch[key] if record[0] not in relations.excluded]
        yield batch
    if relations.lookup_error is not None:
        yield {"partial": True, "warnings": [f"{owner} PUBLIC synonym lookup failed. {relations.lookup_error}"]}


def _schema_pages(session, owner, relations):
    probes = None
    if owner == "SYS":
        try:
            if not list(_rows(session, _DICTIONARY_ACCESS, {"owner": owner})):
                probes = [name for name, in _rows(session, _SYS_NAMES, {"owner": owner})]
        except OracleOperationError as exc:
            if exc.uncertain:
                raise
            # Use the ordinary visibility-filtered scan when probes are unavailable.
    # Resolve chains before emitting any object or dependency mentioning an
    # alias. An unrestricted scan can stream the object inventory immediately.
    inventory = [("objects", _OBJECTS), ("synonyms", _SYNONYMS)]
    if relations.excluded:
        inventory.reverse()
    for label, query in (*inventory, ("dependencies", _DEPENDENCIES), ("foreign keys", _FOREIGN_KEYS),
                         ("triggers", _TRIGGERS), ("view", _VIEW_SQL),
                         ("materialized view", _MVIEW_SQL), ("source", _SOURCE)):
        try:
            rows = _catalog_rows(session, owner, query, probes)
            if query == _OBJECTS:
                for batch in _batches(rows):
                    for name, kind in batch:
                        if kind in {"TABLE", "VIEW", "SYNONYM", "MATERIALIZED VIEW"}:
                            if relations.types.get(name) != "MATERIALIZED VIEW":
                                relations.types[name] = kind
                    yield {"objects": [[owner, name, kind] for name, kind in batch]}
            elif query == _SOURCE:
                yield from _source_pages(owner, rows, relations)
            elif query in (_VIEW_SQL, _MVIEW_SQL):
                yield from _definition_pages(owner, label.upper(), rows, relations)
            else:
                for batch in _batches(_dependency_edges(owner, query, rows, relations)):
                    yield {"edges": batch}
        except OracleOperationError as exc:
            if exc.uncertain:
                raise
            yield {"partial": True, "warnings": [f"{owner} {label} lookup failed. {exc}"]}
