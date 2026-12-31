from django import forms
from django.contrib import admin
from .models import (
    Deliverable,
    WorkProgressParameter,
    BeneficiaryIndicator,
    SponsorProjectReportDetails,
    SponsorProjectDeliverable,
    SponsorProjectMonthlyReportDetails,
    SponsorProjectMonthlyWorkProgress,
    SponsorProjectMonthlyBeneficiaryValue,
    SponsorProjectMonthlyDeliverableAchievement,
    SponsorProjectMonthlyPhoto,
    DonorCardEvent,
)

from django.db.models import Model

from reports.services import donor_card, donor_figures, donor_history
from reports.services.monthly_report_service import (
    initialize_beneficiary_values,
    initialize_deliverables,
    initialize_monthly_work_progress,
)
from utils.validators import PlainTextAdminMixin, contains_markup
from utils.dated import DatedAdminMixin

# =================================================
# HISTORY: changes made on these screens are logged like those made in the donor card editor
# =================================================

EVENT_KINDS = {"value": "number", "remarks": "remarks", "caption": "caption", "image": "photo", "status": "status"}
FIELD_KINDS = {
    SponsorProjectMonthlyWorkProgress: ("work", ("parameter", "location")),
    SponsorProjectMonthlyBeneficiaryValue: ("beneficiary", ("indicator",)),
    SponsorProjectMonthlyDeliverableAchievement: ("deliverable", ("deliverable",)),
}


def month_of(obj):
    return obj if isinstance(obj, SponsorProjectMonthlyReportDetails) else getattr(obj, "monthly_report", None)


def project_of(obj):
    month = month_of(obj)
    return month.project_report if month else obj if isinstance(obj, SponsorProjectReportDetails) else getattr(
        obj, "project_report", None)


def label_of(obj, name):
    kind, parts = FIELD_KINDS.get(type(obj), ("", ()))
    if parts:
        return " · ".join(str(getattr(obj, part)) for part in parts)
    what = obj._meta.get_field(name).verbose_name
    if isinstance(obj, SponsorProjectDeliverable):
        return "%s · %s" % (str(what).capitalize(), obj.deliverable.name)
    if isinstance(obj, (Deliverable, WorkProgressParameter, BeneficiaryIndicator)):
        return "%s · %s (every project)" % (obj.name, what)
    return "%s · %s" % (obj._meta.verbose_name, obj._meta.get_field(name).verbose_name)


def shown(value, field=None):
    """A field's value as the history shows it; rows by their names, choices by their words."""
    if value is None:
        return ""
    if field is not None and field.is_relation and not field.many_to_many and not isinstance(value, Model):
        return str(field.related_model.objects.filter(pk=value).first() or value)
    if field is not None and field.choices:
        return str(dict(field.flatchoices).get(value, value))
    if hasattr(value, "__iter__") and not isinstance(value, (str, bytes)) and not hasattr(value, "name"):
        return "; ".join(str(item) for item in value)
    return str(value)


def log_form(request, form):
    """One history line for each field a saved admin form changed."""
    obj = form.instance
    for name in form.changed_data:
        kind, _ = FIELD_KINDS.get(type(obj), ("", ()))
        field = obj._meta.get_field(name)
        donor_history.log(
            project_of(obj), EVENT_KINDS.get(name, "setting"), request.user, month_of(obj), source="admin",
            field="%s:%d" % (kind, obj.pk) if kind and name == "value" else "", label=label_of(obj, name),
            before=shown(form.initial.get(name), field), after=shown(form.cleaned_data.get(name), field))


def log_deleted(request, obj):
    # A deleted month or project keeps its history; the link to it is only an id by then.
    donor_history.log(
        project_of(obj), EVENT_KINDS["value"] if type(obj) in FIELD_KINDS else "setting", request.user, month_of(obj),
        source="admin", label="Deleted · %s" % obj, before=getattr(obj, "value", ""))


def card_changed(request, obj, names=()):
    """What the editor does after a change to a card: the month is a draft again, open editors must reload, and a
    changed number loses its tick. A status set by hand on this screen stays as it was set."""
    month = month_of(obj)
    if month is None or month.pk is None:
        return
    if type(obj) in FIELD_KINDS:
        donor_figures.untick(month, [donor_figures.line_of(FIELD_KINDS[type(obj)][0], obj)], request.user,
                             "The number on the card was changed", source="admin")
    if "status" not in names:
        donor_card.mark_draft(month, request.user)


