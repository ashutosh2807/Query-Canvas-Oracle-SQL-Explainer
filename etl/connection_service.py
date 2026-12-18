"""Configure Oracle identities and coordinate health checks across processes."""

import base64
import hashlib
import hmac
import json
import logging
import os
import sys
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from organization.access import can_manage, is_super_admin
from organization.models import Section

from .connection_models import OracleConnection, OracleProbe
from .oracle import (
    OracleConfigurationError, OracleOperationError, _load_profiles, _managed_profile,
    _validate_profiles, probe_oracle,
)


CHECK_INTERVAL = timedelta(seconds=60)
LIVE_WINDOW = timedelta(minutes=3)
CLAIM_WINDOW = timedelta(seconds=90)
log = logging.getLogger(__name__)


def _password_cipher():
    try:
        from cryptography.fernet import Fernet
    except (ImportError, OSError) as error:
        log.warning("Oracle credential encryption could not load with %s.", sys.executable, exc_info=True)
        if isinstance(error, ModuleNotFoundError) and error.name == "cryptography":
            raise OracleConfigurationError(
                "This Python environment is missing cryptography. "
                "Install requirements-etl.txt using the Python interpreter that runs QueryCanvas."
            ) from None
        raise OracleConfigurationError(
            "This Python environment could not load cryptography. "
            "Reinstall cryptography from a binary wheel using the Python interpreter that runs QueryCanvas."
        ) from None
    secret = os.environ.get("ETL_ORACLE_SECRET_KEY") or settings.SECRET_KEY
    key = hmac.digest(secret.encode("utf-8"), b"QueryCanvas Oracle credential encryption v1", "sha256")
    return Fernet(base64.urlsafe_b64encode(key))


@sensitive_variables("password")
def encrypt_password(password):
    return _password_cipher().encrypt(password.encode("utf-8")).decode("ascii")


@sensitive_variables()
def decrypt_password(encrypted):
    try:
        return _password_cipher().decrypt(encrypted.encode("ascii")).decode("utf-8")
    except OracleConfigurationError:
        raise
    except Exception:
        raise OracleConfigurationError(
            "The worker could not read the saved password. Use the same Oracle secret key in both processes."
        ) from None


def _configuration_token(profile):
    config = json.dumps([
        profile.dsn, profile.user, profile.password_env, sorted(profile.routines),
        profile.test_profile, profile.test_only, profile.call_timeout_ms,
        profile.max_blob_bytes, profile.encrypted_password,
    ])
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), config.encode("utf-8"), hashlib.sha256).hexdigest()


def _pending(row, now):
    return row and row.request_id and row.requested_at and (row.claimed_at or row.requested_at) >= now - CLAIM_WINDOW


def can_manage_connection(actor, connection=None):
    """Check the Flow Manager role and, for an existing profile, its owner."""
    if is_super_admin(actor):
        return True
    return can_manage(actor, Section.FLOW) and (connection is None or connection.owner_id == actor.pk)


def eligible_test_profiles(actor, profiles):
    """List the test profiles an administrator can link to a new configuration."""
    names = {name for name, profile in profiles.items() if profile.test_only}
    if is_super_admin(actor) or not names:
        return names
    if not can_manage(actor, Section.FLOW):
        return set()
    return set(OracleConnection.objects.filter(pk__in=names, owner=actor).values_list("pk", flat=True))


def _workflow_or_test_reference(name, profiles):
    from .models import FlowRevision

    return any(profile.test_profile == name for profile in profiles.values()) or FlowRevision.objects.filter(
        profile=name,
    ).exists()


def _active_job_reference(name):
    from data_desk.models import JobStatus, TransferJob

    from .models import FlowRun, MetadataJob

    return TransferJob.objects.filter(profile=name, status__in=(JobStatus.QUEUED, JobStatus.RUNNING)).exists() or (
        MetadataJob.objects.filter(profile=name, status__in=(FlowRun.Status.QUEUED, FlowRun.Status.RUNNING)).exists()
    )


def target_is_pinned(name, profiles):
    return _workflow_or_test_reference(name, profiles) or _active_job_reference(name)


def connection_delete_blocker(name, profiles):
    from data_desk.models import SavedWorkflow

    if _workflow_or_test_reference(name, profiles):
        return "This connection is referenced by a published workflow or test link."
    if _active_job_reference(name):
        return "This connection has queued or running jobs."
    if SavedWorkflow.objects.filter(profile=name).exists():
        return "This connection is referenced by a saved Data Desk workflow."
    return ""


def _locked_connection(actor, name):
    connection = OracleConnection.objects.select_for_update().filter(pk=name).first()
    if connection is None:
        raise OracleConfigurationError("Choose a saved Oracle connection.")
    if not can_manage_connection(actor, connection):
        raise PermissionDenied("You can manage only your own Oracle connections.")
    return connection


