from django import forms
from django.contrib import admin
from django.template.defaultfilters import filesizeformat

from .models import StorageQuota


class StorageQuotaForm(forms.ModelForm):
    class Meta:
        model = StorageQuota
        fields = ("owner", "limit_bytes")
        widgets = {"limit_bytes": forms.NumberInput(attrs={"data-quota-limit": "", "step": "1"})}
        help_texts = {
            "limit_bytes": "A limit below current usage blocks additional storage until space is freed or the limit is raised.",
        }

    class Media:
        css = {"all": ("drive-quota-admin.css",)}
        js = ("drive-quota-admin.js",)


@admin.register(StorageQuota)
class StorageQuotaAdmin(admin.ModelAdmin):
    form = StorageQuotaForm
    list_display = ("owner", "storage_used", "storage_limit")
    search_fields = ("owner__username",)
    autocomplete_fields = ("owner",)

    @admin.display(description="Storage used", ordering="used_bytes")
    def storage_used(self, obj):
        return filesizeformat(obj.used_bytes) if obj.pk else filesizeformat(0)

    @admin.display(description="Storage limit", ordering="limit_bytes")
    def storage_limit(self, obj):
        return filesizeformat(obj.limit_bytes)

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return ("owner", "storage_used") if obj else ("storage_used",)

    def save_model(self, request, obj, form, change):
        if change:
            obj.save(update_fields=("limit_bytes",))
        else:
            super().save_model(request, obj, form, change)
