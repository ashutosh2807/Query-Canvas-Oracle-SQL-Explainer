"""Views for the QueryCanvas SQL workbench."""

import hashlib
import json
import logging
from uuid import UUID

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout, password_validation
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UsernameField
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST, require_http_methods

from etl.oracle import OracleConfigurationError, OracleOperationError, oracle_profiles
from oracle_catalog import load_oracle_schema
from organization.access import can_manage
from organization.models import Section
from sql_analyzer import SUPPORTED_DIALECTS, analyze_sql as build_sql_graph


User = get_user_model()
log = logging.getLogger(__name__)


class RegistrationForm(forms.Form):
    username = UsernameField(
        max_length=User._meta.get_field("username").max_length,
        validators=[UnicodeUsernameValidator()],
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )
    password = forms.CharField(
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_username(self):
        username = self.cleaned_data["username"]
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("Username already exists.")
        return username

    def clean_password(self):
        password = self.cleaned_data["password"]
        password_validation.validate_password(
            password, user=User(username=self.cleaned_data.get("username", ""))
        )
        return password


def home(request):
    return render(request, "index.html")


@require_http_methods(["GET", "HEAD", "POST"])
def register_view(request):
    form = RegistrationForm(request.POST if request.method == "POST" else None, auto_id="%s")
    if form.is_valid():
        try:
            with transaction.atomic():
                User.objects.create_user(**form.cleaned_data)
        except IntegrityError:
            # Another registration may have claimed the same username since validation.
            if not User.objects.filter(username=form.cleaned_data["username"]).exists():
                raise
            form.add_error("username", "Username already exists.")
        else:
            messages.success(request, "Account created successfully. Please sign in.")
            return redirect("login")
    return render(request, "register.html", {"form": form})


@require_http_methods(["GET", "HEAD", "POST"])
def login_view(request):
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if not url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
        next_url = ""
    form = AuthenticationForm(
        request, data=request.POST if request.method == "POST" else None, auto_id="%s"
    )
    if form.is_valid():
        login(request, form.get_user())
        messages.success(request, "Signed in successfully.")
        return redirect(next_url or "dashboard")
    return render(request, "login.html", {"form": form, "next_url": next_url})


@require_POST
@login_required
def logout_view(request):
    logout(request)
    messages.success(request, "Signed out successfully.")
    return redirect("home")


def dashboard(request):
    if request.GET.get("file") and not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    return render(
        request,
        "dashboard.html",
        {
            "query_library_key": _board_key(request, "query-library"),
            "oracle_profiles": _analysis_oracle_profiles(request.user),
        },
    )


def workflow_preview(request):
    from organization.access import can_access
    from organization.models import Section

    if can_access(request.user, Section.FLOW):
        return redirect("flow_manager")
    return render(request, "workflow_preview.html", {"phase": 2})


def bi_reports_preview(request):
    return render(request, "bi_reports_preview.html", {"phase": 3})


def _section_workspace(request, section):
    from organization.access import can_access, can_manage

    if not can_access(request.user, section):
        raise PermissionDenied("You do not have access to this section.")
    return render(request, "section_workspace.html", {
        "section": section,
        "section_manager": can_manage(request.user, section),
    })


@login_required
def business_intelligence(request):
    return _section_workspace(request, "bi")


def manual_diagram(request):
    drive_file = request.GET.get("file", "")
    if drive_file and not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    return render(
        request,
        "sql_report.html",
        {
            "result": {"analysis": None, "error": ""},
            "sql_query": "",
            "dialect": "Manual",
            "error": "",
            "is_manual": True,
            "board_key": _board_key(request, "manual"),
            "drive_file": drive_file,
        },
    )


def _board_key(request, value, *, scope=""):
    """Keep browser saves isolated by user and workspace or source query."""
    username = request.user.username if request.user.is_authenticated else None
    raw_key = f"{(username or 'guest').casefold()}\0{value}"
    if scope:
        raw_key = f"{scope}\0{raw_key}"
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:20]
    return digest if username else f"guest-{digest}"


def _analyzed_sql_source(request):
    from drive.models import Kind
    from drive.policy import DrivePolicy

    if not request.user.is_authenticated:
        return "", ""
    try:
        file_id = UUID(request.POST.get("drive_sql_file", ""))
    except ValueError:
        return "", ""
    policy = DrivePolicy(request.user)
    file = policy.get_entry(file_id)
    if file is None or file.kind != Kind.SQL or "view" not in policy.permissions(file):
        return "", ""
    version = request.POST.get("drive_sql_version", "")
    try:
        timestamp = parse_datetime(version) if len(version) <= 40 else None
    except ValueError:
        timestamp = None
    return str(file.id), version if timestamp is not None and timestamp.tzinfo else ""


def _analysis_oracle_profiles(user):
    # Oracle profiles use shared service credentials. Use the same permission
    # as the existing Flow Manager column lookup.
    if not user.is_authenticated or not can_manage(user, Section.FLOW):
        return ()
    try:
        return tuple(sorted(oracle_profiles(), key=str.casefold))
    except OracleConfigurationError:
        return ()


def analyze_sql(request):
    if request.method != "POST":
        return redirect("dashboard")

    sql_query = request.POST.get("sql", "").strip()
    dialect = request.POST.get("dialect", "oracle").lower()
    if dialect not in SUPPORTED_DIALECTS:
        dialect = "oracle"
    drive_sql_file, drive_sql_version = _analyzed_sql_source(request)
    # Keep the historical storage key for the default Oracle workspace.
    board_scope = f"sql:{dialect}" if dialect != "oracle" else ""
    profiles = _analysis_oracle_profiles(request.user)
    requested_profile = request.POST.get("oracle_metadata_profile", "") if dialect == "oracle" else ""
    selected_profile = requested_profile if requested_profile in profiles else ""
    snapshot = {}

    def lookup_schema(references):
        nonlocal snapshot
        try:
            snapshot, _ = load_oracle_schema(selected_profile, references)
        except (OracleConfigurationError, OracleOperationError) as error:
            log.warning("Oracle metadata lookup for profile %s failed. %s", selected_profile, error)
        return snapshot

    try:
        graph = build_sql_graph(sql_query, dialect, oracle_schema_lookup=lookup_schema if selected_profile else None)
        message = ""
    except Exception as exc:
        graph = None
        message = str(exc)

    if graph and graph.get("oracle_metadata", {}).get("resolved"):
        # A saved layout belongs to a specific catalog snapshot. If the
        # columns change, stale browser edits must not mask the new graph.
        schema_version = json.dumps([[*key, columns] for key, columns in snapshot.items()])
        board_scope = f"sql:oracle:catalog:{selected_profile}:{schema_version}"

    return render(
        request,
        "sql_report.html",
        {
            "result": {"analysis": graph, "error": message},
            "sql_query": sql_query,
            "dialect": dialect,
            "error": message,
            "is_manual": False,
            "board_key": _board_key(request, sql_query, scope=board_scope),
            "drive_sql_file": drive_sql_file,
            "drive_sql_version": drive_sql_version,
            "oracle_profiles": profiles,
            "oracle_metadata_profile": selected_profile,
        },
    )
