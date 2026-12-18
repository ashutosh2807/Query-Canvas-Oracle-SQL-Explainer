"""Browse Oracle's accessible object catalog, without reading application data."""

from .oracle import OracleOperationError, _load_profiles, _open_profile, _production_profile


CATALOG_KINDS = (
    "TABLE", "VIEW", "MATERIALIZED VIEW", "SYNONYM", "PROCEDURE", "FUNCTION",
    "PACKAGE", "PACKAGE BODY", "TRIGGER", "INDEX", "SEQUENCE", "TYPE", "TYPE BODY",
    "CLUSTER", "DATABASE LINK", "DIRECTORY", "JAVA CLASS", "JAVA SOURCE",
)
PAGE_SIZE = 50
MAX_RELATIONSHIPS = 100
MAX_COLUMNS = 256
_COLUMN_KINDS = {"TABLE", "VIEW", "MATERIALIZED VIEW", "CLUSTER"}
_SCHEMAS = """
    SELECT username, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') AS current_schema
      FROM (SELECT username FROM SYS.ALL_USERS UNION SELECT 'PUBLIC' FROM SYS.DUAL)
     ORDER BY CASE WHEN username = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') THEN 0 ELSE 1 END, username
     FETCH FIRST 300 ROWS ONLY
"""
_OBJECTS = """
    SELECT o.owner, o.object_name, o.object_type, MAX(o.status) AS status
    FROM SYS.ALL_OBJECTS o
    WHERE o.subobject_name IS NULL
"""
_OBJECT_GROUP = " GROUP BY o.owner, o.object_name, o.object_type"
_EXACT_OBJECT = " AND o.owner = :owner AND o.object_name = :name AND o.object_type = :kind"
_SYNONYM_TARGET_TYPES = """
    ('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'SYNONYM', 'SEQUENCE', 'PACKAGE',
     'TYPE', 'PROCEDURE', 'FUNCTION', 'JAVA CLASS', 'JAVA SOURCE')
"""
_COLUMNS = """
    SELECT column_name, data_type, nullable
      FROM SYS.ALL_TAB_COLUMNS
     WHERE owner = :owner AND table_name = :name
"""
_UPSTREAM = """
    SELECT referenced_owner AS object_owner, referenced_name AS object_name,
           referenced_type AS object_type, referenced_link_name AS link_name,
           'Oracle dependency' AS relationship
    FROM SYS.ALL_DEPENDENCIES
    WHERE owner = :owner AND name = :name AND type = :kind AND referenced_name IS NOT NULL
    UNION ALL
    SELECT s.table_owner, s.table_name, NULL, s.db_link, 'Synonym target'
    FROM SYS.ALL_SYNONYMS s
    WHERE :kind = 'SYNONYM' AND s.owner = :owner AND s.synonym_name = :name
    UNION ALL
    SELECT p.owner, p.table_name, 'TABLE', NULL, 'Foreign key'
    FROM SYS.ALL_CONSTRAINTS c
    JOIN SYS.ALL_CONSTRAINTS p ON p.owner = c.r_owner AND p.constraint_name = c.r_constraint_name
    WHERE :kind = 'TABLE' AND c.owner = :owner AND c.table_name = :name AND c.constraint_type = 'R'
    UNION ALL
    SELECT i.table_owner, i.table_name, i.table_type, NULL, 'Indexed object'
    FROM SYS.ALL_INDEXES i
    WHERE :kind = 'INDEX' AND i.owner = :owner AND i.index_name = :name
    UNION ALL
    SELECT t.table_owner, t.table_name, t.base_object_type, NULL, 'Trigger target'
    FROM SYS.ALL_TRIGGERS t
    WHERE :kind = 'TRIGGER' AND t.owner = :owner AND t.trigger_name = :name AND t.table_name IS NOT NULL
"""
_DOWNSTREAM = """
    SELECT owner AS object_owner, name AS object_name, type AS object_type,
           CAST(NULL AS VARCHAR2(128)) AS link_name, 'Oracle dependency' AS relationship
    FROM SYS.ALL_DEPENDENCIES
    WHERE referenced_owner = :owner AND referenced_name = :name AND referenced_type = :kind
      AND referenced_link_name IS NULL
    UNION ALL
    SELECT owner, synonym_name, 'SYNONYM', NULL, 'Synonym'
    FROM SYS.ALL_SYNONYMS
    WHERE table_owner = :owner AND table_name = :name AND db_link IS NULL
      AND :kind IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'SYNONYM', 'SEQUENCE',
                    'PACKAGE', 'TYPE', 'PROCEDURE', 'FUNCTION', 'JAVA CLASS')
    UNION ALL
    SELECT c.owner, c.table_name, 'TABLE', NULL, 'Foreign key'
    FROM SYS.ALL_CONSTRAINTS p
    JOIN SYS.ALL_CONSTRAINTS c ON c.r_owner = p.owner AND c.r_constraint_name = p.constraint_name
    WHERE :kind = 'TABLE' AND p.owner = :owner AND p.table_name = :name AND c.constraint_type = 'R'
    UNION ALL
    SELECT i.owner, i.index_name, 'INDEX', NULL, 'Index'
    FROM SYS.ALL_INDEXES i
    WHERE i.table_type = :kind AND i.table_owner = :owner AND i.table_name = :name
    UNION ALL
    SELECT t.owner, t.trigger_name, 'TRIGGER', NULL, 'Trigger'
    FROM SYS.ALL_TRIGGERS t
    WHERE t.base_object_type = :kind AND t.table_owner = :owner AND t.table_name = :name
"""


