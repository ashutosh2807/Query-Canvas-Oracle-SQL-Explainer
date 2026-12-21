"""Read the Oracle source catalog without running application SQL or PL/SQL."""

from time import monotonic

from etl.oracle import OracleConfigurationError, OracleOperationError, _load_profiles, _open_profile, _production_profile


# A full scan of ALL_OBJECTS can take much longer than the catalog connection
# timeout. Start with grants received directly, via roles and via PUBLIC.
# Only accounts with database-wide privileges need extra per-user probes.
_CATALOG_TYPES = """('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'SYNONYM', 'PACKAGE', 'PACKAGE BODY',
                     'FUNCTION', 'PROCEDURE', 'TRIGGER', 'TYPE', 'TYPE BODY', 'SEQUENCE')"""
_SCHEMAS_SQL = f"""
    SELECT visible.owner, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), accounts.ORACLE_MAINTAINED
    FROM (
        SELECT owner FROM SYS.ALL_TAB_PRIVS_RECD WHERE type IN {_CATALOG_TYPES}
        UNION
        SELECT owner FROM SYS.ALL_COL_PRIVS_RECD
        UNION
        SELECT owner FROM SYS.ALL_SYNONYMS WHERE owner <> 'PUBLIC'
        UNION
        SELECT SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') FROM SYS.DUAL
        UNION
        SELECT SYS_CONTEXT('USERENV', 'SESSION_USER') FROM SYS.DUAL
        UNION
        SELECT username FROM SYS.ALL_USERS u
        WHERE EXISTS (
            SELECT 1 FROM SYS.SESSION_PRIVS
            WHERE privilege LIKE '% ANY TABLE' OR privilege LIKE '% ANY PROCEDURE'
               OR privilege LIKE '% ANY VIEW' OR privilege LIKE '% ANY MATERIALIZED VIEW'
               OR privilege LIKE '% ANY SYNONYM' OR privilege LIKE '% ANY SEQUENCE'
               OR privilege LIKE '% ANY TYPE' OR privilege LIKE '% ANY TRIGGER'
               OR privilege = 'SELECT ANY DICTIONARY'
        ) AND EXISTS (
            SELECT /*+ NO_UNNEST */ 1 FROM SYS.ALL_OBJECTS o
            WHERE o.owner = u.username AND subobject_name IS NULL
              AND object_type IN {_CATALOG_TYPES} AND ROWNUM = 1
        )
    ) visible
    LEFT JOIN SYS.ALL_USERS accounts ON accounts.username = visible.owner
"""
_SOURCE_SQL = """
    SELECT name, type, line, text
    FROM SYS.ALL_SOURCE
    WHERE owner = :owner AND type IN ('PACKAGE BODY', 'PROCEDURE', 'FUNCTION', 'PACKAGE')
    ORDER BY CASE WHEN type = 'PACKAGE' THEN 1 ELSE 0 END, name, type, line
"""
_SYNONYM_SQL = """
    SELECT synonym_name, table_owner, table_name, db_link, owner
    FROM SYS.ALL_SYNONYMS
    WHERE owner {selected}
       OR (owner = 'PUBLIC' AND (table_owner {selected} OR :has_home_objects = 1))
    ORDER BY CASE WHEN owner {selected} THEN 0 WHEN table_owner {selected} THEN 1 ELSE 2 END, owner, synonym_name
"""
_OBJECT_SQL = """
    SELECT owner, object_name, object_type
    FROM SYS.ALL_OBJECTS
    WHERE owner = :owner AND subobject_name IS NULL
      AND object_type IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'SYNONYM')
    ORDER BY object_name, object_type
"""
_DEPENDENCY_SQL = """
    SELECT name, type, referenced_owner, referenced_name, referenced_type, referenced_link_name
    FROM SYS.ALL_DEPENDENCIES
    WHERE owner = :owner AND type IN ('VIEW', 'MATERIALIZED VIEW')
      AND referenced_type IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'SYNONYM')
    ORDER BY name, type, referenced_owner, referenced_name
"""
_VIEW_SQL = """
    SELECT view_name, 'VIEW', text
    FROM SYS.ALL_VIEWS
    WHERE owner = :owner AND text_length <= :max_length
    ORDER BY view_name
"""
_MVIEW_SQL = """
    SELECT mview_name, 'MATERIALIZED VIEW', query
    FROM SYS.ALL_MVIEWS
    WHERE owner = :owner AND query_len <= :max_length
    ORDER BY mview_name
"""
_COLUMNS_SQL = """
    SELECT table_name, column_name
    FROM SYS.ALL_TAB_COLUMNS
    WHERE owner = :owner AND table_name IN ({names}) AND column_id IS NOT NULL
    ORDER BY table_name, column_id
"""
_TYPE_METHODS_SQL = """
    SELECT t.type_name, t.supertype_owner, t.supertype_name, r.method_name,
           r.result_type_owner, r.result_type_name
    FROM SYS.ALL_TYPES t
    LEFT JOIN SYS.ALL_METHOD_RESULTS r ON r.owner = t.owner AND r.type_name = t.type_name
    WHERE t.owner = :owner AND t.typecode = 'OBJECT'
"""
_EXTENSIONS = {"PACKAGE": ".pks", "PACKAGE BODY": ".pkb", "PROCEDURE": ".prc", "FUNCTION": ".fnc"}
_MAX_OBJECTS = 256
_MAX_OBJECT_BYTES = 1024 ** 2
_MAX_CATALOG_BYTES = 8 * 1024 ** 2
_MAX_SOURCE_SECONDS = 15
_MAX_METADATA_SECONDS = 8
_MAX_SCHEMA_SECONDS = 12
_MAX_SCHEMAS = 65536
_MAX_SYNONYMS = 16384
_MAX_RELATIONS = 4096
_MAX_DEPENDENCIES = 8192
_MAX_TYPE_METHODS = 4096
_MAX_DEFINITIONS = 512
_MAX_DEFINITION_BYTES = 100_000
_MAX_DEFINITIONS_BYTES = 4 * 1024 ** 2
_FETCH_SIZE = 128