class CardForm(forms.ModelForm):
    """The card's limits on the admin screens too. Only what was changed is looked at, so a row saved before a limit
    can still be opened and saved."""

    def clean(self):
        cleaned = super().clean()
        if isinstance(cleaned.get("remarks"), str):
            cleaned["remarks"] = donor_card.clean_remarks(cleaned["remarks"])
            # Browsers send other line ends than the editor stores: that alone is no change.
            if "remarks" in self.changed_data and cleaned["remarks"] == donor_card.clean_remarks(
                    self.initial.get("remarks")):
                self.changed_data.remove("remarks")
        for name in self.changed_data:
            value, problem = cleaned.get(name), ""
            if name in ("value", "target_value") and value is not None and donor_card.whole_number(value) is None:
                problem = donor_card.NUMBER_PROBLEM % "This number"
            elif name == "caption" and isinstance(value, str):
                problem = donor_card.text_problem("Photo caption", value, donor_card.CAPTION_LIMIT) if len(
                    value) > donor_card.CAPTION_LIMIT else ""
            elif name == "remarks" and isinstance(value, str):
                problem = donor_card.remarks_problem(value)
            elif name == "name" and isinstance(value, str) and not contains_markup(value):  # PlainTextAdminMixin says that
                problem = donor_card.text_problem("Name", value, donor_card.NAME_LIMITS["parameter"])
            if problem:
                self.add_error(name, problem)
        return cleaned


class LoggedAdminMixin:
    """Writes the donor card history for saves and deletes, inline rows included, in the save's own transaction."""

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        log_form(request, form)
        if form.changed_data:
            card_changed(request, obj, form.changed_data)

    def save_formset(self, request, form, formset, change):
        super().save_formset(request, form, formset, change)
        rows = [row for row in formset.forms
                if row.has_changed() and row not in formset.deleted_forms and row.instance.pk]
        for row in rows:
            log_form(request, row)
        for obj in formset.deleted_objects:
            log_deleted(request, obj)
        for obj in [row.instance for row in rows] + list(formset.deleted_objects):
            card_changed(request, obj, form.changed_data)

    def delete_model(self, request, obj):
        log_deleted(request, obj)
        super().delete_model(request, obj)
        if not isinstance(obj, SponsorProjectMonthlyReportDetails):
            card_changed(request, obj)

    def delete_queryset(self, request, queryset):
        rows = list(queryset)
        for obj in rows:
            log_deleted(request, obj)
        super().delete_queryset(request, queryset)
        for obj in rows:
            if not isinstance(obj, SponsorProjectMonthlyReportDetails):
                card_changed(request, obj)


# =================================================
# INLINE CONFIGURATIONS
# =================================================


class SponsorProjectDeliverableInline(admin.TabularInline):
    model = SponsorProjectDeliverable
    form = CardForm
    extra = 1


class SponsorProjectMonthlyWorkProgressInline(admin.TabularInline):
    model = SponsorProjectMonthlyWorkProgress
    form = CardForm
    extra = 0
    autocomplete_fields = ["location"]
    readonly_fields = ("location", "parameter")
    can_delete = True

    def has_add_permission(self, request, obj=None):
        """Rows come from the project's slums × active parameters; location and parameter cannot be picked."""
        return False


class SponsorProjectMonthlyBeneficiaryValueInline(admin.TabularInline):
    model = SponsorProjectMonthlyBeneficiaryValue
    form = CardForm
    extra = 1


class SponsorProjectMonthlyDeliverableAchievementInline(admin.TabularInline):
    model = SponsorProjectMonthlyDeliverableAchievement
    form = CardForm
    extra = 1


class SponsorProjectMonthlyPhotoInline(admin.TabularInline):
    model = SponsorProjectMonthlyPhoto
    form = CardForm
    extra = 1


# =================================================
# PROJECT LEVEL ADMIN
# =================================================


