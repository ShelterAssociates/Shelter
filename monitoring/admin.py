from django.contrib import admin

from monitoring.models import CycleMail, Entry, Holiday, TeamCity
from monitoring.permissions import is_data
from utils.dated import DatedAdminMixin


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Holiday)
class HolidayAdmin(DatedAdminMixin, admin.ModelAdmin):
    list_display = ("date", "note")
    ordering = ("date",)


@admin.register(Entry)
class EntryAdmin(ReadOnly):
    list_display = ("house_number", "phase", "slum", "given", "cycle_start", "state", "challan_state", "changed", "is_current")
    list_filter = ("city", "state", "is_current", "changed")
    search_fields = ("house_number", "household_uuid")


@admin.register(CycleMail)
class CycleMailAdmin(ReadOnly):
    list_display = ("city", "cycle_start", "kind", "run_day", "houses", "sent_on")
    list_filter = ("city", "kind")


@admin.register(TeamCity)
class TeamCityAdmin(DatedAdminMixin, admin.ModelAdmin):
    """Which cities each team leader sees on the Monitoring page; the data team keeps it."""

    list_display = ("user", "city")
    list_filter = ("city",)
    search_fields = ("user__username", "user__first_name", "user__last_name", "city__name__city_name")
    list_select_related = ("user", "city__name")

    def has_module_permission(self, request):
        return is_data(request.user)

    def has_view_permission(self, request, obj=None):
        return is_data(request.user)

    has_add_permission = has_change_permission = has_delete_permission = has_view_permission