def _record_error(warnings, errors, label, error):
    message = f"Oracle {label} lookup could not finish. {error}"
    warnings.append(message)
    errors.append(message)


def _catalog_rows(session, statement, binds, deadline, limit, warnings, errors, label, *, max_length=None,
                  byte_limit=None, call_limit_ms=5000):
    rows = []
    remaining = int((deadline - monotonic()) * 1000)
    if remaining <= 0:
        warnings.append(f"Oracle {label} lookup reached the catalog scan time limit.")
        return rows
    if limit <= 0 or byte_limit == 0:
        warnings.append(f"Oracle {label} lookup skipped because the catalog reached its scan limit.")
        return rows
    if max_length is not None:
        binds = {**binds, "max_length": max_length}
    try:
        with session.operation(f"{label} lookup"), session.connection.cursor() as cursor:
            session.connection.call_timeout = min(remaining, session.profile.call_timeout_ms, call_limit_ms)
            fetch_size = _FETCH_SIZE if max_length is None else 8
            cursor.arraysize = fetch_size
            cursor.prefetchrows = fetch_size
            cursor.execute(statement, binds)
            size = 0
            while (remaining := int((deadline - monotonic()) * 1000)) > 0:
                session.connection.call_timeout = min(remaining, session.profile.call_timeout_ms, call_limit_ms)
                batch = cursor.fetchmany(min(fetch_size, limit + 1 - len(rows)))
                if not batch:
                    return rows
                for row in batch:
                    if max_length is not None:
                        row_bytes = len((row[-1] or "").encode("utf-8"))
                        if row_bytes > max_length:
                            continue
                        size += row_bytes
                    if len(rows) == limit or (byte_limit is not None and size > byte_limit):
                        warnings.append(f"Oracle {label} lookup reached its scan limit. Some objects were omitted.")
                        return rows
                    rows.append(row)
            warnings.append(f"Oracle {label} lookup reached the catalog scan time limit.")
    except OracleOperationError as error:
        _record_error(warnings, errors, label, error)
    return rows


def read_procedure_columns(session, owner, names, *, deadline=None, limit=4096):
    """Read ordered visible fields in a bounded batch. Never use part of a table."""
    selected = list(dict.fromkeys(names))[:128]
    if not selected or limit <= 0:
        return {}
    params = {f"t{i}": name for i, name in enumerate(selected)}
    sql = _COLUMNS_SQL.format(names=", ".join(":" + key for key in params))
    warnings = []
    rows = _catalog_rows(session, sql, {"owner": owner, **params}, deadline or monotonic() + 3,
                         limit, warnings, [], "procedure column", call_limit_ms=3000)
    result = {}
    for table, field in rows:
        result.setdefault(table, []).append(field)
    if rows and warnings:
        result.pop(rows[-1][0], None)
    return result


def _visible_schemas(session):
    warnings, errors = [], []
    rows = _catalog_rows(session, _SCHEMAS_SQL, {}, monotonic() + _MAX_SCHEMA_SECONDS, _MAX_SCHEMAS,
                         warnings, errors, "schema", call_limit_ms=_MAX_SCHEMA_SECONDS * 1000)
    # Never validate a selection against a partial list, especially on refresh.
    if warnings or not rows or not rows[0][1]:
        raise OracleOperationError(warnings[0] if warnings else "Oracle returned no current schema.")
    current = rows[0][1]
    others = {name for name, _, _ in rows if name and name not in (current, "PUBLIC")}
    # Some application logins carry ORACLE_MAINTAINED too. Keep the working
    # schema available by default, except when connected to SYS or SYSTEM.
    system = {name for name, _, flag in rows if name and name != "PUBLIC"
              and ((flag == "Y" and name != current) or name in {"SYS", "SYSTEM"})}
    return {"current_schema": current, "schemas": [current, *sorted(others)], "system_schemas": sorted(system)}


