import logging

logger = logging.getLogger(__name__)
#!/usr/bin/python
# -*- coding: utf-8 -*-
"""The Django Admin Page for master app"""
from django.contrib import admin

# from django.contrib.gis import admin
from master.models import (
    CityReference,
    City,
    AdministrativeWard,
    ElectoralWard,
    Slum,
    WardOfficeContact,
    ElectedRepresentative,
    Rapid_Slum_Appraisal,
    Survey,
    drainage,
    SlumTransformationPhase,
    SlumTransformationImage,
)
from master.forms import CityFrom, AdministrativeWardFrom, DrainageForm, ElectoralWardForm, SlumForm
from django.contrib.auth.models import Group
from django.utils.html import format_html
from django.urls import reverse
from django.conf.urls import include, url
from django.db import transaction
from django.http import HttpResponse
import json
from .kmllevelparser import KMLLevelParser
from utils.kml import UnsafeKMLError
from component import boundaries, changes as component_changes
from component.models import ComponentChange
from django import forms
from utils.dated import DatedAdminMixin
from utils.validators import PlainTextAdminMixin
from mastersheet.writeoff import KeepsWriteOffsAdmin

# Common filters for querying model depending on model type
data_filter = {
    "CityReference": "city_name__in",
    "City": "name__city_name__in",
    "AdministrativeWard": "city__name__city_name__in",
    "ElectoralWard": "administrative_ward__city__name__city_name__in",
    "Slum": "electoral_ward__administrative_ward__city__name__city_name__in",
    "WardOfficeContact": "administrative_ward__city__name__city_name__in",
    "ElectedRepresentative": "electoral_ward__administrative_ward__city__name__city_name__in",
    "Rapid_Slum_Appraisal": "slum_name__electoral_ward__administrative_ward__city__name__city_name__in",
}


class UploadKMLBase(admin.ModelAdmin):

    class Media:
        js = ["js/sweetalert2-11.4.8.all.min.js", "js/boundary_confirm.js", "js/admin_upload_kml.js"]

    def get_urls(self):
        urls = super(UploadKMLBase, self).get_urls()
        custom_urls = [
            url(
                r"^(?P<city_id>.+)/City/$",
                self.admin_site.admin_view(self.process_city),
                name="city-kml-upload",
            ),
            url(
                r"^(?P<city_id>.+)/AdministrativeWard/$",
                self.admin_site.admin_view(self.process_administrativeward),
                name="adminward-kml-upload",
            ),
            url(
                r"^(?P<city_id>.+)/ElectoralWard/$",
                self.admin_site.admin_view(self.process_electoralward),
                name="electoralward-kml-upload",
            ),
            url(
                r"^(?P<city_id>.+)/Slum/$",
                self.admin_site.admin_view(self.process_slum),
                name="slum-kml-upload",
            ),
        ]
        return custom_urls + urls

    def kml_upload_actions(self, obj):
        return format_html(
            '<button type="button" class="btn btn-success btn-sm"  data-target="#kmlModal" href="{}">City</button>&nbsp;&nbsp;'
            '<button type="button" class="btn btn-success btn-sm"  data-target="#kmlModal" href="{}">Administrative Ward</button>&nbsp;&nbsp;'
            '<button type="button" class="btn btn-success btn-sm"  data-target="#kmlModal" href="{}">Electoral Ward</button>&nbsp;&nbsp;'
            '<button type="button" class="btn btn-success btn-sm"  data-target="#kmlModal" href="{}">Slum</button>',
            reverse("admin:city-kml-upload", args=[obj.pk]),
            reverse("admin:adminward-kml-upload", args=[obj.pk]),
            reverse("admin:electoralward-kml-upload", args=[obj.pk]),
            reverse("admin:slum-kml-upload", args=[obj.pk]),
        )

    def process_city(self, request, city_id, *args, **kwargs):
        return self.process_action(request, city_id, "City")

    def process_administrativeward(self, request, city_id, *args, **kwargs):
        return self.process_action(request, city_id, "AdministrativeWard")

    def process_electoralward(self, request, city_id, *args, **kwargs):
        return self.process_action(request, city_id, "ElectoralWard")

    def process_slum(self, request, city_id, *args, **kwargs):
        return self.process_action(request, city_id, "Slum")

    def process_action(self, request, city_id, action_title):
        response = {"status": True, "message": ""}
        if not request.user.has_perm("master.change_%s" % action_title.lower()):
            response = {"status": False, "message": "You do not have permission to upload %s KML." % action_title}
            return HttpResponse(json.dumps(response), content_type="application/json", status=403)
        if request.method == "POST":
            docFile = request.FILES["file"].read()
            chk_delete = request.POST["chk_delete"]
            try:
                kml_level_parser = KMLLevelParser(
                    docFile, city_id, chk_delete, action_title,
                    update_both=request.POST.get("update_both") == "true",
                    confirmed=request.POST.get("confirmed") == "true",
                )
                # The boundaries and their entry in the history are saved together or not at all.
                with transaction.atomic():
                    cnt = kml_level_parser.parse_kml()
                    if kml_level_parser.boundary_note:
                        component_changes.record(
                            ComponentChange.UPLOAD,
                            request.user,
                            city=City.objects.get(pk=city_id),
                            component_name="slum boundaries ({} new, {} changed)".format(cnt["created"], cnt["updated"]),
                            details={"boundary": {
                                "note": kml_level_parser.boundary_note, "old": kml_level_parser.old_outlines,
                                "layer": kml_level_parser.update_both,
                            }},
                        )

                if cnt["created"] > 0:
                    response["message"] = (
                        "Created " + str(cnt["created"]) + " " + action_title
                    )
                if cnt["updated"] > 0:
                    response["message"] += (
                        "\nUpdated " + str(cnt["updated"]) + " " + action_title
                    )
                if response["message"] == "":
                    response["message"] = "Nothing parsed"
                if kml_level_parser.boundary_note:
                    response["message"] += "\n" + kml_level_parser.boundary_note
            except boundaries.BoundaryNeedsConfirmation as far:
                response = {"status": False, "message": "", "needs_confirm": True, "warnings": far.warnings}
            except boundaries.BoundaryRejected as rejected:
                response["status"] = False
                response["message"] = "Nothing was saved.\n" + "\n".join(rejected.errors)
            except UnsafeKMLError as e:
                response["status"] = False
                response["message"] = str(e)
            except Exception:
                logger.exception("Admin KML upload failed")
                response["status"] = False
                response["message"] = "KML file could not be processed. Check the file format."
        return HttpResponse(json.dumps(response), content_type="application/json")


