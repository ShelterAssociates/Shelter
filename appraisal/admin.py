"""Who has access to the staff appraisal. Only those with full access see this page and give or take it; a super user
without it sees nothing. Nothing else of the appraisal is in admin."""

from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction

from appraisal import constants as c
from appraisal.access import Viewer
from appraisal.models import Access
from appraisal.services.audit import note


def runs(request):
    return request.user.is_active and Viewer(None, user=request.user).office


def is_last(row):
    """Without this one nobody could give access any more."""
    others = Access.objects.filter(level=c.FULL, user__is_active=True, user__is_staff=True).exclude(pk=row.pk)
    return row.level == c.FULL and not others.exists()


@admin.register(Access)
class AccessAdmin(admin.ModelAdmin):
    list_display = ("user", "level", "given_by", "given_at")
    fields = ("user", "level")

    def has_module_permission(self, request):
        return runs(request)

    def has_view_permission(self, request, obj=None):
        return runs(request)

    def has_add_permission(self, request):
        return runs(request)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return runs(request) and not (obj and is_last(obj))

    def get_actions(self, request):
        return {}

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "user":
            kwargs["queryset"] = User.objects.filter(is_active=True, appraisal_access__isnull=True).order_by("username")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        obj.given_by = request.user.get_username()
        super().save_model(request, obj, form, change)
        note(obj.given_by, "access given", login=obj.user.get_username(), level=obj.level)

    @transaction.atomic
    def delete_model(self, request, obj):
        list(Access.objects.select_for_update())
        if is_last(obj):
            raise PermissionDenied
        note(request.user.get_username(), "access taken", login=obj.user.get_username(), level=obj.level)
        super().delete_model(request, obj)