def list_oracle_schemas(profile_name):
    """List schema names exactly as exposed by the chosen Oracle session."""
    profile = _production_profile(_load_profiles(), profile_name)
    with _open_profile(profile, probe=True) as session:
        return _visible_schemas(session)


def _append_source_files(session, owner, files, warnings, errors, *, deadline, bytes_left, scoped):
    label = f"{owner} source catalog" if scoped else "source catalog"
    remaining = int((deadline - monotonic()) * 1000)
    if remaining <= 0 or len(files) >= _MAX_OBJECTS or not bytes_left:
        warnings.append(f"Oracle {label} lookup skipped because the catalog reached its scan limit.")
        return bytes_left
    current = None
    lines = []
    size = 0
    omitted = False

    def store_object():
        nonlocal bytes_left
        if current is None:
            return True
        name, kind = current
        if omitted:
            warnings.append(f"{owner}.{name} ({kind}) reached the per-object source limit and was skipped.")
            return True
        if len(files) >= _MAX_OBJECTS or size > bytes_left:
            warnings.append(f"Oracle {label} lookup reached its source limit. Some objects were omitted.")
            return False
        source = "\n".join(lines)
        if source.strip():
            item = {"id": f"catalog:{len(files) + 1}", "name": f"{owner}.{name}{_EXTENSIONS[kind]}", "source": source}
            if scoped:
                item["owner"] = owner
            files.append(item)
            bytes_left -= size
        return True

    try:
        with session.operation("source catalog lookup"), session.connection.cursor() as cursor:
            session.connection.call_timeout = min(remaining, session.profile.call_timeout_ms, 5000)
            cursor.arraysize = _FETCH_SIZE
            cursor.prefetchrows = _FETCH_SIZE
            cursor.execute(_SOURCE_SQL, {"owner": owner})
            while (remaining := int((deadline - monotonic()) * 1000)) > 0:
                session.connection.call_timeout = min(remaining, session.profile.call_timeout_ms, 5000)
                batch = cursor.fetchmany(_FETCH_SIZE)
                if not batch:
                    store_object()
                    break
                for name, kind, line, content in batch:
                    if (name, kind) != current:
                        if not store_object():
                            break
                        current, lines, size, omitted = (name, kind), [], 0, False
                    if not omitted:
                        value = (content or "").rstrip("\r\n")
                        size += len(value.encode("utf-8")) + max(1, int(line) - len(lines))
                        omitted = size > _MAX_OBJECT_BYTES
                        if not omitted:
                            lines.extend([""] * (int(line) - len(lines) - 1))
                            lines.append(value)
                else:
                    continue
                break
            else:
                warnings.append(f"Oracle {label} lookup reached its time limit. Only complete objects are included.")
    except OracleOperationError as error:
        _record_error(warnings, errors, label, error)
    return bytes_left


def _synonyms(session, owners, has_objects, deadline, warnings, errors):
    # Older Oracle releases cap IN lists at 1,000 values. Fetch the full
    # PUBLIC fallback only in the last batch and deduplicate shared aliases.
    if len(owners) > 1000:
        aliases = {}
        for start in range(0, len(owners), 1000):
            group = owners[start:start + 1000]
            include_public = has_objects and start + len(group) == len(owners)
            rows = _synonyms(session, group, include_public, deadline, warnings, errors)
            aliases.update(dict.fromkeys(rows))
            if len(aliases) >= _MAX_SYNONYMS or monotonic() >= deadline:
                warnings.append("Oracle synonym lookup reached the catalog scan limit.")
                break
        return list(aliases)[:_MAX_SYNONYMS]
    # Bind names are generated locally. No Oracle identifier becomes SQL text.
    if len(owners) == 1:
        binds = {"owner": owners[0]}
        selected = "= :owner"
    else:
        binds = {f"owner{i}": owner for i, owner in enumerate(owners)}
        selected = "IN (" + ", ".join(f":{key}" for key in binds) + ")"
    binds["has_home_objects"] = int(has_objects)
    return _catalog_rows(session, _SYNONYM_SQL.format(selected=selected), binds, deadline,
                         _MAX_SYNONYMS, warnings, errors, "synonym")