class CityListFilter(admin.SimpleListFilter):
    """
    City level filter
    """

    title = "Cities"
    parameter_name = "cities"

    def lookups(self, request, model_admin):
        """
        Creating list filter lookup
        """
        obj_city = City.objects.all()
        if not request.user.is_superuser:
            group_perm = request.user.groups.values_list("name", flat=True)
            group_perm = map(lambda x: x.split(":")[-1], group_perm)
            obj_city = obj_city.filter(name__city_name__in=group_perm)
        obj_city = obj_city.values_list("name__city_name", "name__city_name")
        return tuple(obj_city)

    def queryset(self, request, queryset):
        """
        Filter data as per list filter selected.
        """
        cust_filter = {}
        if self.value() and str(queryset.model.__name__) in data_filter.keys():
            cust_filter = {data_filter[str(queryset.model.__name__)]: [self.value()]}
        return queryset.filter(**cust_filter)


class BaseModelAdmin(admin.ModelAdmin):
    """
    Base class having city level filter and user based access to data.
    """

    list_filter = [CityListFilter]

    def get_queryset(self, request):
        """
        Django admin list filter data as per city level access.
        """
        queryset = super(BaseModelAdmin, self).get_queryset(request)
        if request.user.is_superuser:
            return queryset
        cust_filter = {}
        if str(queryset.model.__name__) in data_filter.keys():
            group_perm = request.user.groups.values_list("name", flat=True)
            group_perm = map(lambda x: x.split(":")[-1], group_perm)
            cust_filter = {data_filter[str(queryset.model.__name__)]: group_perm}
        return queryset.filter(**cust_filter)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """
        This is for forign key field dropdown displayed at type of admin add/edit details.
        """
        group_perm = request.user.groups.values_list("name", flat=True)
        if request.user.is_superuser:
            group_perm = Group.objects.all().values_list("name", flat=True)
        group_perm = map(lambda x: x.split(":")[-1], group_perm)
        if db_field.name == "electoral_ward":
            kwargs["queryset"] = ElectoralWard.objects.filter(
                administrative_ward__city__name__city_name__in=group_perm
            )
        if db_field.name == "administrative_ward":
            kwargs["queryset"] = AdministrativeWard.objects.filter(
                city__name__city_name__in=group_perm
            )
        if db_field.name in ["city"]:
            kwargs["queryset"] = City.objects.filter(name__city_name__in=group_perm)
        if db_field.name in ["name"]:
            kwargs["queryset"] = CityReference.objects.filter(city_name__in=group_perm)
        return super(BaseModelAdmin, self).formfield_for_foreignkey(
            db_field, request, **kwargs
        )


# City Reference
class CityReferenceAdmin(KeepsWriteOffsAdmin, DatedAdminMixin, PlainTextAdminMixin, BaseModelAdmin):
    """Display panel of CityReference Model"""
    slum_path = "slum__electoral_ward__administrative_ward__city__name"
    plain_text_fields = ("city_name", "district_name", "state_name")

    list_display = (
        "city_name",
        "city_code",
        "district_name",
        "district_code",
        "state_name",
        "state_code",
    )
    search_fields = ("city_name",)


