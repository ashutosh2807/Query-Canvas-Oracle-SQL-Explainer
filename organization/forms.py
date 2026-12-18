from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from .access import is_super_admin
from .models import MAX_AUTOSAVE_DELAY, MIN_AUTOSAVE_DELAY, AutosaveMode, Role, Section


class QuotaLimitForm(forms.Form):
    limit_bytes = forms.IntegerField(
        label="Exact limit in bytes",
        min_value=0,
        max_value=2 ** 63 - 1,
        help_text="A limit below current usage blocks additional storage until space is freed or the limit is raised.",
        widget=forms.NumberInput(attrs={"data-quota-limit": "", "step": "1"}),
    )


class EditorPreferencesForm(forms.Form):
    mode = forms.ChoiceField(label="Auto Save", choices=AutosaveMode.choices)
    delay_ms = forms.IntegerField(
        label="Auto Save delay (ms)",
        min_value=MIN_AUTOSAVE_DELAY,
        max_value=MAX_AUTOSAVE_DELAY,
        help_text="Used in After delay mode. 1,000 ms is 1 second.",
        widget=forms.NumberInput(attrs={"step": "1"}),
    )


class GroupNameForm(forms.Form):
    name = forms.CharField(label="Group name", max_length=150)


class GroupMemberForm(forms.Form):
    username = forms.CharField(label="Username", max_length=150)


class WorkspaceAssignmentForm(forms.Form):
    member = forms.CharField(label="User’s username", max_length=150)
    supervisor = forms.CharField(label="Supervisor’s username", max_length=150)

    def __init__(self, *args, removing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.removing = removing
        if removing:
            del self.fields["supervisor"]

    def clean(self):
        cleaned = super().clean()
        account = get_user_model()
        for field in self.fields:
            name = cleaned.get(field)
            if not name:
                continue
            users = account.objects.all()
            if not self.removing:
                users = users.filter(is_active=True)
            user = users.filter(**{account.USERNAME_FIELD: name}).first()
            if user is None:
                self.add_error(field, "No account matches this username." if self.removing
                               else "No active account matches this username.")
            else:
                cleaned[field] = user
        return cleaned


class AssignmentForm(forms.Form):
    section = forms.ChoiceField(label="Section")
    role = forms.ChoiceField(label="Role")
    principal_type = forms.ChoiceField(
        label="Assign to", choices=(("user", "User account"), ("group", "Django group")),
    )
    principal = forms.CharField(label="Username or group name", max_length=150)
    expires_at = forms.DateTimeField(
        label="Expires", required=False,
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
        input_formats=["%Y-%m-%dT%H:%M"],
    )

    def __init__(self, issuer, sections, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["section"].choices = [(key, label) for key, label in Section.choices if key in sections]
        allowed_roles = [Role.MEMBER]
        if Section.BI in sections:
            allowed_roles.append(Role.STEWARD)
        if is_super_admin(issuer):
            allowed_roles.append(Role.ADMIN)
        else:
            self.fields["principal_type"].choices = [("user", "User account")]
            self.fields["principal"].label = "Username"
        self.fields["role"].choices = [(value, label) for value, label in Role.choices if value in allowed_roles]
        self.fields["principal"].widget.attrs["autocomplete"] = "off"

    def clean(self):
        cleaned = super().clean()
        value = cleaned.get("principal")
        principal_type = cleaned.get("principal_type")
        if not value or not principal_type:
            return cleaned
        if principal_type == "group":
            cleaned["group"] = Group.objects.filter(name=value).first()
            if not cleaned["group"]:
                self.add_error("principal", "No group has that name.")
        else:
            account_model = get_user_model()
            cleaned["user"] = account_model.objects.filter(
                **{account_model.USERNAME_FIELD: value, "is_active": True},
            ).first()
            if not cleaned["user"]:
                self.add_error("principal", "No active account has that username.")
        return cleaned
