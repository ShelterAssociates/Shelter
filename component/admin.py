import io
import logging

from django import forms
from django.contrib import admin, messages
from django.core.files.base import ContentFile
from django.utils.html import format_html

# from django.contrib.gis import admin
from .models import *
from django.contrib import admin

from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User
from appraisal.login_guard import GuardedLogins
from utils.dated import DatedAdminMixin
from utils.validators import PlainTextAdminMixin
from utils.uploads import file_extension, inspect_photo, validate_spreadsheet
from . import heat_map
from django.contrib.gis.db import models as gis_models
from django.contrib.gis.forms.widgets import OpenLayersWidget

logger = logging.getLogger(__name__)


class CspMapWidget(OpenLayersWidget):
    """Django's map widget without inline script, so it works under the Content-Security-Policy."""

    template_name = "component/openlayers.html"

    class Media:
        js = ("js/openlayers_widget.js",)


class SectionListFilter(admin.SimpleListFilter):
    """
    Section level filter
    """

    title = "Section"
    parameter_name = "section"

    def lookups(self, request, model_admin):
        """
        Creating list filter lookup
        """
        obj_section = Section.objects.all().order_by("name")
        obj_section = obj_section.values_list("name", "name")
        return tuple(obj_section)

    def queryset(self, request, queryset):
        """
        Filter data as per list filter selected.
        """
        cust_filter = {}
        if self.value():
            cust_filter = {"section__name": self.value()}
        return queryset.filter(**cust_filter)


class MetadataInline(PlainTextAdminMixin, admin.TabularInline):
    """Inline to add metadata while adding sections"""

    model = Metadata
    fk_name = "section"
    min_num = 1
    extra = 0
    can_delete = False


class SectionAdmin(DatedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):
    inlines = [MetadataInline]
    search_fields = ["name"]


admin.site.register(Section, SectionAdmin)


class MetadataAdmin(DatedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):
    list_display = ("name", "section_name", "type", "visible", "show_metric", "show_zoom_list")
    search_fields = ["name"]
    ordering = ["name", "section__name", "type", "visible"]
    list_filter = [SectionListFilter]

    def section_name(self, obj):
        return obj.section.name


admin.site.register(Metadata, MetadataAdmin)


class ComponentTypeFilter(admin.SimpleListFilter):
    """
    City level filter
    """

    title = "Type"
    parameter_name = "types"

    def lookups(self, request, model_admin):
        """
        Creating list filter lookup
        """
        obj_meta = Metadata.objects.filter(type__in=["C"]).order_by("name")
        obj_meta = obj_meta.values_list("name", "name")
        return tuple(obj_meta)

    def queryset(self, request, queryset):
        """
        Filter data as per list filter selected.
        """
        cust_filter = {}
        if self.value():
            cust_filter = {"metadata__name__in": [self.value()]}
        return queryset.filter(**cust_filter)


class LevelListFilter(admin.SimpleListFilter):
    """
    Custom filter for loading slum / city level data accordingly.
    """

    title = "Level filter"
    parameter_name = "level"

    def lookups(self, request, model_admin):
        return (("City", "City level"), ("Slum", "Slum level"))

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(content_type__model=self.value().lower())


class ComponentAdmin(DatedAdminMixin, admin.ModelAdmin):
    formfield_overrides = {gis_models.GeometryField: {"widget": CspMapWidget}}
    list_display = ("name", "content_type", "component_name", "number", "shape_type")
    search_fields = [
        "component_city__name__city_name",
        "component_slum__name",
        "metadata__name",
        "housenumber",
    ]
    # Above/below contains couple of generic foreign keys component_city and component_slum
    ordering = ["metadata__name", "housenumber"]
    list_filter = [LevelListFilter, ComponentTypeFilter]

    def number(self, obj):
        return obj.housenumber

    def name(self, obj):
        return obj.content_type.model_class().objects.get(id=obj.object_id).name

    def component_name(self, obj):
        return obj.metadata.name

    def shape_type(self, obj):
        return obj.shape.geom_type

    name.admin_order_field = "component_slum__name"
    component_name.admin_order_field = "metadata__name"


admin.site.register(Component, ComponentAdmin)


try:
    from admin_view_permission.admin import UserAdmin as AVPUserAdmin

    BaseUserAdmin = AVPUserAdmin
except ImportError:
    BaseUserAdmin = UserAdmin