def load_oracle_procedure_catalog(profile_name, owner, *, profile=None):
    """Read one legacy owner or a selection of owners with shared scan limits."""
    if profile is None:
        profile = _production_profile(_load_profiles(), profile_name)
    if profile.test_only:
        raise OracleConfigurationError("Choose a configured Oracle connection profile.")

    scoped = isinstance(owner, list)
    owners = owner if scoped else [owner]
    if not owners or any(not isinstance(name, str) or not name for name in owners):
        raise OracleConfigurationError("Choose at least one Oracle schema.")
    owners = list(dict.fromkeys(owners))
    files, objects, dependencies, definitions = [], [], [], []
    columns, type_methods = {}, {}
    warnings, errors = [], []
    present = set()
    with _open_profile(profile, probe=True) as session:
        if scoped:
            visible = _visible_schemas(session)["schemas"]
            if not set(owners).issubset(visible):
                raise OracleConfigurationError("A selected schema is unavailable. Reload the schema list and choose again.")

        deadline = monotonic() + _MAX_SOURCE_SECONDS
        bytes_left = _MAX_CATALOG_BYTES
        for name in owners:
            before = len(files), len(warnings)
            bytes_left = _append_source_files(session, name, files, warnings, errors,
                                              deadline=deadline, bytes_left=bytes_left, scoped=scoped)
            if before != (len(files), len(warnings)):
                present.add(name)

        deadline = monotonic() + _MAX_METADATA_SECONDS
        # Preserve the individual limits for ordinary and materialized views,
        # sharing each across all owners so large selections remain bounded.
        definition_limits = {"view": (_MAX_DEFINITIONS, _MAX_DEFINITIONS_BYTES),
                             "materialized view": (_MAX_DEFINITIONS, _MAX_DEFINITIONS_BYTES)}
        for name in owners:
            prefix = f"{name} " if scoped else ""
            binds = {"owner": name}
            before = len(objects), len(dependencies), len(definitions), len(warnings)
            objects.extend(_catalog_rows(session, _OBJECT_SQL, binds, deadline, _MAX_RELATIONS - len(objects),
                                         warnings, errors, prefix + "data object"))
            rows = _catalog_rows(session, _DEPENDENCY_SQL, binds, deadline, _MAX_DEPENDENCIES - len(dependencies),
                                 warnings, errors, prefix + "dependency")
            dependencies.extend((*row, name) if scoped else row for row in rows)
            for kind, statement in (("view", _VIEW_SQL), ("materialized view", _MVIEW_SQL)):
                count, size = definition_limits[kind]
                rows = _catalog_rows(session, statement, binds, deadline, count, warnings, errors,
                                     prefix + kind + " definition", max_length=_MAX_DEFINITION_BYTES, byte_limit=size)
                definitions.extend((*row, name) if scoped else row for row in rows)
                definition_limits[kind] = count - len(rows), size - sum(len((row[-1] or "").encode()) for row in rows)
            if before != (len(objects), len(dependencies), len(definitions), len(warnings)):
                present.add(name)
        before_aliases = len(warnings)
        synonyms = _synonyms(session, owners, bool(files or objects or dependencies or definitions),
                             deadline, warnings, errors)
        if scoped and files:
            # Enrich small catalogs in batches. The map retrieves metadata for
            # individual statements on demand, including in very large schemas.
            remaining = 4096
            candidates = {}
            for schema, table, kind in objects:
                if kind != "SYNONYM":
                    candidates.setdefault(schema, []).append(table)
            for schema, tables in candidates.items():
                if not remaining or monotonic() >= deadline:
                    break
                fields = read_procedure_columns(session, schema, tables, deadline=deadline, limit=remaining)
                columns[schema] = fields
                remaining -= sum(map(len, fields.values()))
            # A truncated set could make overloaded methods look unique.
            # Use the catalog only for owners whose metadata arrived in full.
            remaining = _MAX_TYPE_METHODS
            for schema in dict.fromkeys(file["owner"] for file in files):
                if not remaining or monotonic() >= deadline:
                    break
                notes = []
                rows = _catalog_rows(session, _TYPE_METHODS_SQL, {"owner": schema}, deadline, remaining,
                                     notes, [], "object method", call_limit_ms=3000)
                remaining -= len(rows)
                if not notes:
                    type_methods[schema] = rows

    if before_aliases == len(warnings):
        present.update(alias[1] if alias[4] == "PUBLIC" else alias[4] for alias in synonyms)
        for name in owners:
            if name not in present:
                warnings.append(f"No {name} routines or data objects were visible to this Oracle connection.")

    return {"files": files, "warnings": warnings, "synonyms": synonyms, "objects": objects, "columns": columns,
            "dependencies": dependencies, "definitions": definitions, "type_methods": type_methods, "errors": errors}
