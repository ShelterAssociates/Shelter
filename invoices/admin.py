import re

from django import forms
from django.contrib import admin
from django.core.validators import validate_email
from django.utils import timezone

from invoices.models import (AvniCount, AvniSponsorName, AvniVendorName, BillEntrySwitch, ChangeRequest, ChangeRequestEvent,
                             CheckRequest, CitySetting, CitySettingChange, DeletedTrialBill, Invoice, QuantityReason, InvoiceEvent, InvoiceHouse, InvoiceLine, KitItem, ShiftedBill,
                             Material, Vendor, VendorRate, clean_gstin, shown)
from utils.validators import PlainTextAdminMixin
from utils.dated import DatedAdminMixin

GSTIN_MESSAGE = "This does not look like a GST number (15 characters, e.g. 27AGQPD9105P1ZT)."
PHONE = re.compile(r"^\+?[0-9 ]{7,15}$")


class Kept(admin.ModelAdmin):
    """Rows of the invoices app are never deleted."""

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnly(Kept):
    """History, rate cards, kits and bills are read here; they change only through the invoices pages."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class SuperuserOnly(Kept):
    def has_add_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser


class VendorForm(forms.ModelForm):
    class Meta:
        model = Vendor
        fields = "__all__"

    def clean_gstin(self):
        gstin = (self.cleaned_data.get("gstin") or "").strip()
        if gstin and not clean_gstin(gstin):
            raise forms.ValidationError(GSTIN_MESSAGE)
        return clean_gstin(gstin)

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip()
        if email:
            validate_email(email)
        return email

    def clean_phone(self):
        phone = (self.cleaned_data.get("phone") or "").strip()
        if phone and not PHONE.match(phone):
            raise forms.ValidationError("Digits only, 7 to 15 of them, optionally starting with +.")
        return phone


@admin.register(Vendor)
class VendorAdmin(DatedAdminMixin, PlainTextAdminMixin, Kept):
    form = VendorForm
    plain_text_fields = ("name", "phone", "email")
    list_display = ("name", "city", "gstin", "gst_mode", "is_active")
    list_filter = ("city", "gst_mode", "is_active")
    search_fields = ("name", "gstin")
    readonly_fields = ("old_vendor", "created_on")


@admin.register(Material)
class MaterialAdmin(DatedAdminMixin, PlainTextAdminMixin, Kept):
    list_display = ("name", "unit", "phase", "display_order", "is_active")
    list_filter = ("phase", "unit", "is_active")
    search_fields = ("name",)
    readonly_fields = ("old_material",)


class MappingAdmin(PlainTextAdminMixin, SuperuserOnly):
    plain_text_fields = ("avni_name",)
    readonly_fields = ("confirmed_by", "confirmed_on")
    search_fields = ("avni_name",)

    def save_model(self, request, obj, form, change):
        if obj.target() is None:
            obj.confirmed_by = obj.confirmed_on = None
        elif not obj.confirmed_on or form.changed_data:
            obj.confirmed_by, obj.confirmed_on = request.user, timezone.now()
        super().save_model(request, obj, form, change)


@admin.register(AvniVendorName)
class AvniVendorNameAdmin(MappingAdmin):
    list_display = ("avni_name", "vendor", "city", "confirmed_by", "confirmed_on")
    list_filter = ("vendor__city",)
    list_select_related = ("vendor__city__name", "confirmed_by")

    def city(self, obj):
        return obj.vendor.city if obj.vendor else ""


@admin.register(AvniSponsorName)
class AvniSponsorNameAdmin(MappingAdmin):
    list_display = ("avni_name", "sponsor", "confirmed_by", "confirmed_on")


@admin.register(AvniCount)
class AvniCountAdmin(DatedAdminMixin, PlainTextAdminMixin, SuperuserOnly):
    plain_text_fields = ("question",)
    list_display = ("question", "city", "material")
    list_filter = ("city",)


@admin.register(CitySetting)
class CitySettingAdmin(SuperuserOnly):
    list_display = ("city", "stage", "challan_from", "challan_one_sponsor", "updated_by", "updated_on")

    def get_readonly_fields(self, request, obj=None):
        return ("city", "updated_by", "updated_on") if obj else ("updated_by", "updated_on")

    def save_model(self, request, obj, form, change):
        if not change:
            obj.updated_by = request.user
            super().save_model(request, obj, form, change)
            CitySettingChange.objects.create(city=obj.city, field="stage", before="", after=shown(obj.stage), user=request.user,
                                             at=timezone.now())
            return
        stored = CitySetting.objects.get(pk=obj.pk)
        stored.change(request.user, {"stage": obj.stage, "challan_from": obj.challan_from,
                                     "challan_one_sponsor": obj.challan_one_sponsor})


@admin.register(BillEntrySwitch)
class BillEntrySwitchAdmin(SuperuserOnly):
    list_display = ("mode", "updated_by", "updated_on")
    readonly_fields = ("updated_by", "updated_on")

    def has_add_permission(self, request, obj=None):
        return request.user.is_superuser and not BillEntrySwitch.objects.exists()

    def save_model(self, request, obj, form, change):
        obj.change(request.user, obj.mode)


@admin.register(CitySettingChange)
class CitySettingChangeAdmin(ReadOnly):
    list_display = ("place", "field", "before", "after", "user", "at")

    def place(self, obj):
        return obj.city or "Bill entry switch"
    place.short_description = "City"


@admin.register(DeletedTrialBill)
class DeletedTrialBillAdmin(ReadOnly):
    list_display = ("bill_number", "vendor_name", "city", "bill_date", "bill_total", "houses", "user", "at")
    list_filter = ("city",)


@admin.register(ShiftedBill)
class ShiftedBillAdmin(ReadOnly):
    list_display = ("invoice", "slum", "phase", "giver_number", "receiver_number", "shifted_on", "state", "told", "changed_on", "changed_by")
    list_filter = ("state", "phase")
    search_fields = ("invoice__bill_number", "slum__name", "giver_number", "receiver_number")


@admin.register(KitItem)
class KitItemAdmin(ReadOnly):
    list_display = ("city", "kit_type", "phase", "material", "qty_per_house", "valid_from", "created_by")
    list_filter = ("city", "kit_type", "phase")


@admin.register(VendorRate)
class VendorRateAdmin(ReadOnly):
    list_display = ("vendor", "material", "rate", "gst_percent", "valid_from", "version", "source", "created_by")
    list_filter = ("vendor", "source")
    search_fields = ("vendor__name", "material__name")


class InvoiceLineInline(admin.TabularInline):
    model = InvoiceLine
    extra = 0
    fields = ("slum", "phase", "material", "challan_number", "quantity", "rate", "gst_percent", "taxable", "gst", "line_total")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Invoice)
class InvoiceAdmin(ReadOnly):
    list_display = ("bill_number", "vendor", "bill_date", "status", "bill_total", "payment_date", "collected_on", "is_practice", "source")
    list_filter = ("status", "is_practice", "source", "payment_date", "collected_on", "vendor__city")
    search_fields = ("bill_number", "vendor__name")
    inlines = (InvoiceLineInline,)


for model in (InvoiceLine, InvoiceHouse, InvoiceEvent, ChangeRequest, ChangeRequestEvent, CheckRequest):
    admin.site.register(model, ReadOnly)


@admin.register(QuantityReason)
class QuantityReasonAdmin(DatedAdminMixin, SuperuserOnly):
    """The reasons offered when a kit quantity is changed on a bill; switch one off instead of deleting it."""
    list_display = ("text", "position", "is_active")
    list_editable = ("position", "is_active")
