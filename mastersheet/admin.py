from django.contrib import admin
from .models import *
from .forms import (
    VendorHouseholdInvoiceDetailForm,
    SBMUploadForm,
    ToiletConstructionForm,
    CommunityMobilizationForm,
    InvoiceItemsForm,
    InvoiceItemsFormSet,
)
import datetime
from django.contrib.auth.models import User
from django.utils.html import format_html
from django.contrib import messages
from django.core.exceptions import ValidationError
from utils.validators import MAX_AMOUNT, AmountRangeAdminMixin, PlainTextAdminMixin
from invoices import copying, switch
from mastersheet.writeoff import KeepsWriteOffsAdmin, is_frozen
from utils.dated import DatedAdminMixin

INVOICE_ITEM_RANGES = {"quantity": (0, 1000000), "rate": (0, MAX_AMOUNT), "tax": (0, 100)}
INVOICE_RANGES = {
    "loading_unloading_charges": (0, MAX_AMOUNT),
    "transport_charges": (0, MAX_AMOUNT),
    "roundoff": (-1000, 1000),
}

# class CustomButton():
#     class Media:
#         js = ['js/copy_above.js']

#     def add_custom_button(self, obj):
#         print 'hello there'
#         return format_html(
#                 '<button type="button" class="btn btn-success btn-sm"  data-target="#kmlModal" href="{}">Copy above</button>'
#             )


class BaseAdmin(admin.ModelAdmin):
    """
    Base admin class
    """

    def get_form(self, request, obj=None, **kwargs):
        """
        Adding request param to form. Need this to be accessed in form class for permission check
        """
        form = super(BaseAdmin, self).get_form(request, obj=obj, **kwargs)
        form.request = request
        return form


class VendorTypeAdmin(DatedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):
    list_display = ("name", "description", "display_flag", "display_order")
    search_fields = ["name"]
    ordering = ["name"]


admin.site.register(VendorType, VendorTypeAdmin)


class InvoiceItemsInline(AmountRangeAdminMixin, admin.TabularInline):
    model = InvoiceItems
    form = InvoiceItemsForm
    formset = InvoiceItemsFormSet
    amount_ranges = INVOICE_ITEM_RANGES
    fields = [
        "copy_above",
        "invoice",
        "material_type",
        "phase",
        "slum",
        "household_numbers",
        "quantity",
        "unit",
        "rate",
        "tax",
        "total",
    ]
    readonly_fields = ("copy_above",)
    search_fields = ("name",)
    raw_id_fields = ("slum",)
    extra = 0
    min_num = 1

    class Media:
        js = ["js/copy_above.js"]

    def copy_above(self, obj):
        return format_html(
            '<button type="button" class="btn-sm glyphicon glyphicon-copy copy-above"></button>'
        )

    copy_above.allow_tags = True

    def has_add_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.vendor.city_id)) and super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.vendor.city_id)) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.vendor.city_id)) and super().has_delete_permission(request, obj)

    def save_formset(self, request, form, formset, change):
        super(InvoiceItemsInline, self).save_formset(
            self, request, form, formset, change
        )
        if formset.model == InvoiceItems:
            obj = formset.instance
            if obj.reformat:
                obj.delete()
                # creating new objects
            obj.save()

    exclude = (
        "created_by",
        "created_on",
        "modified_by",
        "modified_on",
    )


