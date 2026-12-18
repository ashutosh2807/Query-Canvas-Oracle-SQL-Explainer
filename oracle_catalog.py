"""Read column metadata for QueryCanvas without executing the analyzed SQL."""

from time import monotonic

from etl.oracle import OracleConfigurationError, _load_profiles, _open_profile


_MAX_OBJECTS = 128
_MAX_COLUMNS = 4096
_MAX_SYNONYM_DEPTH = 8
_LOOKUP_BUDGET_SECONDS = 8

_CURRENT_SCHEMA_SQL = """
    SELECT SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA'), SYS_CONTEXT('USERENV', 'SESSION_USER')
    FROM SYS.DUAL
"""
_COLUMN_SQL = """
    SELECT c.column_name
    FROM SYS.ALL_TAB_COLUMNS c
    WHERE c.owner = :owner AND c.table_name = :table_name AND c.column_id IS NOT NULL
      AND EXISTS (
          SELECT 1 FROM SYS.ALL_OBJECTS o
          WHERE o.owner = c.owner AND o.object_name = c.table_name
            AND o.object_type IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW')
      )
    ORDER BY c.column_id
"""
_SYNONYM_SQL = """
    SELECT s.table_owner, s.table_name, s.db_link
    FROM SYS.ALL_SYNONYMS s
    WHERE s.synonym_name = :table_name
      AND (s.owner = :owner OR (
          s.owner = 'PUBLIC' AND :allow_public = 1 AND NOT EXISTS (
              SELECT 1 FROM SYS.ALL_OBJECTS o
              WHERE o.owner = :owner AND o.object_name = :table_name
                AND o.object_type IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'SYNONYM',
                    'SEQUENCE', 'PROCEDURE', 'FUNCTION', 'PACKAGE', 'TYPE')
          )
      ))
    ORDER BY CASE WHEN s.owner = :owner THEN 0 ELSE 1 END
"""


class _CatalogDeadline(Exception):
    """The metadata lookup reached its time budget."""


def _query_catalog(session, deadline, sql, binds, limit):
    timeout = int((deadline - monotonic()) * 1000)
    if timeout <= 0:
        raise _CatalogDeadline
    max_call_timeout = min(session.profile.call_timeout_ms, 5000)
    with session.operation("catalog lookup"), session.connection.cursor() as cursor:
        session.connection.call_timeout = min(timeout, max_call_timeout)
        cursor.arraysize = limit
        cursor.prefetchrows = limit
        cursor.execute(sql, binds)
        timeout = int((deadline - monotonic()) * 1000)
        if timeout <= 0:
            raise _CatalogDeadline
        session.connection.call_timeout = min(timeout, max_call_timeout)
        return cursor.fetchmany(limit)


def _resolve_columns(query, table, allow_public, remaining, columns, synonyms):
    visited = set()
    for _ in range(_MAX_SYNONYM_DEPTH):
        if table in visited:
            break
        visited.add(table)
        owner, table_name = table
        binds = {"owner": owner, "table_name": table_name}
        if table not in columns:
            rows = query(_COLUMN_SQL, binds, remaining + 1)
            # None distinguishes a truncated object from one without metadata.
            columns[table] = [row[0] for row in rows] if len(rows) <= remaining else None
        fields = columns[table]
        if fields is None or fields:
            return fields

        lookup = (table, allow_public)
        if lookup not in synonyms:
            rows = query(_SYNONYM_SQL, {**binds, "allow_public": int(allow_public)}, 1)
            synonyms[lookup] = rows[0] if rows else None
        target = synonyms[lookup]
        if not target:
            break
        owner, table_name, db_link = target
        if not owner or not table_name or db_link:
            break
        table = (owner, table_name)
        allow_public = False
    return None


def load_oracle_schema(profile_name, table_refs):
    """Return ordered visible column names and any unresolved references.

    Input names use Oracle dictionary case. The caller handles query parsing,
    authorization, and falling back to SQL-only analysis.
    """
    refs = list(dict.fromkeys(table_refs))
    if not refs:
        return {}, []
    profile = _load_profiles().get(profile_name)
    if profile is None or profile.test_only:
        raise OracleConfigurationError("Choose a configured Oracle connection profile.")

    schema = {}
    with _open_profile(profile, probe=True) as session:
        deadline = monotonic() + _LOOKUP_BUDGET_SECONDS
        remaining = _MAX_COLUMNS
        columns, synonyms = {}, {}

        def query(sql, binds, limit):
            return _query_catalog(session, deadline, sql, binds, limit)

        try:
            rows = query(_CURRENT_SCHEMA_SQL, {}, 1)
            if rows:
                current_schema, session_user = rows[0]
                for ref in refs[:_MAX_OBJECTS]:
                    if not remaining:
                        break
                    owner, table_name = ref
                    # Only fall back to PUBLIC when we can see local objects
                    # that would take precedence over its synonym.
                    allow_public = owner is None and current_schema == session_user
                    result = _resolve_columns(
                        query, (owner or current_schema, table_name),
                        allow_public, remaining, columns, synonyms,
                    )
                    if result and len(result) <= remaining:
                        schema[ref] = result
                        remaining -= len(result)
        except _CatalogDeadline:
            pass
    return schema, [ref for ref in refs if ref not in schema]
