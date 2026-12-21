"""Authenticated workspace for static analysis of Oracle PL/SQL source."""

import json
from functools import wraps
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, RequestDataTooBig
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from etl.oracle import OracleConfigurationError, OracleOperationError, oracle_profiles, _open_profile
from etl.procedure_catalog_cache import load_procedure_snapshot, _resolve_profile
from oracle_containers import list_containers
from organization.access import can_analyze_procedures, can_manage
from organization.models import Section
from oracle_procedure_catalog import list_oracle_schemas, load_oracle_procedure_catalog
from oracle_procedure_lineage import DEFAULT_SCHEMA, analyze_procedure_workspace


MAX_WORKSPACE_FILES = 100
MAX_SOURCE_BYTES = 1024 ** 2
MAX_WORKSPACE_BYTES = 4 * 1024 ** 2


def procedure_admin(view):
    @login_required
    @wraps(view)
    def checked(request, *args, **kwargs):
        if not can_analyze_procedures(request.user):
            raise PermissionDenied("Procedure Workbench requires a QueryCanvas or Flow Manager admin role.")
        return view(request, *args, **kwargs)

    return checked


@procedure_admin
@require_GET
@never_cache
def procedure_workbench(request):
    drive_file = request.GET.get("file", "")
    try:
        drive_file = str(UUID(drive_file)) if drive_file else ""
    except ValueError:
        drive_file = ""
    profiles = ()
    if can_manage(request.user, Section.FLOW):
        try:
            profiles = sorted(oracle_profiles(), key=str.casefold)
        except OracleConfigurationError:
            pass
    return render(request, "procedure_workbench.html", {
        "workspace_key": str(request.user.pk),
        "drive_file": drive_file,
        "oracle_profiles": profiles,
    })


def workspace_files(payload):
    incoming = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(incoming, list) or not incoming:
        raise ValueError("Add at least one PL/SQL source file.")
    if len(incoming) > MAX_WORKSPACE_FILES:
        raise OverflowError(f"Analyze up to {MAX_WORKSPACE_FILES} files at a time.")
    files = []
    ids = set()
    total_bytes = 0
    for index, entry in enumerate(incoming, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"Source file {index} must include a name and SQL text.")
        name, source = entry.get("name"), entry.get("source")
        identifier = entry.get("id", f"source-{index}")
        if not isinstance(name, str) or not name.strip() or len(name) > 240 or not name.isprintable():
            raise ValueError(f"Source file {index} needs a valid display name.")
        if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 128 or identifier in ids:
            raise ValueError(f"Source file {index} needs a unique identifier.")
        if not isinstance(source, str) or not source.strip() or "\0" in source:
            raise ValueError(f"Source file {index} needs valid PL/SQL text.")
        size = len(source.encode("utf-8"))
        if size > MAX_SOURCE_BYTES:
            raise OverflowError(f"Source file {index} exceeds the 1 MiB analysis limit.")
        total_bytes += size
        if total_bytes > MAX_WORKSPACE_BYTES:
            raise OverflowError("Analyze up to 4 MiB of source across the workspace at a time.")
        ids.add(identifier)
        files.append({"id": identifier, "name": name.strip(), "source": source})
    return files


@procedure_admin
@require_GET
@never_cache
def procedure_containers(request):
    if not can_manage(request.user, Section.FLOW):
        raise PermissionDenied("Oracle container lookup requires a Flow Manager admin role.")
    try:
        profile, _ = _resolve_profile(request.GET.get("oracle_profile", ""))
        with _open_profile(profile, probe=True) as session:
            return JsonResponse(list_containers(session))
    except OracleConfigurationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except OracleOperationError as exc:
        return JsonResponse({"error": str(exc)}, status=502)