admin.site.register(CityReference, CityReferenceAdmin)


# slum
class SlumDetailAdmin(KeepsWriteOffsAdmin, DatedAdminMixin, PlainTextAdminMixin, BaseModelAdmin):
    slum_path = "slum"
    form = SlumForm
    list_display = (
        "name",
        "electoral_ward",
        "administrative_ward",
        "city_name",
        "shelter_slum_code",
        "associated_with_SA",
        "status",
        "odf_status",
    )
    search_fields = [
        "name",
        "electoral_ward__name",
        "electoral_ward__administrative_ward__name",
        "shelter_slum_code",
    ]
    # list_filter = [CityListFilter]
    ordering = ["electoral_ward__name", "name"]
    actions = [
        "associated_with_SA",
        "status_of_slum",
        "OD",
        "ODF",
        "ODF_plus",
        "ODF_plusplus",
    ]

    def save_model(self, request, obj, form, change):
        """A boundary drawn here goes to the slum-wise layer too, unless the tick is removed."""
        old = Slum.objects.filter(pk=obj.pk).first() if change else None
        history = boundaries.old_outlines(old) if old else {}
        super().save_model(request, obj, form, change)
        outline = boundaries.as_geometry(obj.shape)
        if old and boundaries.is_same(old.shape, outline):
            return
        note = "Boundary updated on the overall map only."
        both = bool(form.cleaned_data.get("update_both"))
        if both:
            boundaries.save_layer(obj, outline)
            note = "Boundary updated on the overall map and in the slum-wise layer."
        component_changes.record(
            ComponentChange.UPLOAD, request.user, slum=obj if obj.electoral_ward else None,
            component_name="slum boundary drawn by hand", details={"boundary": {"note": note, "old": [history], "layer": both}},
        )
        self.message_user(request, note)

    def OD(self, request, queryset):
        for query in queryset:
            query.odf_status = "OD"
            query.save()

    OD.short_description = "Change status of slum(s) to OD"

    def ODF(self, request, queryset):
        for query in queryset:
            query.odf_status = "ODF"
            query.save()

    ODF.short_description = "Change status of slum(s) to ODF"

    def ODF_plus(self, request, queryset):
        for query in queryset:
            query.odf_status = "ODF+"
            query.save()

    ODF_plus.short_description = "Change status of slum(s) to ODF+"

    def ODF_plusplus(self, request, queryset):
        for query in queryset:
            query.odf_status = "ODF++"
            query.save()

    ODF_plusplus.short_description = "Change status of slum(s) to ODF++"

    def associated_with_SA(self, request, queryset):
        for query in queryset:
            query.associated_with_SA = not query.associated_with_SA
            query.save()

    associated_with_SA.short_description = "Associate the selected slum(s)"

    def status_of_slum(self, request, queryset):
        for query in queryset:
            query.status = not query.status
            query.save()

    status_of_slum.short_description = "Change status(Active/Inactive) of slum(s)"

    def electoral_ward(self, obj):
        return obj.electoral_ward.name

    def administrative_ward(self, obj):
        try:
            return obj.electoral_ward.administrative_ward.name
        except Exception as e:
            logger.error(e)

    def city_name(self, obj):
        try:
            return obj.electoral_ward.administrative_ward.city.name.city_name
        except Exception as e:
            logger.error(e)


admin.site.register(Slum, SlumDetailAdmin)

# class SurveyDetailAdmin(admin.ModelAdmin):
#     list_display = (
#                    "name",
# ....                "description",
# ...................."city",
# ...................."survey_type", ....
# ...................."analysis_threshold",
# ...................."kobotool_survey_id",
# ...................."kobotool_survey_url")
# admin.site.register(Survey,SurveyDetailAdmin)


# City
class CityAdmin(KeepsWriteOffsAdmin, DatedAdminMixin, BaseModelAdmin, UploadKMLBase):
    """Display panel of CityAdmin Model"""

    slum_path = "slum__electoral_ward__administrative_ward__city"
    form = CityFrom
    list_display = ("name", "kml_upload_actions")
    model = City
    search_fields = ("name",)

    def save_model(self, request, obj, form, change):
        obj.created_by = request.user
        obj.save()


admin.site.register(City, CityAdmin)


# Administrative Ward
class WardOfficeContactInline(PlainTextAdminMixin, admin.TabularInline):
    """Display panel of WardOfficeContacts Model"""
    plain_text_fields = ("title", "name")

    model = WardOfficeContact
    search_fields = ("name",)


