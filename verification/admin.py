from urllib.parse import urlencode

from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from verification.models import AgreementCheck, CheckPoint, CitySetting, Clearance, Event, Gap, GapNote, Item, LevelChange, MonitoringLink, Responsible, Step
from utils.dated import DatedAdminMixin


class ReadOnly(admin.ModelAdmin):
    """History is read here, never edited."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CitySetting)
class CitySettingAdmin(admin.ModelAdmin):
    """What must be done before a bill is chosen on the Levels page, which keeps who changed it."""

    list_display = ("city", "is_on", "verify_from", "donor_rule", "monitoring_rule", "bill_needs_agreement", "updated_by", "updated_on")
    list_editable = ("is_on", "donor_rule")
    readonly_fields = ("monitoring_rule", "bill_needs_agreement", "updated_by", "updated_on")

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


class ResponsibleInline(admin.TabularInline):
    model = Responsible
    extra = 1
    raw_id_fields = ("user",)


@admin.register(Step)
class StepAdmin(DatedAdminMixin, admin.ModelAdmin):
    """Levels are built on the Levels page, which keeps the papers and their history in step. Here they are read, and
    people are named for the emails of one city."""

    list_display = ("kind", "order", "name", "group", "city", "due_days", "allow_exception", "needs_monitoring", "needs_agreement",
                    "is_active", "levels_page")
    list_filter = ("kind", "city", "is_active")
    readonly_fields = ("kind", "order", "name", "group", "city", "due_days", "allow_exception", "needs_monitoring", "needs_agreement",
                       "chosen", "is_active", "levels_page")
    exclude = ("people",)
    inlines = (ResponsibleInline,)

    def chosen(self, obj):
        return ", ".join(str(user) for user in obj.people.all()) or "Everyone in the team"
    chosen.short_description = "Who decides"

    def levels_page(self, obj):
        return format_html('<a href="{}?{}">Change on the Levels page</a>', reverse("verification:levels"),
                           urlencode({"kind": obj.kind, "city": obj.city_id or ""}))
    levels_page.short_description = "Change"

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LevelChange)
class LevelChangeAdmin(ReadOnly):
    list_display = ("created_on", "what", "kind", "city", "user")
    list_filter = ("kind", "city")


@admin.register(CheckPoint)
class CheckPointAdmin(DatedAdminMixin, admin.ModelAdmin):
    list_display = ("code", "kind", "text", "text_mr", "order", "is_active")
    list_filter = ("kind", "is_active")
    list_editable = ("order", "is_active")


class EventInline(admin.TabularInline):
    model = Event
    extra = 0
    can_delete = False
    fields = ("created_on", "kind", "step_name", "user", "category", "comment")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Item)
class ItemAdmin(ReadOnly):
    list_display = ("label", "kind", "slum", "household_number", "phase", "status", "step_order", "exception", "first_seen")
    list_filter = ("kind", "status", "exception", "city")
    search_fields = ("label", "household_number", "record_uuid", "household_uuid")
    inlines = (EventInline,)


@admin.register(Event)
class EventAdmin(ReadOnly):
    list_display = ("created_on", "kind", "item", "step_name", "user", "category")
    list_filter = ("kind",)
    date_hierarchy = "created_on"


@admin.register(Gap)
class GapAdmin(ReadOnly):
    list_display = ("kind", "slum", "household_number", "phase", "first_seen", "closed_on", "closed_as", "reminder_count")
    list_filter = ("kind", "closed_as", "city")


@admin.register(GapNote)
class GapNoteAdmin(ReadOnly):
    list_display = ("created_on", "gap", "user", "text")
    date_hierarchy = "created_on"


@admin.register(Clearance)
class ClearanceAdmin(ReadOnly):
    list_display = ("created_on", "slum", "household_number", "sponsor_project", "user", "rule", "ready")
    list_filter = ("rule", "ready")


@admin.register(MonitoringLink)
class MonitoringLinkAdmin(ReadOnly):
    list_display = ("household_number", "slum", "visit_uuid", "phases", "user", "created_on", "removed_on")
    list_filter = ("city",)


@admin.register(AgreementCheck)
class AgreementCheckAdmin(ReadOnly):
    list_display = ("item", "state", "days", "lifted_until", "asked_on", "sent_on", "error")
    list_filter = ("state",)
