"""Private, persistent snapshots for the Oracle Procedure Workbench."""

import hashlib
import hmac
import json
import os

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .models import ProcedureCatalogSnapshot
from .oracle import OracleConfigurationError, OracleOperationError, _load_profiles, _production_profile


@sensitive_variables("credentials", "identity")
def _resolve_profile(name):
    profile = _production_profile(_load_profiles(), name)
    if profile.encrypted_password:
        credentials = ("managed", profile.encrypted_password, os.environ.get("ETL_ORACLE_SECRET_KEY", ""))
    else:
        credentials = ("environment", profile.password_env, os.environ.get(profile.password_env, ""))
    identity = hmac.digest(settings.SECRET_KEY.encode(), json.dumps([
        "procedure-catalog-v1", profile.dsn, profile.user, *credentials,
    ]).encode(), "sha256").hex()
    return profile, identity


def _response(snapshot, *, cached, refresh_error=None):
    result = snapshot.result
    catalog = {**result["catalog"], "cached": cached, "loaded_at": snapshot.loaded_at.isoformat()}
    if refresh_error:
        catalog["refresh_error"] = refresh_error
    return {**result, "catalog": catalog}


def _schema_key(schemas):
    # Reuse existing single-owner snapshots. A reserved prefix separates sets
    # (including a quoted owner starting with '#') from literal schema names.
    if len(schemas) == 1 and not schemas[0].startswith("#"):
        return schemas[0]
    encoded = json.dumps(sorted(schemas), separators=(",", ":")).encode()
    return "#" + hashlib.sha256(encoded).hexdigest()


def load_procedure_snapshot(user, name, schemas, *, refresh, build):
    """Use a saved result for the exact active connection or refresh it in place."""
    profile, configuration = _resolve_profile(name)
    schema = _schema_key(schemas)
    scope = ProcedureCatalogSnapshot.objects.filter(user=user, profile=name, schema=schema)
    if not refresh:
        previous = scope.filter(configuration=configuration).first()
        if previous is not None:
            return _response(previous, cached=True)

    started_at = timezone.now()
    try:
        result = build(profile)
    except (OracleConfigurationError, OracleOperationError) as error:
        # Credential or target changes must not reveal the old snapshot, even
        # if the request originally saw the previous configuration.
        _, still_current = _resolve_profile(name)
        if still_current == configuration:
            previous = scope.filter(configuration=configuration).first()
            if previous is not None:
                return _response(previous, cached=True, refresh_error=str(error))
        raise

    with transaction.atomic():
        _, still_current = _resolve_profile(name)
        if still_current != configuration:
            raise OracleConfigurationError("The Oracle connection changed during the scan. Load its catalog again.")
        previous = scope.filter(configuration=configuration).first()
        errors = result["catalog"].get("errors")
        if previous is not None:
            if errors:
                return _response(previous, cached=True, refresh_error=errors[0])
            if previous.loaded_at > started_at:
                return _response(previous, cached=True)
        if errors and not (result["catalog"]["files"] or result["tables"]):
            raise OracleOperationError(errors[0])
        snapshot, _ = ProcedureCatalogSnapshot.objects.update_or_create(user=user, profile=name, schema=schema, defaults={
            "configuration": configuration, "result": result, "loaded_at": timezone.now(),
        })
    return _response(snapshot, cached=False)
