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
from oracle_containers import list_containers, select_container, valid_container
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
    # Dynamic SQL expands a single execution site into multiple statements.
    return f"#map-v5:{int(include_system)}:{sha256(owner.encode()).hexdigest()}:"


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
    count = manifest.result.get("pages") if isinstance(manifest.result, dict) else None
    if type(count) is not int or count < 0:
        return False
    for number in range(1, count + 1):
        page = snapshots.filter(schema=f"{manifest.schema}{number}", loaded_at=manifest.loaded_at).first()
        if page is None or not isinstance(page.result, str):
            return False
        try:
            data = zlib.decompress(base64.b64decode(page.result, validate=True))
        except (ValueError, zlib.error):
            return False
        # Pages already contain complete NDJSON lines. Keep them together so
        # ASGI need not switch threads once per view or procedure on replay.
        yield data
    return True


def _without_system(batch, system):
    visible = dict(batch)
    for key in ("objects", "statements", "definitions"):
        if key in batch:
            visible[key] = [node for node in batch[key] if node[0] not in system]
    if "edges" in batch:
        visible["edges"] = [edge for edge in batch["edges"] if edge[0] not in system and edge[3] not in system]
    return visible


def _qualify_batch(batch, container):
    """Keep same-named objects distinct, including aliases and external references."""
    def scoped(owner):
        return f"{container}.{owner}"

    result = dict(batch)
    for field in ("objects", "definitions"):
        if field in batch:
            result[field] = [[scoped(row[0]), *row[1:]] for row in batch[field]]
    if "edges" in batch:
        result["edges"] = [[scoped(a), an, ak, scoped(b), bn, bk, link]
                           for a, an, ak, b, bn, bk, link in batch["edges"]]
    if "statements" in batch:
        result["statements"] = [
            [scoped(owner), name, {**evidence, "routine": scoped(evidence["routine"])}
             if evidence.get("routine") else evidence]
            for owner, name, evidence in batch["statements"]
        ]
    if "warnings" in batch:
        result["warnings"] = [f"{container} · {warning}" for warning in batch["warnings"]]
    return result


def _scan_owner(session, owner, exclude, scope, prefix, configuration, container=None):
    started = timezone.now()
    partial = False
    page = bytearray()
    # Store compressed pages on disk for large owners. The existing snapshot
    # remains intact if Oracle fails or the browser disconnects mid-stream.
    spool = SpooledTemporaryFile(max_size=2 * _PAGE_BYTES)
    cacheable = True
    try:
        for batch in iter_schema_map(session, owner):
            partial |= bool(batch.get("partial"))
            if exclude:
                batch = _without_system(batch, exclude)
            if container:
                batch = _qualify_batch(batch, container)
            line = _line("batch", **batch)
            yield line
            if not partial and cacheable:
                page.extend(line)
                if len(page) >= _PAGE_BYTES:
                    try:
                        _write_page(spool, page)
                    except OSError:
                        # Temp space may run out on rollover. The streamed
                        # results are still good, but never publish this spool.
                        cacheable = False
                        page.clear()
                        yield _line("warning", message=f"{owner} cannot be cached. Continuing the live scan.")
        if partial:
            return False
        if not cacheable:
            return True
        try:
            if page:
                _write_page(spool, page)
            _publish(scope, prefix, configuration, started, spool)
        except (DatabaseError, OSError):
            logger.exception("Oracle map snapshot could not be saved")
            yield _line("warning", message=f"{owner} loaded but its snapshot could not be saved.")
    finally:
        try:
            spool.close()
        except OSError:
            logger.warning("Could not close the temporary Oracle map snapshot", exc_info=True)
    return True


