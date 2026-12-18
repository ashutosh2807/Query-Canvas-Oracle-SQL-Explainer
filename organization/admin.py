from django.contrib import admin

from .access import is_super_admin
from .models import SectionAssignment


@admin.register(SectionAssignment)
class SectionAssignmentAdmin(admin.ModelAdmin):
    list_display = ("principal_name", "section", "role", "issued_by", "expires_at", "revoked_at")
    list_filter = ("section", "role")
    list_select_related = ("user", "group", "issued_by")

    def has_module_permission(self, request):
        return is_super_admin(request.user)

    def has_view_permission(self, request, obj=None):
        return is_super_admin(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
