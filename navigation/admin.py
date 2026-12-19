from django.contrib import admin
from django.utils.html import format_html

from navigation.models import MenuItem


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = ("preview", "shown_name", "key", "section", "position", "placement", "badge", "updated_by", "updated_on")
    list_editable = ("section", "position", "placement", "badge")
    list_display_links = ("shown_name",)
    list_filter = ("placement", "section", "badge")
    fields = ("key", "name", "badge", "badge_text", "placement", "section", "position", "icon", "updated_by", "updated_on")
    readonly_fields = ("key", "updated_by", "updated_on")

    def preview(self, obj):
        return format_html('<svg class="side-icon" aria-hidden="true" style="color:#3d6a96"><use href="#icon-{}"></use></svg>', obj.icon)
    preview.short_description = "Icon"

    def shown_name(self, obj):
        return obj.shown_name()
    shown_name.short_description = "Name"

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