def _schema_events(scope, configuration, owner, refresh, include_system, index, total, connect, container=None):
    _check_profile(scope["profile"], configuration)
    label = f"{container}.{owner}" if container else owner
    # The reserved separator cannot occur in Oracle identifiers. Default
    # connection snapshots stay separate from explicitly scoped scans.
    prefix = _scope_key(f"{container}\0{owner}" if container else owner, include_system)
    snapshots = ProcedureCatalogSnapshot.objects.filter(**scope, configuration=configuration)
    manifest = None if refresh else snapshots.filter(schema=prefix).first()
    yield _line("schema", index=index, total=total, owner=label, cached=manifest is not None)
    if manifest is not None:
        if (yield from _replay(snapshots, manifest)):
            return 1, 1
        yield _line("warning", message=f"The saved map for {label} changed or is incomplete. "
                    "Refresh to reload this schema.", partial=True)
        return 0, 0
    session, visible, excluded = connect()
    if owner not in visible or owner in excluded:
        reason = "a system schema" if owner in excluded else "unavailable to this connection"
        yield _line("warning", message=f"Skipped {label}. It is {reason}.", partial=True)
        return 0, 0
    try:
        if (yield from _scan_owner(session, owner, excluded, scope, prefix, configuration, container)):
            return 1, 0
    except OracleOperationError as error:
        if error.uncertain:
            raise
        yield _line("warning", message=f"Could not finish {label}. {error}", partial=True)
    return 0, 0


def _schema_scope(session, include_system=False):
    discovery = _visible_schemas(session)
    excluded = set() if include_system else {"SYS", "SYSTEM", *discovery.get("system_schemas", [])}
    excluded.discard("PUBLIC")
    session._map_excluded_owners = excluded
    return session, set(discovery["schemas"]), excluded


def _container_events(scope, profile, configuration, containers, refresh):
    yield _line("start", total=len(containers))
    # Recheck visibility even when replaying cached pages. A closed PDB must
    # never appear to have been scanned successfully from a stale snapshot.
    with _open_profile(profile, probe=True) as session:
        discovery = list_containers(session)
    total = completed = cached = loaded = 0
    skipped, closed = [], []
    for index, name in enumerate(containers, 1):
        _check_profile(scope["profile"], configuration)
        yield _line("container", name=name, index=index, total=len(containers))
        try:
            if name not in discovery["containers"]:
                raise OracleOperationError("The container is no longer visible. Reload the container list.")
            with _open_profile(profile, probe=True) as session:
                select_container(session, name, discovery)
                context = _schema_scope(session)
                owners = sorted(context[1] - context[2] - {"PUBLIC"})
                if not owners:
                    yield _line("warning", message=f"{name} has no visible application schemas.")
                total += len(owners)
                for position, owner in enumerate(owners, 1):
                    count, hits = yield from _schema_events(
                        scope, configuration, owner, refresh, False, position, len(owners), lambda: context, name)
                    completed += count
                    cached += hits
            loaded += 1
        except OracleOperationError as exc:
            skipped.append(name)
            if exc.code == "ORA-65024":
                closed.append(name)
            yield _line("warning", message=f"Skipped {name}. {exc}", partial=True, container=name, code=exc.code)
    yield _line("done", completed=completed, total=total, cached=cached, partial=bool(skipped) or completed < total,
                containers=len(containers), loaded_containers=loaded, skipped=skipped, closed=closed)


def _events(user_id, name, profile, configuration, owners, refresh, include_system, containers=None):
    scope = {"user_id": user_id, "profile": name}
    try:
        if containers:
            yield from _container_events(scope, profile, configuration, containers, refresh)
            return
        total = len(owners)
        yield _line("start", total=total)
        cached = completed = 0
        with ExitStack() as stack:
            context = None

            def connect():
                nonlocal context
                if context is None:
                    context = _schema_scope(stack.enter_context(_open_profile(profile, probe=True)), include_system)
                return context

            for index, owner in enumerate(owners, 1):
                count, hits = yield from _schema_events(
                    scope, configuration, owner, refresh, include_system, index, total, connect)
                completed += count
                cached += hits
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
        containers = None
        if "containers" in payload:
            selected = payload["containers"]
            if (not isinstance(selected, list) or not selected or len(selected) > 4098 or
                    not all(map(valid_container, selected)) or include_system or payload.get("schemas")):
                raise ValueError("Choose containers to load all their non-system schemas.")
            containers = list(dict.fromkeys(selected))
            owners = []
        else:
            owners = _selected_schemas(payload.get("schemas"))
        profile, configuration = _resolve_profile(name)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    events = _events(request.user.pk, name, profile, configuration, owners, refresh, include_system, containers)
    return StreamingHttpResponse(
        _asgi_stream(events) if hasattr(request, "scope") else events,
        content_type="application/x-ndjson; charset=utf-8",
        headers={"X-Accel-Buffering": "no"},
    )
