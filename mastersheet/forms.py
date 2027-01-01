import json

from django import forms
from django.contrib.admin.widgets import ForeignKeyRawIdWidget, AdminTimeWidget
from master.models import *
from django.contrib import admin
from django.db.models.fields.related import ManyToOneRel
from mastersheet.models import *
from mastersheet.writeoff import WRITTEN_OFF
from sponsor.models import *


class BaseForm(forms.Form):
    """
    Base form class
    """

    def clean_slum(self):
        """
        Check permissions of city level access
        :return:
        """
        if "instance" in self and "slum" in self.instance:
            original_slum = self.instance.slum
            if not original_slum.has_permission(self.request.user):
                raise ValidationError("You do not have access to change this slum")
        slum = self.cleaned_data["slum"]
        if not slum.has_permission(self.request.user):
            raise ValidationError("You do not have access to this slum")
        return slum


class VendorHouseholdInvoiceDetailForm(BaseForm, forms.ModelForm):

    class Meta:
        model = VendorHouseholdInvoiceDetail
        fields = "__all__"


class SBMUploadForm(BaseForm, forms.ModelForm):

    class Meta:
        model = SBMUpload
        fields = "__all__"


class ToiletConstructionForm(BaseForm, forms.ModelForm):

    class Meta:
        model = ToiletConstruction
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        """A write-off comes from AVNI: "Written-off" is offered only on a row that already is one."""
        super().__init__(*args, **kwargs)
        if "status" in self.fields and self.instance.status != WRITTEN_OFF:
            self.fields["status"].choices = [choice for choice in self.fields["status"].choices if choice[0] != WRITTEN_OFF]


class CommunityMobilizationForm(BaseForm, forms.ModelForm):

    class Meta:
        model = CommunityMobilization
        fields = "__all__"


class find_slum(forms.Form):
    def __init__(self, *args, **kwargs):
        super(find_slum, self).__init__(*args, **kwargs)
        self.fields["slumname"] = forms.ModelChoiceField(
            queryset=Slum.objects.all(),
            widget=ForeignKeyRawIdWidget(
                rel=ManyToOneRel(Slum._meta.get_field("id"), Slum, "id"),
                admin_site=admin.site,
            ),
        )
        self.fields["slumname"].widget.attrs.update({"class": "customized-form"})
        self.fields["slumname"].label = "Select slum"

    class Meta:
        raw_id_fields = ("slumname",)
        model = "Slum"