@procedure_admin
@require_GET
@never_cache
def procedure_schemas(request):
    if not can_manage(request.user, Section.FLOW):
        raise PermissionDenied("Oracle schema lookup requires a Flow Manager admin role.")
    profile = request.GET.get("oracle_profile")
    if not profile or not profile.strip():
        return JsonResponse({"error": "Choose an Oracle connection."}, status=400)
    try:
        return JsonResponse(list_oracle_schemas(profile))
    except OracleConfigurationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except OracleOperationError as exc:
        return JsonResponse({"error": str(exc)}, status=502)


def _selected_schemas(value):
    if not isinstance(value, list) or not value:
        raise ValueError("Choose at least one Oracle schema.")
    # Preserve case and punctuation in quoted Oracle identifiers. Oracle also
    # verifies the exact owners against this profile's visible catalog on scan.
    if any(not isinstance(owner, str) or not owner.strip() or not owner.isprintable()
           or owner == "PUBLIC" or len(owner.encode("utf-8")) > 128 for owner in value):
        raise ValueError("Choose valid Oracle schemas.")
    return list(dict.fromkeys(value))


def _analyze_catalog(name, profile, schemas):
    catalog = load_oracle_procedure_catalog(name, schemas, profile=profile)
    catalog_inputs = {argument: catalog[key] for key, argument in (
        ("synonyms", "private_synonyms"), ("objects", "catalog_objects"),
        ("dependencies", "catalog_dependencies"), ("definitions", "catalog_definitions"), ("columns", "catalog_columns"),
        ("type_methods", "catalog_type_methods"),
    ) if key in catalog}
    result = analyze_procedure_workspace(catalog["files"], home_schema=schemas[0], schemas=schemas, **catalog_inputs)
    result["catalog"] = {"files": catalog["files"], "warnings": catalog["warnings"], "lineage_version": 4}
    if catalog.get("errors"):
        result["catalog"]["errors"] = catalog["errors"]
    if "objects" in catalog:
        result["catalog"]["object_count"] = len(catalog["objects"])
    return result


@procedure_admin
@require_POST
@never_cache
def procedure_analyze(request):
    if request.content_type != "application/json":
        return JsonResponse({"error": "Send the sources as JSON."}, status=415)
    try:
        payload = json.loads(request.body)
    except RequestDataTooBig:
        return JsonResponse({"error": "The analysis request is too large."}, status=413)
    except (ValueError, RecursionError):
        return JsonResponse({"error": "Send a valid JSON request."}, status=400)
    if isinstance(payload, dict) and "oracle_profile" in payload:
        if not can_manage(request.user, Section.FLOW):
            raise PermissionDenied("Oracle source lookup requires a Flow Manager admin role.")
        profile = payload["oracle_profile"]
        if not isinstance(profile, str) or not profile.strip():
            return JsonResponse({"error": "Choose an Oracle connection."}, status=400)
        refresh = payload.get("refresh_catalog", False)
        if type(refresh) is not bool:
            return JsonResponse({"error": "Choose whether to refresh the Oracle catalog."}, status=400)
        try:
            schemas = sorted(_selected_schemas(payload.get("schemas")))
            result = load_procedure_snapshot(request.user, profile, schemas, refresh=refresh,
                                             build=lambda connection: _analyze_catalog(profile, connection, schemas))
        except OracleConfigurationError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except OracleOperationError as exc:
            return JsonResponse({"error": str(exc)}, status=502)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        return JsonResponse({**result, "schemas": schemas, "oracle_profile": profile})
    try:
        files = workspace_files(payload)
        schemas = _selected_schemas(payload["schemas"]) if "schemas" in payload else None
    except UnicodeEncodeError:
        return JsonResponse({"error": "Source files must contain valid UTF-8 text."}, status=400)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except OverflowError as exc:
        return JsonResponse({"error": str(exc)}, status=413)

    return JsonResponse(analyze_procedure_workspace(
        files, home_schema=schemas[0] if schemas else DEFAULT_SCHEMA, schemas=schemas,
    ))