class PatchedUserAdmin(GuardedLogins, BaseUserAdmin):
    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)

        # Fix groups (avoids ON CONFLICT)
        if "groups" in form.cleaned_data:
            groups = form.cleaned_data["groups"]
            form.instance.groups.clear()
            for g in groups:
                form.instance.groups.add(g)

        # Fix user_permissions too (same issue possible)
        if "user_permissions" in form.cleaned_data:
            perms = form.cleaned_data["user_permissions"]
            form.instance.user_permissions.clear()
            for p in perms:
                form.instance.user_permissions.add(p)


# Re-register User with patched admin
admin.site.unregister(User)
admin.site.register(User, PatchedUserAdmin)


class SubjectStructureMappingAdmin(admin.ModelAdmin):
    """Read-mostly: rows are written by the Avni mobile app, not by hand."""

    list_display = ("subject_uuid", "slum", "structure_id", "component", "updated_at")
    list_filter = ("slum",)
    search_fields = ("subject_uuid", "structure_id", "slum__name")
    raw_id_fields = ("slum", "component")
    readonly_fields = ("created_at", "updated_at")


admin.site.register(SubjectStructureMapping, SubjectStructureMappingAdmin)


class ComponentChangeAdmin(admin.ModelAdmin):
    """Read-only history of KML uploads, deletes and metric changes."""

    list_display = ("created_on", "kind", "component_name", "slum", "city", "changed_by")
    list_filter = ("kind",)
    search_fields = ("component_name", "slum__name", "changed_by__username", "reason")
    date_hierarchy = "created_on"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(ComponentChange, ComponentChangeAdmin)