class account_find_slum(forms.Form):
    def __init__(self, *args, **kwargs):
        super(account_find_slum, self).__init__(*args, **kwargs)
        self.fields["account_slumname"] = forms.ModelChoiceField(
            queryset=Slum.objects.all(),
            widget=ForeignKeyRawIdWidget(
                rel=ManyToOneRel(Slum._meta.get_field("id"), Slum, "id"),
                admin_site=admin.site,
            ),
        )
        self.fields["account_cityname"] = forms.ModelChoiceField(
            queryset=City.objects.all()
        )
        self.fields["account_slumname"].widget.attrs.update(
            {"class": "customized-form"}
        )
        self.fields["account_slumname"].widget.attrs.update(
            {"name": "account_slumname", "id": "id_account_slumname"}
        )
        self.fields["account_slumname"].label = "Select slum"
        self.fields["account_cityname"].widget.attrs.update(
            {"class": "customized-form"}
        )
        self.fields["account_cityname"].widget.attrs.update(
            {"name": "account_cityname", "id": "account_cityname"}
        )
        self.fields["account_cityname"].label = "Select city"
        self.fields["account_start_date"] = forms.DateField(widget=AdminTimeWidget())
        self.fields["account_start_date"].label = "From"
        self.fields["account_start_date"].widget.attrs.update(
            {
                "name": "account_start_date",
                "class": "datepicker",
                "style": "width:80px;",
            }
        )
        self.fields["account_end_date"] = forms.DateField(
            widget=AdminTimeWidget()
        )  # extras.SelectDateWidget())
        self.fields["account_end_date"].label = "To"
        self.fields["account_end_date"].widget.attrs.update(
            {"name": "account_end_date", "class": "datepicker", "style": "width:80px;"}
        )

        self.fields["account_vendor"] = forms.ModelChoiceField(
            queryset=Vendor.objects.order_by("name"),
            required=False,
            empty_label="All vendors",
        )
        self.fields["account_vendor"].label = "Vendor"
        self.fields["account_vendor"].widget.attrs.update(
            {"name": "account_vendor", "class": "customized-form"}
        )

        self.fields["account_paid_status"] = forms.ChoiceField(
            choices=[("", "All"), ("paid", "Paid"), ("unpaid", "Unpaid")],
            required=False,
        )
        self.fields["account_paid_status"].label = "Payment status"
        self.fields["account_paid_status"].widget.attrs.update(
            {"name": "account_paid_status", "class": "customized-form"}
        )

        self.fields["account_material_type"] = forms.ModelChoiceField(
            queryset=MaterialType.objects.order_by("name"),
            required=False,
            empty_label="All materials",
        )
        self.fields["account_material_type"].label = "Material type"
        self.fields["account_material_type"].widget.attrs.update(
            {"name": "account_material_type", "class": "customized-form"}
        )

        self.fields["account_donor"] = forms.ModelChoiceField(
            queryset=SponsorProject.objects.order_by("name"),
            required=False,
            empty_label="All donors / sponsors",
        )
        self.fields["account_donor"].label = "Donor / Sponsor project"
        self.fields["account_donor"].widget.attrs.update(
            {"name": "account_donor", "class": "customized-form"}
        )

    class Meta:
        raw_id_fields = ("account_slumname",)
        model = "Slum"


class file_form(forms.Form):
    file = forms.FileField(help_text="Files with xls and xlsx are accepted")


# For Gis Data Download Tab.
class gis_tab(forms.Form):
    def __init__(self, *args, **kwargs):
        super(gis_tab, self).__init__(*args, **kwargs)
        self.fields["gisdata_slumname"] = forms.ModelChoiceField(
            queryset=Slum.objects.all(),
            widget=ForeignKeyRawIdWidget(
                rel=ManyToOneRel(Slum._meta.get_field("id"), Slum, "id"),
                admin_site=admin.site,
            ),
        )
        self.fields["gisdata_cityname"] = forms.ModelChoiceField(
            queryset=City.objects.all()
        )
        self.fields["gisdata_slumname"].widget.attrs.update(
            {"class": "customized-form"}
        )
        self.fields["gisdata_slumname"].widget.attrs.update(
            {"name": "gisdata_slumname", "id": "id_gisdata_slumname"}
        )
        self.fields["gisdata_slumname"].label = "One slum"
        self.fields["gisdata_cityname"].widget.attrs.update(
            {"class": "customized-form"}
        )
        self.fields["gisdata_cityname"].widget.attrs.update(
            {"name": "gisdata_cityname", "id": "gisdata_cityname"}
        )
        self.fields["gisdata_cityname"].label = "Or a whole city (leave the slum empty)"

    class Meta:
        raw_id_fields = ("gisdata_slumname",)
        model = "Slum"


class SponsorForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super(SponsorForm, self).__init__(*args, **kwargs)
        Sponsor_Name_List = [
            ("0", "---select---"),
        ]
        Sponsor_Name_List.extend(
            list(set(Sponsor.objects.all().values_list("id", "organization_name")))
        )
        self.fields["sponsor_name"] = forms.ChoiceField(
            choices=Sponsor_Name_List,
            widget=forms.Select(attrs={"style": "width: 200px;"}),
        )
        self.fields["sponsor_name"].widget.attrs.update({"class": "customized-form"})
        self.fields["sponsor_name"].label = "Select Sponsor"
        self.fields["sponsor_name"].widget.attrs.update(
            {"name": "sponsor_name", "id": "sponsor_name"}
        )
        SponsorProject_Name_List = [
            ("0", "---select---"),
        ]
        self.fields["sponsor_project"] = forms.ChoiceField(
            choices=SponsorProject_Name_List,
            widget=forms.Select(attrs={"style": "width: 200px;"}),
        )
        self.fields["sponsor_project"].widget.attrs.update({"class": "customized-form"})
        self.fields["sponsor_project"].label = "Select Project"
        self.fields["sponsor_project"].widget.attrs.update(
            {"name": "sponsor_project", "id": "sponsor_project"}
        )
        quarter_choices = [
            ("0", "---select---"),
        ] + list(QUARTER_CHOICES)
        self.fields["sponsor_quarter"] = forms.ChoiceField(
            choices=quarter_choices,
            widget=forms.Select(attrs={"style": "width: 200px;"}),
        )
        self.fields["sponsor_quarter"].widget.attrs.update({"class": "customized-form"})
        self.fields["sponsor_quarter"].label = "Select Quarter"
        self.fields["sponsor_quarter"].widget.attrs.update(
            {"name": "sponsor_quarter", "id": "sponsor_quarter"}
        )


HOUSEHOLDS_FORMAT = (
    'Enter the household numbers as a list, with double quotes around a number that has a letter, '
    'e.g. [415, "565A"].'
)


class InvoiceItemsForm(forms.ModelForm):
    class Meta:
        model = InvoiceItems
        fields = "__all__"
        error_messages = {"household_numbers": {"invalid": HOUSEHOLDS_FORMAT}}
        help_texts = {"household_numbers": HOUSEHOLDS_FORMAT}

    def clean_household_numbers(self):
        households = self.cleaned_data.get("household_numbers")
        if not isinstance(households, list):
            raise forms.ValidationError(HOUSEHOLDS_FORMAT)
        stored, refused = [], []
        for number in households:
            try:
                stored.append(stored_household_number(number))
            except ValueError:
                refused.append(json.dumps(number))
        if refused:
            raise forms.ValidationError("Not a household number: %s. %s" % (", ".join(refused), HOUSEHOLDS_FORMAT))
        return stored

    def clean(self):
        cleaned = super().clean()
        slum, material = cleaned.get("slum"), cleaned.get("material_type")
        households = cleaned.get("household_numbers")
        if slum and material and households:
            for other, houses in repeated_households(slum, material, households, self.instance.pk):
                self.add_error("household_numbers", "Household numbers %s already have %s on invoice %s." % (
                    ", ".join(houses), material, other.invoice))
        return cleaned


class InvoiceItemsFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        invoice = self.instance
        total = sum(
            item_total(form.cleaned_data.get("household_numbers"), form.cleaned_data.get("quantity"),
                       form.cleaned_data.get("rate"), form.cleaned_data.get("tax"))
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get("DELETE")
        )
        charges = sum(getattr(invoice, name) or 0 for name in ("loading_unloading_charges", "transport_charges", "roundoff"))
        if total + charges < 0:
            raise forms.ValidationError("The final total of the invoice cannot be negative.")
        repeated = self.repeated_between_lines()
        if repeated:
            raise forms.ValidationError(
                "Household numbers %s are on more than one line of the same material and slum." % ", ".join(repeated)
            )

    def repeated_between_lines(self):
        """Houses that two lines of this invoice list for the same slum and material."""
        first_line, repeated = {}, []
        for form in self.forms:
            data = form.cleaned_data
            if not data or data.get("DELETE") or not data.get("slum") or not data.get("material_type"):
                continue
            for house in {household_key(number) for number in household_list(data.get("household_numbers"))}:
                key = (data["slum"].pk, data["material_type"].pk, house)
                if first_line.setdefault(key, form) is not form and house not in repeated:
                    repeated.append(house)
        return repeated