class InvoiceAdmin(AmountRangeAdminMixin, admin.ModelAdmin):
    amount_ranges = INVOICE_RANGES
    list_filter = ["vendor"]
    list_display = ("vendor", "invoice_number", "challan_number", "invoice_date", "sponsor_project")
    search_fields = ["vendor__name", "invoice_number", "challan_number", "invoice_date", "sponsor_project__name"]
    autocomplete_fields = ["sponsor_project"]
    ordering = ["vendor"]
    inlines = [InvoiceItemsInline]
    exclude = (
        "created_by",
        "created_on",
        "modified_by",
        "modified_on",
    )

    class Media:
        js = ["js/calculate_total_invoice.js"]

    def has_add_permission(self, request):
        return not switch.every_city_closed() and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.vendor.city_id)) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.vendor.city_id)) and super().has_delete_permission(request, obj)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if switch.closed_city_ids():
            actions.pop("delete_selected", None)
        return actions

    def delete_queryset(self, request, queryset):
        super().delete_queryset(request, queryset.exclude(vendor__city_id__in=switch.closed_city_ids()))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "vendor":
            kwargs["queryset"] = Vendor.objects.exclude(city_id__in=switch.closed_city_ids())
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obj = self.get_object(request, object_id)
        if obj is not None and switch.old_screen_closed(obj.vendor.city_id):
            messages.info(request, switch.CLOSED_NOTE.format(obj.vendor.city))
        return super().change_view(request, object_id, form_url, extra_context)

    def save_related(self, request, form, formset, change):
        copying.copy_when_saved(form.instance, request.user)
        inst = formset[0].save(commit=False)
        try:
            for instance in inst:
                instance.created_by = request.user
                instance.modified_by = request.user
                instance.save()
        except Exception as e:
            messages.add_message(request, messages.ERROR, str(e))
            form.instance.recalculate_totals()
            return
        super(InvoiceAdmin, self).save_related(request, form, formset, change)
        form.instance.recalculate_totals()

    def save_model(self, request, obj, form, change):
        user = User.objects.get(pk=request.user.id)
        try:
            if not obj.pk:
                obj.created_by = user
                obj.created_on = datetime.datetime.now()
            obj.modified_by = user
            obj.modified_on = datetime.datetime.now()
            obj.save()
        except Exception as e:
            return
        super(InvoiceAdmin, self).save_model(request, obj, form, change)

    def vendor_type_name(self, obj):
        return obj.vendor.name


admin.site.register(Invoice, InvoiceAdmin)


class MaterialTypeAdmin(DatedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):
    list_display = ("name", "description", "display_flag", "display_order")
    search_fields = ["name"]
    ordering = ["name"]


admin.site.register(MaterialType, MaterialTypeAdmin)


class InvoiceItemsAdmin(AmountRangeAdminMixin, admin.ModelAdmin):
    form = InvoiceItemsForm
    amount_ranges = INVOICE_ITEM_RANGES
    list_display = (
        "invoice",
        "material_type",
        "phase",
        "slum",
        "household_numbers",
        "quantity",
        "unit",
        "rate",
        "tax",
        "total",
    )
    search_fields = [
        "invoice__vendor__name",
        "material_type__name",
        "slum__name",
        "phase",
    ]
    ordering = ["invoice"]
    raw_id_fields = ["slum"]                   
    exclude = (
        "created_by",
        "created_on",
        "modified_by",
        "modified_on",
    )

    def has_change_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.invoice.vendor.city_id)) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.invoice.vendor.city_id)) and super().has_delete_permission(request, obj)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if switch.closed_city_ids():
            actions.pop("delete_selected", None)
        return actions

    def delete_queryset(self, request, queryset):
        super().delete_queryset(request, queryset.exclude(invoice__vendor__city_id__in=switch.closed_city_ids()))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "invoice":
            kwargs["queryset"] = Invoice.objects.exclude(vendor__city_id__in=switch.closed_city_ids())
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        obj.invoice.recalculate_totals()


admin.site.register(InvoiceItems, InvoiceItemsAdmin)


class VendorAdmin(DatedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):
    list_display = ("name", "gst_number", "phone_number", "email_address")

    def has_change_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.city_id)) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj is not None and switch.old_screen_closed(obj.city_id)) and super().has_delete_permission(request, obj)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if switch.closed_city_ids():
            actions.pop("delete_selected", None)
        return actions
    search_fields = ["name", "gst_number", "phone_number", "email_address"]
    ordering = ["name"]


admin.site.register(Vendor, VendorAdmin)


class VendorHouseholdInvoiceDetailAdmin(DatedAdminMixin, BaseAdmin):
    list_display = (
        "vendor_name",
        "slum_name",
        "invoice_number",
        "invoice_date",
        "household_number",
    )
    search_fields = [
        "invoice_number",
        "vendor__name",
        "slum__name",
        "invoice_date",
        "household_number",
    ]
    ordering = ["invoice_number"]
    raw_id_fields = ["slum"]
    form = VendorHouseholdInvoiceDetailForm

    class Media:
        js = ["js/mastersheet_collapse_household_code.js"]

    def vendor_name(self, obj):
        return obj.vendor.name

    def slum_name(self, obj):
        return obj.slum.name