class AreaSummarySettingAdmin(admin.ModelAdmin):
    list_display = ("city", "city_level", "admin_ward_level", "electoral_ward_level", "survey_in_progress", "updated_at")
    list_editable = ("city_level", "admin_ward_level", "electoral_ward_level", "survey_in_progress")
    actions = ["refresh_now"]

    def refresh_now(self, request, queryset):
        """Rebuild every slum's figures for the chosen cities in the background, so the map shows fresh numbers."""
        from .area_summary import public_slums, refresh_in_background

        slum_ids = list(public_slums(electoral_ward__administrative_ward__city__in=[s.city_id for s in queryset]).values_list("id", flat=True))
        refresh_in_background(slum_ids)
        messages.info(request, "Refreshing {} slums now; the summary shows the new figures in about {} seconds.".format(
            len(slum_ids), max(5, len(slum_ids) // 2)))

    refresh_now.short_description = "Refresh summary figures now"


admin.site.register(AreaSummarySetting, AreaSummarySettingAdmin)


class HeatMapLayerForm(forms.ModelForm):
    class Meta:
        model = HeatMapLayer
        fields = "__all__"

    def clean_source_image(self):
        upload = self.cleaned_data.get("source_image")
        if upload and hasattr(upload, "content_type"):
            inspect_photo(upload)
        return upload

    def clean_points_image(self):
        upload = self.cleaned_data.get("points_image")
        if upload and hasattr(upload, "content_type"):
            inspect_photo(upload)
        return upload

    def clean_points_file(self):
        upload = self.cleaned_data.get("points_file")
        if upload and hasattr(upload, "content_type"):
            validate_spreadsheet(upload)
            if file_extension(upload.name) != "xlsx":
                raise forms.ValidationError("Save the points sheet as .xlsx.")
            try:
                heat_map.read_points(upload)
            except heat_map.HeatMapError as exc:
                raise forms.ValidationError(str(exc))
            except Exception:
                raise forms.ValidationError("The points sheet could not be read.")
        return upload


class HeatMapClassInline(admin.TabularInline):
    model = HeatMapClass
    extra = 0
    fields = ("order", "swatch", "colour", "low", "high")
    readonly_fields = ("swatch",)

    def swatch(self, obj):
        if not obj or not obj.colour:
            return ""
        return format_html('<span style="display:inline-block;width:28px;height:16px;background:{};border:1px solid #999"></span>', obj.colour)


class HeatMapLayerAdmin(admin.ModelAdmin):
    form = HeatMapLayerForm
    inlines = [HeatMapClassInline]
    list_display = ("title", "city", "taken_on", "published", "status", "updated_at")
    list_filter = ("city", "published")
    readonly_fields = ("status", "preview", "pinned_at", "fit_error")
    fieldsets = (
        (None, {"fields": ("city", "title", "taken_on", "unit", "source", "published", "status")}),
        ("Files", {"fields": ("source_image", "points_image", "points_file"),
                   "description": "Saving pins the image again. The class colours are read from the image the first "
                                  "time. Type each class's value range below; the layer is shown on the map only once "
                                  "every class has one."}),
        ("Result", {"fields": ("preview", "pinned_at", "fit_error")}),
    )

    def status(self, obj):
        if not obj or not obj.pk:
            return "Not saved yet"
        if not obj.image:
            return "Not pinned: check the files and save again"
        if not obj.has_ranges():
            return "Pinned; not shown on the map until every class has its value range"
        return "Published" if obj.published else "Ready, not published"

    def preview(self, obj):
        if not obj or not obj.image:
            return "-"
        return format_html('<img src="{}" alt="" style="max-width:520px;background:#e9edf0;image-rendering:pixelated">', obj.image.url)

    def pinned_at(self, obj):
        bounds = obj.bounds() if obj else None
        if not bounds:
            return "-"
        return "West {:.5f}, South {:.5f}, East {:.5f}, North {:.5f}".format(*bounds)

    def fit_error(self, obj):
        return "-" if not obj or obj.fit_error_m is None else "{:.1f} m".format(obj.fit_error_m)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        layer = form.instance
        try:
            copied_from = pin_heat_map(layer)
        except heat_map.HeatMapError as exc:
            layer.published = False
            layer.save(update_fields=["published"])
            messages.error(request, "The heat map was saved but not pinned: {}".format(exc))
            return
        except Exception:
            logger.exception("Pinning heat map layer %s failed", layer.pk)
            layer.published = False
            layer.save(update_fields=["published"])
            messages.error(request, "The heat map was saved but could not be pinned. Check that the files are the right ones.")
            return
        messages.info(request, "Pinned to the map; worst point off by {:.1f} m.".format(layer.fit_error_m))
        if copied_from:
            messages.info(request, "Value ranges taken from {} by matching colours; check them below.".format(copied_from))
        if not layer.has_ranges():
            messages.warning(request, "Not shown on the map yet: enter the value range of every class.")


COLOUR_MATCH = 30


def colour_distance(a, b):
    return sum(abs(x - y) for x, y in zip(heat_map.rgb_of(a), heat_map.rgb_of(b)))


def ranges_by_colour(layer, colours):
    """Each colour's (low, high) from the newest other year of the city whose legend has the same colours, and that layer."""
    others = HeatMapLayer.objects.filter(city=layer.city).exclude(pk=layer.pk).prefetch_related("classes")
    for other in others:
        classes = list(other.classes.all())
        if not other.has_ranges():
            continue
        found = []
        for colour in colours:
            match = min(classes, key=lambda c: colour_distance(c.colour, colour))
            found.append((match.low, match.high) if colour_distance(match.colour, colour) <= COLOUR_MATCH else None)
        if all(found):
            return found, other
    return None, None


def pin_heat_map(layer):
    """Pin the uploaded image, keep its class colours (reading them from the image the first time) and save the overlay.

    New classes take their value ranges from another year of the city with the same colours; returns that layer, if any.
    """
    copied_from = None
    with layer.points_file.open("rb") as sheet:
        points = heat_map.read_points(sheet)
    classes = list(layer.classes.all())
    colours = [c.colour for c in classes] or None
    with layer.source_image.open("rb") as plain, layer.points_image.open("rb") as marked:
        overlay, bounds, error, colours = heat_map.build_overlay(plain, marked, points, colours)
    if not classes:
        ranges, copied_from = ranges_by_colour(layer, colours)
        HeatMapClass.objects.bulk_create(
            HeatMapClass(layer=layer, order=i, colour=colour, low=ranges[i][0] if ranges else None, high=ranges[i][1] if ranges else None)
            for i, colour in enumerate(colours)
        )
    buffer = io.BytesIO()
    overlay.save(buffer, format="PNG", optimize=True, transparency=heat_map.BACKGROUND)
    if layer.image:
        layer.image.delete(save=False)
    layer.image.save("heat-map-{}.png".format(layer.pk), ContentFile(buffer.getvalue()), save=False)
    layer.west, layer.south, layer.east, layer.north = bounds
    layer.fit_error_m = round(error, 2)
    layer.save(update_fields=["image", "west", "south", "east", "north", "fit_error_m", "updated_at"])
    return copied_from


admin.site.register(HeatMapLayer, HeatMapLayerAdmin)