@transaction.atomic
@sensitive_variables("password", "values")
def save_connection(actor, values, *, existing=None):
    if not can_manage_connection(actor):
        raise PermissionDenied("Oracle connection settings require Flow Manager administrator access.")
    row = _locked_connection(actor, existing.name) if existing else None
    profiles = _load_profiles()
    if row is None:
        duplicate = values["name"].casefold() in {name.casefold() for name in profiles}
        if duplicate or OracleConnection.objects.filter(pk__iexact=values["name"]).exists():
            raise OracleConfigurationError("A connection already uses that profile name.")
        row = OracleConnection(name=values["name"], owner=actor)
    target = values["dsn"], values["username"], values["test_only"]
    if existing and target != (row.dsn, row.username, row.test_only):
        if _workflow_or_test_reference(row.name, profiles):
            raise OracleConfigurationError("This connection is referenced by a workflow or test link. Create a new profile to change its target.")
        if _active_job_reference(row.name):
            raise OracleConfigurationError("Wait for the queued or running jobs to finish before changing this connection's target.")
    test_profile = values["test_profile"]
    if test_profile != row.test_profile:
        from .models import FlowRevision

        if test_profile and test_profile not in eligible_test_profiles(actor, profiles):
            raise OracleConfigurationError("Choose a test connection available to your account.")
        if row.test_profile and FlowRevision.objects.filter(profile=row.name).exists():
            raise OracleConfigurationError("This workflow profile has a pinned test connection. Create a new profile to use another test connection.")
    row.dsn, row.username, row.test_only = target
    password = values["password"]
    if password:
        row.password_encrypted = encrypt_password(password)
    if not row.password_encrypted:
        raise OracleConfigurationError("Enter the Oracle account password.")
    row.routines = values["routines"]
    row.test_profile = test_profile
    row.updated_by = actor
    configured = _managed_profile(row)
    _validate_profiles({**profiles, row.name: configured})
    row.save()
    _queue(row.name, _configuration_token(configured), timezone.now())
    return row


@transaction.atomic
def delete_connection(actor, name):
    """Remove an unused app-managed connection and its saved catalog and health state."""
    from .models import ProcedureCatalogSnapshot

    if not can_manage_connection(actor):
        raise PermissionDenied("Oracle connection settings require Flow Manager administrator access.")
    row = _locked_connection(actor, name)
    blocker = connection_delete_blocker(row.name, _load_profiles())
    if blocker:
        raise OracleConfigurationError(blocker)
    ProcedureCatalogSnapshot.objects.filter(profile=row.name).delete()
    OracleProbe.objects.filter(profile=row.name).delete()
    row.delete()


def _queue(name, configuration, now):
    row, _ = OracleProbe.objects.select_for_update().get_or_create(
        profile=name, defaults={"configuration": configuration},
    )
    changed = row.configuration != configuration
    if not changed and _pending(row, now):
        return
    fields = ["configuration", "request_id", "requested_at", "claimed_at"]
    row.configuration = configuration
    row.request_id = uuid4()
    row.requested_at = now
    row.claimed_at = None
    if changed:
        row.checked_at = None
        row.succeeded = None
        row.error = ""
        fields.extend(("checked_at", "succeeded", "error"))
    row.save(update_fields=fields)


@transaction.atomic
def request_probe(name):
    profile = _load_profiles().get(name)
    if profile is None:
        raise OracleConfigurationError("Choose a configured Oracle connection.")
    _queue(name, _configuration_token(profile), timezone.now())


@transaction.atomic
def schedule_probes(now):
    """Continue checking active entries after their first explicit request."""
    profiles = _load_profiles()
    for row in OracleProbe.objects.filter(profile__in=profiles):
        token = _configuration_token(profiles[row.profile])
        if row.configuration == token and (
            (row.request_id and row.claimed_at is None) or _pending(row, now)
            or (row.checked_at and row.checked_at > now - CHECK_INTERVAL)
        ):
            continue
        _queue(row.profile, token, now)


@dataclass(frozen=True)
class ProbeTicket:
    name: str
    configuration: str
    request_id: UUID


@transaction.atomic
def claim_probe():
    row = OracleProbe.objects.filter(
        request_id__isnull=False, claimed_at__isnull=True,
    ).order_by("requested_at", "profile").first()
    if row is None:
        return None
    updated = OracleProbe.objects.filter(
        profile=row.profile, request_id=row.request_id, claimed_at__isnull=True,
    ).update(claimed_at=timezone.now())
    if updated:
        return ProbeTicket(row.profile, row.configuration, row.request_id)
    return None


def process_probe(ticket):
    query = OracleProbe.objects.filter(
        profile=ticket.name, configuration=ticket.configuration, request_id=ticket.request_id,
    )
    if not query.exists():
        return
    error = ""
    try:
        profile = _load_profiles().get(ticket.name)
        if profile is None or _configuration_token(profile) != ticket.configuration:
            query.update(request_id=None, claimed_at=None)
            return
        probe_oracle(profile)
    except (OracleConfigurationError, OracleOperationError) as failure:
        error = str(failure)[:300]
    except Exception as failure:
        log.warning("Oracle check failed for %s (%s)", ticket.name, type(failure).__name__)
        error = "The worker could not complete the Oracle connection check."
    query.update(
        checked_at=timezone.now(), succeeded=not error, error=error,
        request_id=None, claimed_at=None,
    )


def connection_states(profiles=None):
    if profiles is None:
        profiles = _load_profiles()
    rows = {row.profile: row for row in OracleProbe.objects.filter(profile__in=profiles)}
    now = timezone.now()
    results = {}
    for name, profile in profiles.items():
        row = rows.get(name)
        valid = row and row.configuration == _configuration_token(profile)
        status, checked_at, checking, error = "unknown", None, False, ""
        if valid:
            checking = bool(_pending(row, now))
            checked_at = row.checked_at
            if checked_at and checked_at >= now - LIVE_WINDOW:
                status = "live" if row.succeeded else "offline"
                error = row.error
            elif checking:
                status = "checking"
            elif checked_at or row.request_id:
                status = "stale"
        results[name] = {"status": status, "checked_at": checked_at, "checking": checking, "error": error}
    return results