def _read(session, statement, binds, limit):
    with session.operation("data lineage lookup"), session.connection.cursor() as cursor:
        cursor.arraysize = min(limit, 128)
        cursor.prefetchrows = cursor.arraysize
        cursor.execute(statement, binds)
        return cursor.fetchmany(limit)


def _object_data(owner, name, kind, status=""):
    return {"owner": owner or "", "name": name, "kind": kind or "", "status": status or ""}


def _object_page(session, search, schema, kind, column, page):
    clauses = []
    binds = {}
    if schema:
        clauses.append("AND o.owner IN (:schema, UPPER(:schema))")
        binds["schema"] = schema
    elif not (search or column):
        clauses.append("AND o.owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')")
    if kind:
        clauses.append("AND o.object_type = :filter_kind")
        binds["filter_kind"] = kind
    if search:
        clauses.append("AND INSTR(UPPER(o.owner || '.' || o.object_name), UPPER(:search)) > 0")
        binds["search"] = search
    if column:
        # A selective object filter can probe columns per object. Unnesting
        # that probe may scan the whole dictionary before applying the filter.
        column_hint = " /*+ NO_UNNEST */" if schema or search else ""
        clauses.append(f"""
            AND EXISTS (SELECT{column_hint} 1 FROM SYS.ALL_TAB_COLUMNS c
                        WHERE c.owner = o.owner AND c.table_name = o.object_name
                          AND INSTR(UPPER(c.column_name), UPPER(:column_name)) > 0)
        """)
        clauses.append("AND o.object_type IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'CLUSTER')")
        binds["column_name"] = column
    statement = (
        _OBJECTS + " ".join(clauses) + _OBJECT_GROUP
        + " ORDER BY o.owner, o.object_name, o.object_type OFFSET :offset ROWS FETCH NEXT :row_limit ROWS ONLY"
    )
    binds.update(offset=(page - 1) * PAGE_SIZE, row_limit=PAGE_SIZE + 1)
    rows = _read(session, statement, binds, PAGE_SIZE + 1)
    return [_object_data(*row) for row in rows[:PAGE_SIZE]], len(rows) > PAGE_SIZE


def _relationships(session, statement, binds):
    rows = _read(session, f"""
        SELECT DISTINCT object_owner, object_name, object_type, link_name, relationship
        FROM ({statement})
        ORDER BY object_owner, object_name, object_type, link_name, relationship
        FETCH FIRST {MAX_RELATIONSHIPS + 1} ROWS ONLY
    """, binds, MAX_RELATIONSHIPS + 1)
    return [
        {**_object_data(owner, name, kind), "link": link or "", "relationship": relationship}
        for owner, name, kind, link, relationship in rows[:MAX_RELATIONSHIPS]
    ], len(rows) > MAX_RELATIONSHIPS


