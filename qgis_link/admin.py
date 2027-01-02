"""Lists to read in the admin. Changes are made on the control page; here too a laptop can be decided on and map making switched on or off."""

from django.contrib import admin, messages
from django.utils import timezone

from qgis_link import access, laptops, views_sharing
from qgis_link.models import Activity, DayLift, Download, Laptop, PluginRelease, Profile, SignIn


class ReadOnly(admin.ModelAdmin):
    """Read here, never edited. Deleting a person or a slum in the admin must still take their lines along."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return access.can_manage(request.user)

    def get_readonly_fields(self, request, obj=None):
        return self.fields

    def has_delete_permission(self, request, obj=None):
        match = getattr(request, "resolver_match", None)
        name = (match.url_name if match else None) or ""
        return name.endswith(("_delete", "_changelist")) and not name.startswith("qgis_link_")


@admin.register(Profile)
class ProfileAdmin(ReadOnly):
    list_display = ("name", "may_make_maps", "may_get_latest", "changed_on")
    fields = ("name", "users", "groups", "columns", "personal", "may_make_maps", "may_get_latest",
              "latest_gap_minutes", "latest_daily_limit", "changed_on")
    actions = ("maps_on", "maps_off")

    def has_manage_permission(self, request):
        return access.can_manage(request.user)

    def switch(self, request, queryset, on):
        for profile in queryset:
            if views_sharing.may_edit(request.user, profile):
                views_sharing.switch_maps(profile, on, request.user)
            else:
                self.message_user(request, "{} shares personal details, so only an administrator can change it.".format(profile.name), messages.WARNING)
        self.message_user(request, "Done. The list shows who may make maps. Laptops follow at their next check, within an hour.", messages.SUCCESS)

    def maps_on(self, request, queryset):
        self.switch(request, queryset, True)

    def maps_off(self, request, queryset):
        self.switch(request, queryset, False)

    maps_on.short_description = "Turn factsheet and city maps on"
    maps_off.short_description = "Turn factsheet and city maps off"
    maps_on.allowed_permissions = maps_off.allowed_permissions = ("manage",)


@admin.register(Laptop)
class LaptopAdmin(ReadOnly):
    list_display = ("name", "user", "state", "asked_on", "asked_from", "decided_by", "decided_on")
    list_filter = ("state",)
    list_select_related = ("user", "decided_by")
    search_fields = ("name", "user__username")
    fields = list_display
    actions = ("approve", "approve_and_keep", "refuse")

    def has_manage_permission(self, request):
        return access.can_manage(request.user)

    def approve(self, request, queryset, keep_others=False):
        now = timezone.now()
        for laptop in queryset:
            laptops.approve(laptop, request.user, now, keep_others=keep_others)
        self.message_user(request, "Approved.", messages.SUCCESS)

    def approve_and_keep(self, request, queryset):
        self.approve(request, queryset, keep_others=True)

    def refuse(self, request, queryset):
        now = timezone.now()
        for laptop in queryset:
            laptops.refuse(laptop, request.user, now)
        self.message_user(request, "Refused.", messages.SUCCESS)

    approve.short_description = "Approve, and end the person's other laptop"
    approve_and_keep.short_description = "Approve, and keep the person's other laptop"
    refuse.short_description = "Refuse"
    approve.allowed_permissions = approve_and_keep.allowed_permissions = refuse.allowed_permissions = ("manage",)


@admin.register(SignIn)
class SignInAdmin(ReadOnly):
    list_display = ("user", "laptop", "plugin_version", "created_on", "last_used_on", "expires_on", "ended_on", "ended_by")
    list_select_related = ("user", "laptop", "ended_by")
    search_fields = ("user__username", "laptop__name")
    fields = list_display


@admin.register(Download)
class DownloadAdmin(ReadOnly):
    list_display = ("person", "slum_name", "kind", "rows", "has_personal", "created_on")
    list_filter = ("kind", "has_personal")
    list_select_related = ("sign_in__user",)
    search_fields = ("sign_in__user__username", "slum_name")
    fields = list_display + ("groups",)

    def person(self, download):
        return download.sign_in.user


@admin.register(DayLift)
class DayLiftAdmin(ReadOnly):
    list_display = fields = ("user", "day", "lifted_by")
    list_select_related = ("user", "lifted_by")


@admin.register(PluginRelease)
class PluginReleaseAdmin(ReadOnly):
    list_display = ("version", "stage", "min_version", "size", "created_on")
    list_filter = ("stage",)
    fields = list_display + ("message", "sha256", "pilot_users")


@admin.register(Activity)
class ActivityAdmin(ReadOnly):
    list_display = ("happened_on", "username", "laptop_name", "kind", "source")
    list_filter = ("kind", "source")
    search_fields = ("username", "laptop_name")
    fields = ("happened_on", "received_on", "username", "laptop_name", "kind", "slum", "city", "detail", "source")
