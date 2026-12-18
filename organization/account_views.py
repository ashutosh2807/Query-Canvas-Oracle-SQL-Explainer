from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from .access import is_super_admin
from .forms import GroupNameForm, GroupMemberForm


def require_super_admin(request):
    if not is_super_admin(request.user):
        raise PermissionDenied("Super-admin access is required to manage accounts and groups.")


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def accounts(request):
    require_super_admin(request)
    model = get_user_model()
    create_group = GroupNameForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and create_group.is_valid():
        name = create_group.cleaned_data["name"]
        group, created = Group.objects.get_or_create(name=name)
        if created:
            messages.success(request, f"Group “{group.name}” created.")
            return redirect("organization:group", group_id=group.pk)
        create_group.add_error("name", "A group with that name already exists.")

    owners = model.objects.order_by(model.USERNAME_FIELD, "pk")
    query = request.GET.get("q", "").strip()[:150]
    if query:
        owners = owners.filter(**{f"{model.USERNAME_FIELD}__icontains": query})
    return render(request, "organization/accounts.html", {
        "settings_tab": "accounts",
        "account_query": query,
        "account_page": Paginator(owners, 25).get_page(request.GET.get("page")),
        "group_page": Paginator(Group.objects.order_by("name", "pk"), 25).get_page(request.GET.get("groups")),
        "create_group": create_group,
    })


@login_required
@require_POST
def account_state(request, account_id):
    require_super_admin(request)
    owner = get_object_or_404(get_user_model(), pk=account_id)
    enable = request.POST.get("enable")
    if enable not in {"0", "1"}:
        return HttpResponseBadRequest("Choose whether to enable or disable the account.")
    updated = get_user_model().objects.filter(pk=owner.pk, is_superuser=False).update(is_active=enable == "1")
    if not updated:
        raise PermissionDenied("Super-admin accounts are protected.")
    state = "enabled" if enable == "1" else "disabled"
    messages.success(request, f"{owner.get_username()} was {state}.")
    return redirect("organization:accounts")


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def group(request, group_id):
    require_super_admin(request)
    managed_group = get_object_or_404(Group, pk=group_id)
    model = get_user_model()
    member_form = GroupMemberForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add":
            member_form = GroupMemberForm(request.POST)
            if member_form.is_valid():
                username = member_form.cleaned_data["username"]
                owner = model.objects.filter(**{model.USERNAME_FIELD: username}).first()
                if owner is None:
                    member_form.add_error("username", "No account has that username.")
                else:
                    managed_group.user_set.add(owner)
                    messages.success(request, f"{owner.get_username()} added to the group.")
                    return redirect("organization:group", group_id=managed_group.pk)
        elif action == "remove":
            account_id = request.POST.get("account", "")
            if len(account_id) > 19 or not account_id.isdecimal():
                return HttpResponseBadRequest("Choose an account in this group.")
            owner = get_object_or_404(managed_group.user_set, pk=account_id)
            managed_group.user_set.remove(owner)
            messages.success(request, f"{owner.get_username()} removed from the group.")
            return redirect("organization:group", group_id=managed_group.pk)
        elif action == "delete":
            if request.POST.get("confirm") == "on":
                managed_group.delete()
                messages.success(request, "Group deleted.")
                return redirect("organization:accounts")
            messages.error(request, "Confirm group deletion to continue.")
        else:
            return HttpResponseBadRequest("Choose a group management action.")

    members = managed_group.user_set.order_by(model.USERNAME_FIELD, "pk")
    return render(request, "organization/group.html", {
        "settings_tab": "accounts",
        "managed_group": managed_group,
        "member_page": Paginator(members, 25).get_page(request.GET.get("page")),
        "member_form": member_form,
    })