def _resolve_synonym_targets(session, edges):
    targets = {(edge["owner"], edge["name"], edge["link"]): edge for edge in edges if edge["relationship"] == "Synonym target"}
    connections = []
    for edge in edges:
        identity = edge["owner"], edge["name"], edge["link"]
        if edge["relationship"] == "Oracle dependency" and identity in targets:
            targets[identity]["kind"] = edge["kind"]
        else:
            connections.append(edge)
    for target in targets.values():
        if target["kind"] or target["link"] or not target["owner"] or not target["name"]:
            continue
        statement = (_OBJECTS + " AND o.owner = :owner AND o.object_name = :name AND o.object_type IN "
                     + _SYNONYM_TARGET_TYPES + _OBJECT_GROUP
                     + " ORDER BY CASE WHEN o.object_type = 'MATERIALIZED VIEW' THEN 0 ELSE 1 END, o.object_type")
        matches = _read(session, statement, {"owner": target["owner"], "name": target["name"]}, 1)
        if matches:
            target["kind"] = matches[0][2]
    return connections


def _selected_object(session, selection, column):
    binds = dict(zip(("owner", "name", "kind"), selection))
    object_rows = _read(session, _OBJECTS + _EXACT_OBJECT + _OBJECT_GROUP, binds, 1)
    if not object_rows:
        return None
    item = _object_data(*object_rows[0])
    warnings = []
    for direction, query in (("upstream", _UPSTREAM), ("downstream", _DOWNSTREAM)):
        item[direction] = []
        try:
            item[direction], more = _relationships(session, query, binds)
            if more:
                warnings.append(f"Showing the first {MAX_RELATIONSHIPS} {direction} relationships.")
            if direction == "upstream" and item["kind"] == "SYNONYM":
                item[direction] = _resolve_synonym_targets(session, item[direction])
        except OracleOperationError as error:
            warnings.append(f"The {direction} lookup could not finish. {error}")
    columns = []
    if item["kind"] in _COLUMN_KINDS:
        column_binds = {"owner": item["owner"], "name": item["name"]}
        order = "column_id NULLS LAST, column_name"
        if column:
            column_binds["column_name"] = column
            order = "CASE WHEN INSTR(UPPER(column_name), UPPER(:column_name)) > 0 THEN 0 ELSE 1 END, " + order
        try:
            columns = _read(session, _COLUMNS + f" ORDER BY {order} FETCH FIRST {MAX_COLUMNS + 1} ROWS ONLY",
                            column_binds, MAX_COLUMNS + 1)
            if len(columns) > MAX_COLUMNS:
                warnings.append(f"Showing up to {MAX_COLUMNS} columns. Column search puts matching names first.")
        except OracleOperationError as error:
            warnings.append(f"The column lookup could not finish. {error}")
    item["columns"] = [
        {"name": name, "data_type": data_type, "nullable": nullable == "Y"}
        for name, data_type, nullable in columns[:MAX_COLUMNS]
    ]
    item["warnings"] = warnings
    return item


def browse_database(profile_name, *, search="", schema="", kind="", column="", page=1, selected=None):
    """Read a page and, when requested, one object's directly discoverable relationships."""
    profile = _production_profile(_load_profiles(), profile_name)
    with _open_profile(profile, probe=True) as session:
        objects, has_next = _object_page(session, search, schema, kind, column, page)
        item = _selected_object(session, selected, column) if selected else None
        try:
            choices = _read(session, _SCHEMAS, {}, 300)
        except OracleOperationError:
            choices = []
    scope = schema or (choices[0][1] if choices and not (search or column) else "")
    return {"objects": objects, "has_next": has_next, "selected": item,
            "schemas": [owner for owner, _ in choices], "scope": scope}
