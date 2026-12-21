"""Read one selected definition or SQL statement from the Oracle dictionary."""

from hashlib import sha256
import json
import re

from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from etl.oracle import OracleConfigurationError, OracleOperationError, _open_profile
from etl.procedure_catalog_cache import _resolve_profile
from oracle_procedure_catalog import _MVIEW_SQL, _VIEW_SQL, read_procedure_columns
from oracle_model import analyze_oracle_sql
from oracle_procedure_lineage import MAX_SQL_SIZE, _statement_lineage
from oracle_procedure_map import _SOURCE, map_routines, parse_map_unit, read_map_unit
from organization.access import can_manage
from organization.models import Section
from procedure_views import _selected_schemas, procedure_admin
from oracle_containers import select_container, valid_container
from oracle_dynamic_sql import analysis_text, runtime_name


_VIEWS = {"VIEW": (_VIEW_SQL, "view_name"), "MATERIALIZED VIEW": (_MVIEW_SQL, "mview_name")}
_UNITS = {"PACKAGE BODY", "PROCEDURE", "FUNCTION", "TRIGGER"}


def _read(session, owner, name, kind):
    with session.operation("lineage evidence lookup"), session.connection.cursor() as cursor:
        session.connection.call_timeout = min(10000, session.profile.call_timeout_ms)
        params = {"owner": owner, "unit": name}
        if kind in _VIEWS:
            query, column = _VIEWS[kind]
            query = query.split("ORDER BY")[0] + f" AND {column} = :unit"
            cursor.execute(query, {**params, "max_length": MAX_SQL_SIZE})
            row = cursor.fetchone()
            return row[2] if row else None
        cursor.execute(_SOURCE + " AND name = :unit AND type = :kind ORDER BY line", {**params, "kind": kind})
        return read_map_unit(cursor)


def _matching_sql(source, kind, line, digest):
    if not source:
        return None
    if kind in _VIEWS:
        if sha256(source.encode()).hexdigest() == digest:
            return {"sql": source, "kind": "SELECT"}
        return None
    parsed = parse_map_unit(source, kind)
    if parsed:
        for _, _, statements in map_routines(parsed, source):
            for step, fingerprint in statements:
                if step["line"] == line and fingerprint == digest:
                    return step
    return None


def _columns(session, owner, match):
    """Enrich a verified statement from its own schema without executing it."""
    sql = analysis_text(match["sql"], match.get("dynamic_sql"))
    if "*" not in sql and not (match["kind"] == "INSERT" and re.search(r"\bVALUES\b", sql, re.I)):
        return {}
    report = analyze_oracle_sql(sql, include_lineage_paths=False)
    keys = {tuple(node["catalog_lookup"]) for node in report.get("graph", {}).get("nodes", ())
            if node.get("catalog_lookup") and node["catalog_lookup"][0] in (None, owner)}
    partial = match.get("dynamic_sql", {}).get("unresolved")
    fields = read_procedure_columns(session, owner, sorted({table for _, table in keys
                                                            if not partial or not runtime_name(table)}))
    return {key: fields[key[1]] for key in keys if key[1] in fields}


@procedure_admin
@require_POST
@never_cache
def procedure_evidence(request):
    """Only return SQL matching the selected map evidence, never execute it."""
    if not can_manage(request.user, Section.FLOW):
        return JsonResponse({"error": "Oracle source lookup requires a Flow Manager admin role."}, status=403)
    if request.content_type != "application/json":
        return JsonResponse({"error": "Send the selection as JSON."}, status=415)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
        owner, = _selected_schemas([data.get("owner")])
        container = data.get("container")
        if container is not None and not valid_container(container):
            raise ValueError
        name, kind = data.get("name"), data.get("kind")
        line, digest = data.get("line"), data.get("digest")
        if (not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.encode()) <= 128
                or not isinstance(kind, str) or kind not in _VIEWS and kind not in _UNITS
                or kind in _UNITS and (type(line) is not int or line <= 0)
                or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)):
            raise ValueError
    except (ValueError, RecursionError, RequestDataTooBig):
        return JsonResponse({"error": "Choose a statement or view in the loaded map."}, status=400)

    profile_name = data.get("oracle_profile")
    try:
        profile, identity = _resolve_profile(profile_name)
        with _open_profile(profile, probe=True) as session:
            if container is not None:
                select_container(session, container)
            source = _read(session, owner, name, kind)
            try:
                match = _matching_sql(source, kind, line, digest)
            except (ValueError, IndexError, RecursionError):
                match = None
            if not match or len(match["sql"]) > MAX_SQL_SIZE:
                return JsonResponse({"error": "The source changed or is unavailable. Refresh the map to update its evidence."},
                                    status=409)
            columns = _columns(session, owner, match)
        if identity != _resolve_profile(profile_name)[1]:
            raise OracleConfigurationError("The connection changed. Reload the map.")
    except OracleConfigurationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except OracleOperationError as exc:
        return JsonResponse({"error": str(exc)}, status=502)

    result = {"text": match["sql"], "controls": match.get("controls", [])}
    if match.get("dynamic_sql"):
        result.update(dynamic=True, dynamic_sql=match["dynamic_sql"])
    variables = tuple(name[1:-1].replace('""', '"') if name.startswith('"') else name
                      for name in match.get("plsql_variables", ()))
    _, _, _, outputs, warnings = _statement_lineage(match["sql"], match["kind"], variables, step=result,
                                                   record_inputs=match.get("record_inputs", ()), oracle_catalog=columns,
                                                   dynamic_sql=match.get("dynamic_sql"))
    result["column_lineage"] = outputs
    result["notes"] = list(dict.fromkeys(message for _, message in warnings))[:8]
    return JsonResponse(result)