@admin.register(SponsorProjectReportDetails)
class SponsorProjectReportAdmin(LoggedAdminMixin, admin.ModelAdmin):

    list_display = (
        "sponsor_project",
        "start_month",
        "end_month",
    )

    list_filter = ("sponsor_project",)

    filter_horizontal = ("project_locations",)

    exclude = ("card_settings",)

    inlines = [SponsorProjectDeliverableInline]


# =================================================
# MONTHLY LEVEL ADMIN
# =================================================


@admin.register(SponsorProjectMonthlyReportDetails)
class SponsorProjectMonthlyReportAdmin(LoggedAdminMixin, admin.ModelAdmin):

    form = CardForm

    list_display = ("month_display", "project_name", "status")

    list_filter = ("project_report", "month", "status")

    date_hierarchy = "month"

    exclude = ("card_settings",)

    inlines = [
        SponsorProjectMonthlyWorkProgressInline,
        SponsorProjectMonthlyBeneficiaryValueInline,
        SponsorProjectMonthlyDeliverableAchievementInline,
        SponsorProjectMonthlyPhotoInline,
    ]

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Opening a month adds rows for slums, parameters, indicators and deliverables added since."""
        monthly_report = self.get_object(request, object_id)
        if request.method == "GET" and monthly_report is not None:
            initialize_monthly_work_progress(monthly_report)
            initialize_beneficiary_values(monthly_report)
            initialize_deliverables(monthly_report)
        return super().change_view(request, object_id, form_url, extra_context)

    def month_display(self, obj):
        return obj.month.strftime("%b %Y")

    month_display.short_description = "Month"

    def project_name(self, obj):
        return obj.project_report.sponsor_project

    project_name.short_description = "Project"


# =================================================
# MASTER TABLE ADMINS
# =================================================


@admin.register(Deliverable)
class DeliverableAdmin(DatedAdminMixin, LoggedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):

    form = CardForm

    list_display = ("name", "is_active", "rule")

    list_filter = ("is_active",)

    search_fields = ("name",)


@admin.register(WorkProgressParameter)
class WorkProgressParameterAdmin(DatedAdminMixin, LoggedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):

    form = CardForm

    list_display = ("name", "unit", "is_active", "rule")

    list_filter = ("is_active",)

    search_fields = ("name",)


@admin.register(BeneficiaryIndicator)
class BeneficiaryIndicatorAdmin(DatedAdminMixin, LoggedAdminMixin, PlainTextAdminMixin, admin.ModelAdmin):

    form = CardForm

    list_display = ("name", "unit", "is_active", "rule")

    list_filter = ("is_active",)

    search_fields = ("name",)


# =================================================
# OPTIONAL: DIRECT ACCESS ADMINS
# =================================================


@admin.register(SponsorProjectMonthlyWorkProgress)
class SponsorProjectMonthlyWorkProgressAdmin(DatedAdminMixin, LoggedAdminMixin, admin.ModelAdmin):

    form = CardForm

    list_display = ("monthly_report", "location", "parameter", "value")

    list_filter = ("parameter", "location")


@admin.register(SponsorProjectMonthlyBeneficiaryValue)
class SponsorProjectMonthlyBeneficiaryValueAdmin(DatedAdminMixin, LoggedAdminMixin, admin.ModelAdmin):

    form = CardForm

    list_display = ("monthly_report", "indicator", "value")

    list_filter = ("indicator",)


@admin.register(SponsorProjectMonthlyDeliverableAchievement)
class SponsorProjectMonthlyDeliverableAchievementAdmin(DatedAdminMixin, LoggedAdminMixin, admin.ModelAdmin):

    form = CardForm

    list_display = ("monthly_report", "deliverable", "value")

    list_filter = ("deliverable",)


@admin.register(SponsorProjectMonthlyPhoto)
class SponsorProjectMonthlyPhotoAdmin(LoggedAdminMixin, admin.ModelAdmin):

    form = CardForm

    list_display = ("monthly_report", "uploaded_at")


# =================================================
# HISTORY: READ ONLY
# =================================================


@admin.register(DonorCardEvent)
class DonorCardEventAdmin(admin.ModelAdmin):
    """Every line of the donor cards' history, unjoined. Nobody can add, change or delete one here."""

    list_display = ("at", "who", "kind", "label", "before", "after", "reason", "source", "version")
    list_filter = ("kind", "source")
    search_fields = ("who", "label")
    date_hierarchy = "at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