class AdministrativeWardAdmin(KeepsWriteOffsAdmin, DatedAdminMixin, PlainTextAdminMixin, BaseModelAdmin):
    slum_path = "slum__electoral_ward__administrative_ward"
    form = AdministrativeWardFrom
    list_display = ("name", "ward_no", "city", "office_address")
    inlines = [WardOfficeContactInline]
    search_fields = ("name",)


admin.site.register(AdministrativeWard, AdministrativeWardAdmin)


# Electoral Ward
class ElectedRepresentativeInline(PlainTextAdminMixin, admin.TabularInline):
    """Display panel of ElectedRepresentative Model"""

    model = ElectedRepresentative
    search_fields = ("name",)


class ElectoralWardFormAdmin(KeepsWriteOffsAdmin, DatedAdminMixin, PlainTextAdminMixin, BaseModelAdmin):
    slum_path = "slum__electoral_ward"
    form = ElectoralWardForm
    list_display = ("name", "ward_no", "ward_code", "administrative_ward", "city_name")
    search_fields = ("name",)
    inlines = [ElectedRepresentativeInline]

    def administrative_ward(self, obj):
        return obj.administrative_ward.name

    def city_name(self, obj):
        try:
            return obj.administrative_ward.city.name.city_name
        except:
            return ""


admin.site.register(ElectoralWard, ElectoralWardFormAdmin)


# Ward office contact
class WardOfficeContactAdmin(DatedAdminMixin, PlainTextAdminMixin, BaseModelAdmin):
    plain_text_fields = ("title", "name")
    list_display = (
        "name",
        "administrative_ward",
        "city_name",
    )
    search_fields = ("name",)

    def administrative_ward(self, obj):
        return obj.administrative_ward.name

    def city_name(self, obj):
        return obj.administrative_ward.city.name.city_name


admin.site.register(WardOfficeContact, WardOfficeContactAdmin)


# Elected Representative
class ElectedRepresentativeAdmin(DatedAdminMixin, PlainTextAdminMixin, BaseModelAdmin):
    list_display = (
        "name",
        "electoral_ward",
        "administrative_ward",
        "city_name",
    )
    search_fields = ("name",)

    def electoral_ward(self, obj):
        return obj.electoral_ward.name

    def administrative_ward(self, obj):
        return obj.electoral_ward.administrative_ward.name

    def city_name(self, obj):
        return obj.electoral_ward.administrative_ward.city.name.city_name


class RapidSlumAppraisalAdmin(DatedAdminMixin, BaseModelAdmin):
    list_display = (
        "slum_name",
        "city_name",
        "administrative_ward",
    )
    search_fields = (
        "slum_name__name",
        "slum_name__electoral_ward__name",
        "slum_name__electoral_ward__administrative_ward__name",
    )
    ordering = ("slum_name__name",)

    def administrative_ward(self, obj):
        return obj.slum_name.electoral_ward.administrative_ward.name

    def city_name(self, obj):
        return obj.slum_name.electoral_ward.administrative_ward.city.name.city_name


admin.site.register(ElectedRepresentative, ElectedRepresentativeAdmin)

admin.site.register(Rapid_Slum_Appraisal, RapidSlumAppraisalAdmin)

class DrainageAdmin(DatedAdminMixin, admin.ModelAdmin):
    form = DrainageForm


admin.site.register(drainage, DrainageAdmin)


# =========================
# ✅ FORM (MUST BE FIRST)
# =========================
class SlumTransformationPhaseAdminForm(forms.ModelForm):
    month_year = forms.DateField(
        widget=forms.DateInput(attrs={"type": "month"}),
        input_formats=["%Y-%m"],
        required=False,
        help_text="Pick month and year (e.g. 2019-06)",
    )

    class Meta:
        model = SlumTransformationPhase
        fields = "__all__"

    def clean_month_year(self):
        month_year = self.cleaned_data.get("month_year")

        # Convert YYYY-MM → YYYY-MM-01
        if month_year:
            return month_year.replace(day=1)

        # Preserve old value if editing
        if self.instance.pk:
            return self.instance.month_year

        return month_year


# =========================
# ✅ INLINE IMAGES
# =========================
class SlumTransformationImageInline(admin.TabularInline):
    model = SlumTransformationImage
    extra = 1
    fields = ["image", "caption", "priority"]
    ordering = ["priority"]


# =========================
# ✅ MAIN ADMIN
# =========================
@admin.register(SlumTransformationPhase)
class SlumTransformationPhaseAdmin(DatedAdminMixin, admin.ModelAdmin):
    form = SlumTransformationPhaseAdminForm
    list_display = ["slum", "month_year", "description"]
    list_filter = ["month_year"]
    search_fields = ["slum__name"]
    inlines = [SlumTransformationImageInline]

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        form.base_fields["slum"].queryset = Slum.objects.filter(current_status="sra")
        return form
