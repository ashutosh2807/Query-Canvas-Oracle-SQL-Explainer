"""Settings screens for Oracle profiles and worker-reported checks."""

import re

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from organization.access import can_manage, is_super_admin
from organization.models import Section

from .connection_models import OracleConnection
from .connection_service import (
    can_manage_connection, connection_delete_blocker, connection_states, delete_connection,
    eligible_test_profiles, request_probe, save_connection, target_is_pinned,
)
from .oracle import OracleConfigurationError, _load_profiles, _routine_name


_EASY_CONNECT = re.compile(
    r"(?:(?:tcp|tcps)://)?(?:[A-Za-z0-9][A-Za-z0-9.-]{0,252}|\[[0-9A-Fa-f:.]{2,45}\])"
    r":([0-9]{1,5})/[A-Za-z0-9][A-Za-z0-9_.$#-]{0,127}",
    re.ASCII,
)


class OracleConnectionForm(forms.Form):
    name = forms.RegexField(
        r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z", max_length=64, label="Profile name",
        help_text="A short name used by workflows and schedules.",
    )
    dsn = forms.CharField(
        max_length=350, label="Oracle address",
        widget=forms.TextInput(attrs={"placeholder": "db.example.internal:1521/REPORTS", "autocomplete": "off"}),
        help_text="Use host:port/service, or add tcps:// for TLS.",
    )
    username = forms.CharField(max_length=128, label="Oracle username", widget=forms.TextInput(attrs={"autocomplete": "off"}))
    password = forms.CharField(
        max_length=1024, strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    test_only = forms.BooleanField(required=False, label="Test environment only")
    test_profile = forms.ChoiceField(required=False, label="Test connection")
    routines = forms.CharField(
        max_length=8192, required=False, label="Approved Oracle routines",
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "REPORTS.AS_XLSX.EXPORT_BOOK"}),
        help_text="One schema-qualified procedure or function per line.",
    )

    def __init__(self, *args, existing=None, test_profiles=(), pinned=False, **kwargs):
        kwargs.setdefault("label_suffix", "")
        if existing:
            kwargs["initial"] = {
                "name": existing.name, "dsn": existing.dsn, "username": existing.username,
                "test_only": existing.test_only, "test_profile": existing.test_profile,
                "routines": "\n".join(existing.routines),
            }
        super().__init__(*args, **kwargs)
        self.fields["test_profile"].choices = [
            ("", "No test connection"),
            *((name, name) for name in sorted(test_profiles, key=str.casefold)
              if not existing or existing.name != name),
        ]
        if existing:
            self.fields["name"].disabled = True
            if pinned:
                for field in ("dsn", "username", "test_only"):
                    self.fields[field].disabled = True
            self.fields["password"].required = False
            self.fields["password"].help_text = "Leave blank to keep the current password."

    def clean_dsn(self):
        address = self.cleaned_data["dsn"]
        match = _EASY_CONNECT.fullmatch(address)
        if not match or not 1 <= int(match[1]) <= 65535:
            raise forms.ValidationError("Enter an Oracle address in host:port/service format.")
        return address

    def clean_username(self):
        username = self.cleaned_data["username"]
        if any(ord(character) < 32 for character in username):
            raise forms.ValidationError("Enter a valid Oracle username.")
        return username

    def clean_routines(self):
        try:
            return sorted({_routine_name(line.strip()) for line in self.cleaned_data["routines"].splitlines() if line.strip()})
        except OracleConfigurationError as error:
            raise forms.ValidationError(str(error)) from error

    def clean(self):
        data = super().clean()
        if data.get("test_only") and data.get("test_profile"):
            self.add_error("test_profile", "A test connection cannot link to another test connection.")
        return data


def _editable_connection(actor, name):
    row = get_object_or_404(OracleConnection, pk=name)
    if not can_manage_connection(actor, row):
        raise PermissionDenied("You can manage only your own saved Oracle connections.")
    return row


@sensitive_post_parameters("password")
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def connections(request):
    if not can_manage(request.user, Section.FLOW):
        raise PermissionDenied("Oracle connections require Flow Manager administrator access.")
    manages_all = is_super_admin(request.user)
    configuration_error = ""
    try:
        profiles = _load_profiles()
    except OracleConfigurationError as error:
        profiles, configuration_error = {}, str(error)
    form = None
    existing = None
    deleting = None
    delete_blocker = ""
    pinned = False
    action = request.POST.get("action") if request.method == "POST" else ""
    if action == "check":
        try:
            request_probe(request.POST.get("name", ""))
        except OracleConfigurationError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, "Connection check requested.")
        return redirect("organization:oracle")
    if action == "delete":
        row = _editable_connection(request.user, request.POST.get("name", ""))
        confirmation = reverse("organization:oracle", query={"delete": row.name}, fragment="connection-form")
        if request.POST.get("confirm") != "1":
            return redirect(confirmation)
        try:
            delete_connection(request.user, row.name)
        except OracleConfigurationError as error:
            messages.error(request, str(error))
            return redirect(confirmation)
        messages.success(request, "Oracle connection deleted.")
        return redirect("organization:oracle")
    if request.method == "POST" and action != "save":
        raise PermissionDenied("Choose an available Oracle connection action.")
    if action != "save" and request.GET.get("delete"):
        deleting = _editable_connection(request.user, request.GET["delete"])
        delete_blocker = connection_delete_blocker(deleting.name, profiles) if not configuration_error else configuration_error
    else:
        key = request.POST.get("existing") if action == "save" else request.GET.get("edit")
        if key:
            existing = _editable_connection(request.user, key)
            pinned = target_is_pinned(existing.name, profiles)
        test_profiles = eligible_test_profiles(request.user, profiles)
        if existing and existing.test_profile in profiles:
            test_profiles = {*test_profiles, existing.test_profile}
        form = OracleConnectionForm(
            request.POST if action == "save" else None, existing=existing, test_profiles=test_profiles, pinned=pinned,
        )
        if action == "save" and form.is_valid():
            try:
                save_connection(request.user, form.cleaned_data, existing=existing)
            except OracleConfigurationError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Oracle connection saved. The worker will verify it.")
                return redirect("organization:oracle")
    states = connection_states(profiles)
    owners = dict(OracleConnection.objects.values_list("name", "owner_id"))
    rows = [{
        "name": name, "managed": name in owners, "test_only": profile.test_only,
        "test_profile": profile.test_profile, "owned": owners.get(name) == request.user.pk,
        "can_edit": name in owners and (manages_all or owners[name] == request.user.pk), **states[name],
    } for name, profile in sorted(profiles.items())]
    response = render(request, "etl/oracle_connections.html", {
        "settings_tab": "oracle", "connection_form": form, "connections": rows,
        "editing": existing, "deleting": deleting, "delete_blocker": delete_blocker,
        "target_pinned": pinned, "configuration_error": configuration_error,
    })
    add_never_cache_headers(response)
    return response


@login_required
@require_safe
def connection_status(request):
    if not can_manage(request.user, Section.FLOW):
        raise PermissionDenied("Oracle connections require Flow Manager administrator access.")
    try:
        states = connection_states()
    except OracleConfigurationError:
        response = JsonResponse({"error": "The Oracle configuration is unavailable."}, status=503)
    else:
        response = JsonResponse({"connections": states, "timezone": settings.TIME_ZONE})
    add_never_cache_headers(response)
    return response
