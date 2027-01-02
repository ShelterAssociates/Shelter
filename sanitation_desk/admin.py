"""The change log in Django admin: look, never touch."""

from django.contrib import admin

from sanitation_desk.models import ChangeSet, FieldChange, FormRuleSnapshot, HouseholdNote, RecordChange, ShiftedChallan


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(ChangeSet)
class ChangeSetAdmin(ReadOnlyAdmin):
    list_display = ("id", "created_on", "user", "source", "slum", "status", "record_count", "dry_run")
    list_filter = ("status", "source", "dry_run")
    search_fields = ("reason", "summary")


@admin.register(RecordChange)
class RecordChangeAdmin(ReadOnlyAdmin):
    list_display = ("id", "change_set", "label", "status", "record_uuid")
    list_filter = ("status", "kind")
    search_fields = ("record_uuid", "label", "household_numbers", "household_uuids")


@admin.register(FieldChange)
class FieldChangeAdmin(ReadOnlyAdmin):
    list_display = ("id", "record_change", "concept_name", "action", "automatic")


@admin.register(HouseholdNote)
class HouseholdNoteAdmin(ReadOnlyAdmin):
    list_display = ("created_on", "household_number", "slum", "author", "status")


@admin.register(ShiftedChallan)
class ShiftedChallanAdmin(ReadOnlyAdmin):
    list_display = ("slum", "challan_number", "phase", "giver_number", "shifted_on", "without_doubt", "listed_on")
    list_filter = ("phase", "without_doubt")
    search_fields = ("challan_uuid", "giver_uuid")


@admin.register(FormRuleSnapshot)
class FormRuleSnapshotAdmin(ReadOnlyAdmin):
    list_display = ("form_name", "label", "place", "first_seen", "last_seen")
    list_filter = ("form_name",)
