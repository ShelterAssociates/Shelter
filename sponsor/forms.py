import json
import os

from django import forms
from django.core.files.uploadedfile import UploadedFile
from django.forms.models import BaseInlineFormSet
from django.urls import reverse

from utils.uploads import validate_document, validate_image, validate_zip
from verification.services import readiness

from .models import ProjectDocuments, ProjectImages, Sponsor, SponsorProjectDetails, SponsorProjectDetailsSubFields

# What the protected view will serve. Wider than the upload rule (PDF/JPG/JPEG/PNG)
# so the older .ppt document keeps downloading; active types never appear here.
SERVED_DOCUMENT_EXTENSIONS = ["pdf", "jpg", "jpeg", "png", "ppt", "pptx", "doc", "docx"]
SERVED_IMAGE_EXTENSIONS = ["jpg", "jpeg", "jfif", "png"]


class _Link:
    def __init__(self, url, label):
        self.url = url
        self.label = label

    def __str__(self):
        return self.label


class ProtectedFileInput(forms.ClearableFileInput):
    """Links the current file to the login-checked view instead of /media/."""

    protected_url = None

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        if self.protected_url and context["widget"]["is_initial"]:
            context["widget"]["value"] = _Link(self.protected_url, os.path.basename(str(value)))
        return context


class _ProtectedFileForm(forms.ModelForm):
    file_field = None
    kind = None
    validator = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        widget = ProtectedFileInput()
        if self.instance.pk:
            widget.protected_url = reverse("sponsor_project_file", args=[self.kind, self.instance.pk])
        self.fields[self.file_field].widget = widget

    def clean(self):
        cleaned = super().clean()
        upload = cleaned.get(self.file_field)
        if isinstance(upload, UploadedFile):
            try:
                type(self).validator(upload)
            except forms.ValidationError as error:
                self.add_error(self.file_field, error)
        return cleaned


class ProjectDocumentForm(_ProtectedFileForm):
    file_field = "document"
    kind = "document"
    validator = validate_document

    class Meta:
        model = ProjectDocuments
        fields = "__all__"


class ProjectImageForm(_ProtectedFileForm):
    file_field = "image"
    kind = "image"
    validator = validate_image

    class Meta:
        model = ProjectImages
        fields = "__all__"


class SponsorForm(forms.ModelForm):
    class Meta:
        model = Sponsor
        fields = "__all__"

    def clean_logo(self):
        upload = self.cleaned_data.get("logo")
        if isinstance(upload, UploadedFile):
            validate_image(upload)
        return upload


def as_list(codes):
    if isinstance(codes, str):
        try:
            codes = json.loads(codes)
        except ValueError:
            return []
    return codes if isinstance(codes, list) else []


def added_codes(model, pk, codes, slum_id=None):
    """Household codes in `codes` that the saved row does not hold yet; every code when the row moves to another slum."""
    saved = model.objects.filter(pk=pk).first() if pk else None
    if saved is not None and slum_id is not None and getattr(saved, "slum_id", slum_id) != slum_id:
        saved = None
    before = {str(code) for code in as_list(saved.household_code)} if saved is not None else set()
    return [str(code) for code in as_list(codes) if str(code) not in before]


def held_back(slum, codes):
    """(readiness of the added households, the refusal text when the city's donor rule blocks them)."""
    checked = readiness.check(slum, codes)
    held = readiness.not_ready(checked)
    return checked, readiness.refusal(held) if held and readiness.rule_for(slum) == "block" else ""


class SponsorProjectDetailsForm(forms.ModelForm):
    """Households added to a donor must have passed data verification where the city's rule says so."""

    class Meta:
        model = SponsorProjectDetails
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        self.checked = {}
        slum = cleaned.get("slum")
        codes = added_codes(SponsorProjectDetails, self.instance.pk, cleaned.get("household_code"), slum.pk if slum else None)
        if slum and codes:
            self.checked, refusal = held_back(slum, codes)
            if refusal:
                self.add_error("household_code", refusal)
        return cleaned


class SponsorProjectDetailsSubFieldsFormSet(BaseInlineFormSet):
    """The same check for the quarter rows under a sponsor project."""

    def clean(self):
        super().clean()
        self.checked = {}
        slum = self.instance.slum if self.instance.slum_id else None
        if slum is None:
            return
        codes = []
        for form in self.forms:
            data = getattr(form, "cleaned_data", {})
            if not data.get("DELETE"):
                codes += added_codes(SponsorProjectDetailsSubFields, form.instance.pk, data.get("household_code"))
        self.checked, refusal = held_back(slum, codes)
        if refusal:
            raise forms.ValidationError(refusal)


class SponsorProjectDetailsSubFieldsForm(forms.ModelForm):
    class Meta:
        model = SponsorProjectDetailsSubFields
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        widget = ProtectedFileInput()
        if self.instance.pk:
            widget.protected_url = reverse("sponsor_ff_report_zip", args=[self.instance.pk])
        self.fields["zip_file"].widget = widget

    def clean_zip_file(self):
        upload = self.cleaned_data.get("zip_file")
        if isinstance(upload, UploadedFile):
            validate_zip(upload)
        return upload
