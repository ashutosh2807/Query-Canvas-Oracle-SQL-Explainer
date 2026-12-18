"""Stream the Oracle database map with private, per-owner snapshot pages."""

import base64
from contextlib import ExitStack
from hashlib import sha256
import json
import logging
from tempfile import SpooledTemporaryFile
import zlib

from asgiref.sync import sync_to_async
from django.core.exceptions import RequestDataTooBig
from django.db import DatabaseError, transaction
from django.http import JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from etl.models import ProcedureCatalogSnapshot
from etl.oracle import OracleConfigurationError, OracleOperationError, _open_profile
from etl.procedure_catalog_cache import _resolve_profile
from oracle_procedure_catalog import _visible_schemas
from organization.access import can_manage
from organization.models import Section
from procedure_views import _selected_schemas, procedure_admin


logger = logging.getLogger(__name__)
_PAGE_BYTES = 512 * 1024


def iter_schema_map(session, owner):
    from oracle_procedure_map import iter_schema_map as scan
    return scan(session, owner)


def _line(event, **data):
    return (json.dumps({"type": event, **data}, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def _scope_key(owner, include_system):
    # The catalog's own keys are literal owners or # followed by a hex digest.
    # Statements and definition fingerprints are additive. Older maps still
    # supply the graph until the user refreshes the saved snapshot.
    return f"#map-v3:{int(include_system)}:{sha256(owner.encode()).hexdigest()}:"


def _write_page(spool, page):
    spool.write(base64.b64encode(zlib.compress(page, level=1)) + b"\n")
    page.clear()


def _check_profile(name, configuration):
    if _resolve_profile(name)[1] != configuration:
        raise OracleConfigurationError("The connection changed. Reload the Oracle map.")


@transaction.atomic
def _publish(scope, prefix, configuration, started, spool):
    """Publish only complete owners. No transaction stays open during Oracle I/O."""
    _check_profile(scope["profile"], configuration)
    snapshots = ProcedureCatalogSnapshot.objects.filter(**scope, schema__startswith=prefix)
    if snapshots.filter(schema=prefix, loaded_at__gt=started).exists():
        return
    snapshots.delete()
    loaded = timezone.now()
    fields = {**scope, "configuration": configuration, "loaded_at": loaded}
    spool.seek(0)
    count = 0
    for count, encoded in enumerate(spool, 1):
        ProcedureCatalogSnapshot.objects.create(**fields, schema=f"{prefix}{count}", result=encoded.strip().decode("ascii"))
    ProcedureCatalogSnapshot.objects.create(**fields, schema=prefix, result={"pages": count})


def _replay(snapshots, manifest):
    # Read one page at a time, without holding a database cursor across yields.
    for number in range(1, manifest.result["pages"] + 1):
        page = snapshots.filter(schema=f"{manifest.schema}{number}", loaded_at=manifest.loaded_at).first()
        if page is None:
            raise OracleConfigurationError("The saved map changed. Load the map again.")
        data = zlib.decompress(base64.b64decode(page.result))
        for line in data.splitlines(keepends=True):
            yield line


def _without_system(batch, system):
    visible = dict(batch)
    for key in ("objects", "statements", "definitions"):
        if key in batch:
            visible[key] = [node for node in batch[key] if node[0] not in system]
    if "edges" in batch:
        visible["edges"] = [edge for edge in batch["edges"] if edge[0] not in system and edge[3] not in system]
    return visible


def _scan_owner(session, owner, exclude, scope, prefix, configuration):
    started = timezone.now()
    partial = False
    page = bytearray()
    # Store compressed pages on disk for large owners. The existing snapshot
    # remains intact if Oracle fails or the browser disconnects mid-stream.
    with SpooledTemporaryFile(max_size=2 * _PAGE_BYTES) as spool:
        for batch in iter_schema_map(session, owner):
            partial |= bool(batch.get("partial"))
            if exclude:
                batch = _without_system(batch, exclude)
            line = _line("batch", **batch)
            yield line
            if not partial:
                page.extend(line)
                if len(page) >= _PAGE_BYTES:
                    _write_page(spool, page)
        if partial:
            return False
        if page:
            _write_page(spool, page)
        try:
            _publish(scope, prefix, configuration, started, spool)
        except DatabaseError:
            logger.exception("Oracle map snapshot could not be saved")
            yield _line("warning", message=f"{owner} loaded but its snapshot could not be saved.")
    return True


def _events(user_id, name, profile, configuration, owners, refresh, include_system):
    total = len(owners)
    yield _line("start", total=total)
    scope = {"user_id": user_id, "profile": name}
    snapshots = ProcedureCatalogSnapshot.objects.filter(**scope, configuration=configuration)
    cached = completed = 0
    session = visible = None
    try:
        with ExitStack() as stack:
            for index, owner in enumerate(owners, 1):
                _check_profile(name, configuration)
                prefix = _scope_key(owner, include_system)
                manifest = None if refresh else snapshots.filter(schema=prefix).first()
                yield _line("schema", index=index, total=total, owner=owner, cached=manifest is not None)
                if manifest is not None:
                    yield from _replay(snapshots, manifest)
                    cached += 1
                    completed += 1
                    continue
                if session is None:
                    session = stack.enter_context(_open_profile(profile, probe=True))
                    discovery = _visible_schemas(session)
                    visible = set(discovery["schemas"])
                    excluded = set() if include_system else {"SYS", "SYSTEM", *discovery.get("system_schemas", [])}
                    excluded.discard("PUBLIC")
                    session._map_excluded_owners = excluded
                if owner not in visible or owner in excluded:
                    reason = "a system schema" if owner in excluded else "unavailable to this connection"
                    yield _line("warning", message=f"Skipped {owner}. It is {reason}.", partial=True)
                    continue
                try:
                    if (yield from _scan_owner(session, owner, excluded, scope, prefix, configuration)):
                        completed += 1
                except OracleOperationError as error:
                    if error.uncertain:
                        raise
                    yield _line("warning", message=f"Could not finish {owner}. {error}", partial=True)
        yield _line("done", completed=completed, total=total, cached=cached, partial=completed < total)
    except (OracleConfigurationError, OracleOperationError) as exc:
        yield _line("error", message=str(exc))
    except Exception:
        logger.exception("Oracle map stream failed")
        yield _line("error", message="The database map could not finish. Refresh the map and try again.")


async def _asgi_stream(events):
    # Django would otherwise materialize a synchronous iterator in ASGI mode.
    advance = sync_to_async(next, thread_sensitive=True)
    try:
        while (line := await advance(events, None)) is not None:
            yield line
    finally:
        await sync_to_async(events.close, thread_sensitive=True)()


@procedure_admin
@require_POST
@never_cache
def procedure_map(request):
    if not can_manage(request.user, Section.FLOW):
        return JsonResponse({"error": "Oracle maps require a Flow Manager admin role."}, status=403)
    if request.content_type != "application/json":
        return JsonResponse({"error": "Send the selection as JSON."}, status=415)
    try:
        payload = json.loads(request.body)
    except RequestDataTooBig:
        return JsonResponse({"error": "The map request is too large."}, status=413)
    except (ValueError, RecursionError):
        return JsonResponse({"error": "Send a valid JSON request."}, status=400)
    if not isinstance(payload, dict) or not isinstance(payload.get("oracle_profile"), str):
        return JsonResponse({"error": "Choose an Oracle connection."}, status=400)
    name = payload["oracle_profile"]
    refresh = payload.get("refresh_catalog", False)
    include_system = payload.get("include_system", False)
    if type(include_system) is not bool:
        return JsonResponse({"error": "Choose whether to include system schemas."}, status=400)
    if type(refresh) is not bool:
        return JsonResponse({"error": "Choose whether to refresh the Oracle map."}, status=400)
    try:
        owners = _selected_schemas(payload.get("schemas"))
        profile, configuration = _resolve_profile(name)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    events = _events(request.user.pk, name, profile, configuration, owners, refresh, include_system)
    return StreamingHttpResponse(
        _asgi_stream(events) if hasattr(request, "scope") else events,
        content_type="application/x-ndjson; charset=utf-8",
        headers={"X-Accel-Buffering": "no"},
    )