admin.site.register(VendorHouseholdInvoiceDetail, VendorHouseholdInvoiceDetailAdmin)


class SBMUploadAdmin(DatedAdminMixin, PlainTextAdminMixin, BaseAdmin):
    list_display = (
        "slum_name",
        "household_number",
        "name",
        "application_id",
        "photo_uploaded",
        "photo_verified",
        "photo_approved",
        "application_verified",
        "application_approved",
    )
    search_fields = [
        "slum__name",
        "household_number",
        "name",
        "application_id",
        "photo_uploaded",
        "photo_verified",
        "photo_approved",
        "application_verified",
        "application_approved",
    ]
    ordering = ["slum__name", "household_number"]
    raw_id_fields = ["slum"]
    form = SBMUploadForm

    def slum_name(self, obj):
        return obj.slum.name


admin.site.register(SBMUpload, SBMUploadAdmin)


class ToiletConstructionAdmin(KeepsWriteOffsAdmin, DatedAdminMixin, BaseAdmin):
    """An old write-off opens read-only and cannot be deleted (mastersheet/writeoff.py)."""

    slum_path = "pk"
    list_display = (
        "slum_name",
        "household_number",
        "agreement_date",
        "agreement_cancelled",
        "status",
        "use_of_toilet",
        "toilet_connected_to",
        "factsheet_done",
    )
    search_fields = [
        "slum__name",
        "household_number",
        "agreement_date",
        "agreement_cancelled",
        "status",
    ]
    ordering = ["slum__name", "household_number"]
    raw_id_fields = ["slum"]
    form = ToiletConstructionForm

    def has_view_permission(self, request, obj=None):
        if obj is not None and is_frozen(obj):      # whoever may change toilet rows may read this one
            return super().has_view_permission(request, obj) or super().has_change_permission(request, obj)
        return super().has_view_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return not (obj is not None and is_frozen(obj)) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj is not None and is_frozen(obj)) and super().has_delete_permission(request, obj)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obj = self.get_object(request, object_id)
        if obj is not None and is_frozen(obj) and self.has_view_permission(request, obj):
            messages.info(request, "House {} is an old write-off. It is locked: it cannot be changed or deleted.".format(obj.household_number))
        return super().change_view(request, object_id, form_url, extra_context)

    def slum_name(self, obj):
        return obj.slum.name


admin.site.register(ToiletConstruction, ToiletConstructionAdmin)


class ActivityTypeAdmin(DatedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):
    list_display = ("name", "key", "display_flag", "display_order")
    search_fields = ["name"]
    ordering = ["name"]


admin.site.register(ActivityType, ActivityTypeAdmin)


class CommunityMobilizationAdmin(DatedAdminMixin, BaseAdmin):
    list_display = (
        "slum_name",
        "household_number",
        "activity_type_name",
        "activity_date",
    )
    search_fields = [
        "slum__name",
        "household_number",
        "activity_type__name",
        "activity_date",
    ]
    raw_id_fields = ["slum"]
    form = CommunityMobilizationForm

    def activity_type_name(self, obj):
        return obj.activity_type.name

    def slum_name(self, obj):
        return obj.slum.name

    class Media:
        js = ["js/mastersheet_collapse_household_code.js"]


admin.site.register(CommunityMobilization, CommunityMobilizationAdmin)

admin.site.register(KoboDDSyncTrack)


class CommunityMobilizationActivityAttendanceAdmin(DatedAdminMixin, BaseAdmin):
    list_display = (
        "slum_name",
        "household_number",
        "activity_type_name",
        "date_of_activity",
        "males_attended_activity",
        "females_attended_activity",
        "other_gender_attended_activity",
        "girls_attended_activity",
        "boys_attended_activity",
    )
    search_fields = [
        "slum__name",
        "household_number",
        "activity_type__name",
        "date_of_activity",
    ]
    raw_id_fields = ["slum"]

    def activity_type_name(self, obj):
        return obj.activity_type.name

    def slum_name(self, obj):
        return obj.slum.name

    list_per_page = 20


admin.site.register(
    CommunityMobilizationActivityAttendance,
    CommunityMobilizationActivityAttendanceAdmin,
)
