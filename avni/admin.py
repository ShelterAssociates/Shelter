import threading

from django import forms
from django.contrib import admin
from django.forms.models import BaseInlineFormSet
from django.utils.html import format_html, format_html_join

from . import filter_menu, filter_rules
from .models import (
    AvniAppRelease,
    AvniFilterMenuItem,
    AvniFilterPreset,
    AvniFilterPresetItem,
    AvniFilterPresetScope,
    AvniForm,
    AvniFormMapping,
    AvniFormQuestion,
    AvniMapFilter,
    AvniStageFilter,
    AvniFollowUpRule,
    AvniRuleFilter,
    AvniRuleFilterRow,
    MissingSheetDate,
)
from utils.dated import DatedAdminMixin


class AvniFormMappingInline(admin.TabularInline):
    model = AvniFormMapping
    extra = 0
    can_delete = False
    readonly_fields = ("uuid", "subject_type", "program", "encounter_type", "is_active")


@admin.register(AvniForm)
class AvniFormAdmin(admin.ModelAdmin):
    list_display = ("name", "form_type", "shows_map", "is_active", "fetched_on", "question_count")
    list_editable = ("shows_map",)
    list_filter = ("form_type", "shows_map", "is_active")
    search_fields = ("name", "uuid")
    readonly_fields = ("uuid", "name", "form_type", "fetched_on", "is_active", "definition")
    inlines = [AvniFormMappingInline]

    def has_add_permission(self, request):
        return False

    def question_count(self, form):
        return form.questions.filter(is_active=True).count()


@admin.register(AvniFormQuestion)
class AvniFormQuestionAdmin(admin.ModelAdmin):
    list_display = ("question_name", "concept_name", "data_type", "is_multi_select", "is_mandatory", "form", "is_active")
    list_filter = ("data_type", "is_active", "form")
    search_fields = ("question_name", "concept_name", "concept_uuid")
    readonly_fields = tuple(f.name for f in AvniFormQuestion._meta.fields)
    actions = ["show_on_map"]

    def has_add_permission(self, request):
        return False

    def show_on_map(self, request, queryset):
        coded = queryset.filter(data_type="Coded").exclude(concept_uuid="")
        created = 0
        for question in coded.order_by("display_order"):
            _, was_created = AvniMapFilter.objects.get_or_create(
                concept_uuid=question.concept_uuid, defaults={"question": question, "order": question.display_order}
            )
            created += was_created
        skipped = queryset.count() - coded.count()
        self.message_user(request, "{} map filter(s) added, {} already present, {} skipped (not coded).".format(
            created, coded.count() - created, skipped))

    show_on_map.short_description = "Show selected concepts as map filters"
    show_on_map.allowed_permissions = ("map_filter",)

    def has_map_filter_permission(self, request):
        return request.user.has_perm("avni.add_avnimapfilter")


@admin.register(AvniMapFilter)
class AvniMapFilterAdmin(DatedAdminMixin, admin.ModelAdmin):
    list_display = ("concept_name", "form_name", "order", "is_active")
    list_editable = ("order", "is_active")
    search_fields = ("concept_name", "concept_uuid")
    autocomplete_fields = ("question",)
    fields = ("question", "order", "is_active", "concept_uuid")
    readonly_fields = ("concept_uuid",)

    def form_name(self, map_filter):
        return map_filter.question.form.name


@admin.register(AvniFormMapping)
class AvniFormMappingAdmin(admin.ModelAdmin):
    """Read-only catalog of the synced forms; the preset screens pick from here."""

    list_display = ("subject_type", "program", "encounter_type", "form", "is_active")
    list_filter = ("subject_type", "program", "is_active", "form__form_type")
    search_fields = ("subject_type", "program", "encounter_type", "form__name")
    readonly_fields = tuple(f.name for f in AvniFormMapping._meta.fields)

    def has_add_permission(self, request):
        return False


class AvniStageFilterInline(admin.TabularInline):
    model = AvniStageFilter
    extra = 0
    autocomplete_fields = ("question",)


class AvniFilterPresetItemInline(admin.TabularInline):
    model = AvniFilterPresetItem
    fk_name = "preset"
    extra = 0
    autocomplete_fields = ("mapping", "anchor_question")
    raw_id_fields = ("pairs_with",)
    fields = ("mapping", "label", "show_as_filter", "is_required", "anchor_question", "rollup",
              "pairs_with", "default_window", "filled_color", "absent_color", "order")


class AvniFilterPresetScopeInline(admin.TabularInline):
    model = AvniFilterPresetScope
    extra = 0
    raw_id_fields = ("city", "slum")
    verbose_name_plural = "Scopes (a city row covers every slum of that city)"


@admin.register(AvniFilterPreset)
class AvniFilterPresetAdmin(DatedAdminMixin, admin.ModelAdmin):
    list_display = ("name", "version", "is_active", "form_count", "required_count", "created_on")
    list_filter = ("is_active",)
    search_fields = ("name", "notes")
    autocomplete_fields = ("occupancy_question",)
    inlines = [AvniFilterPresetItemInline, AvniFilterPresetScopeInline]
    actions = ["copy_as_next_version", "fill_filter_menu"]

    def form_count(self, preset):
        return preset.items.count()

    def required_count(self, preset):
        return preset.items.filter(is_required=True).count()

    def copy_as_next_version(self, request, queryset):
        for preset in queryset:
            filter_menu.copy_preset(preset)
        self.message_user(request, "Copied {} preset(s) as a new, switched-off version.".format(queryset.count()))

    def fill_filter_menu(self, request, queryset):
        for preset in queryset:
            added = filter_menu.sync_menu(preset)
            self.message_user(request, "{}: {} line(s) added to its filter menu, {} in all.".format(
                preset, added, preset.menu_items.count()))

    fill_filter_menu.short_description = "Fill the filter menu (adds any filter it does not list yet)"

    copy_as_next_version.short_description = "Copy as the next version (switched off)"


@admin.register(AvniFilterPresetItem)
class AvniFilterPresetItemAdmin(DatedAdminMixin, admin.ModelAdmin):
    """The screen for switching a form's filter on or off and marking it required."""

    list_display = ("display_label", "preset", "subject_type", "program", "encounter_type",
                    "show_as_filter", "is_required", "order")
    list_editable = ("show_as_filter", "is_required", "order")
    list_filter = ("preset", "show_as_filter", "is_required", "mapping__subject_type", "mapping__program")
    search_fields = ("label", "mapping__subject_type", "mapping__program", "mapping__encounter_type")
    autocomplete_fields = ("mapping", "anchor_question")
    raw_id_fields = ("pairs_with",)
    inlines = [AvniStageFilterInline]

    def get_queryset(self, request):
        return super(AvniFilterPresetItemAdmin, self).get_queryset(request).select_related(
            "preset", "mapping", "mapping__form")

    def subject_type(self, item):
        return item.mapping.subject_type

    def program(self, item):
        return item.mapping.program

    def encounter_type(self, item):
        return item.mapping.encounter_type


@admin.register(AvniAppRelease)
class AvniAppReleaseAdmin(admin.ModelAdmin):
    list_display = ("min_version", "latest_version", "is_active", "created_on")
    list_filter = ("is_active",)
    fields = ("min_version", "latest_version", "message", "is_active")


@admin.register(MissingSheetDate)
class MissingSheetDateAdmin(admin.ModelAdmin):
    """Read only: the nightly check adds a house and takes it off once the mastersheet has its dates."""

    list_display = ("slum", "household_number", "dates", "encounter_type", "found_on")
    list_filter = ("encounter_type", "found_on")
    list_select_related = ("slum",)
    search_fields = ("household_number", "slum__name", "record_uuid")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AvniFollowUpRule)
class AvniFollowUpRuleAdmin(DatedAdminMixin, admin.ModelAdmin):
    """When a repeated visit may stop, e.g. the menstrual cup follow-up. Sent to the app with the preset."""

    list_display = ("label", "item", "question", "done_after", "stop_after", "is_active")
    list_filter = ("is_active", "item__preset")
    raw_id_fields = ("item", "starts_with")
    autocomplete_fields = ("question",)


RULE_HELP = (
    ("Answer", '"Do you have a toilet at home?" is "No"'),
    ("Several answers", '"Type of structure occupancy_1" is one of "Locked house", "Shop"'),
    ("Not that answer (also true when not answered)", '"Whether toilet is Completed?" is not "Yes"'),
    ("Answered or not", '"Do you have a toilet at home?" is answered   /   is not answered'),
    ("Number", '"Number of household members" is more than 5   (also: is at least, is less than, is at most, is 5)'),
    ("Date", '"Date of agreement" is before 2026-04-01   /   is after 2026-04-01   /   is in the last 30 days   /   is more than 30 days ago'),
    ("Form filled or not", 'form "Toilet (old form)" is filled   /   is not filled'),
    ("When a form was filled", 'form "Water" filled in the last 30 days   (also: filled before, filled after, filled more than 30 days ago)'),
    ("Stage", 'stage of "Toilet (new form)" is "Phase 1 material"   /   has reached "Toilet complete"   /   has not reached "Toilet complete"'),
    ("Follow-up", 'follow-up "Cup follow-up" is "Take cup back"   /   is one of "Follow-up due", "Follow-up overdue"'),
)


def rule_help():
    return format_html(
        "<p>Each legend row is one colour on the map. In <b>When</b>, write one condition per line; a house must meet "
        "<b>every</b> line of a row. Rows are tried from the lowest order, and a house is counted under the <b>first</b> "
        "row it meets. Leave <b>When</b> blank on the last row to catch every house left over. To say "
        "<i>this or that</i>, give two rows the same label and colour.</p>"
        "<p>Names go in double quotes, spelled as on the AVNI form or as the preset names the form. "
        "Only household questions can be used, not questions asked of each member.</p>"
        "<table>{}</table>",
        format_html_join("", "<tr><td>{}</td><td><code>{}</code></td></tr>", RULE_HELP),
    )


class RuleRowFormSet(BaseInlineFormSet):
    """Reads every row's conditions against the filter's preset, so a mistake is shown on the row and nothing is saved."""

    def clean(self):
        super(RuleRowFormSet, self).clean()
        preset = getattr(self.instance, "preset", None) if self.instance.preset_id else None
        if preset is None:
            return
        context = filter_rules.Context(preset)
        for form in self.forms:
            data = getattr(form, "cleaned_data", None)
            # A row of a filter that already exists was read by the row itself (AvniRuleFilterRow.clean).
            if not data or data.get("DELETE") or form.errors:
                continue
            try:
                filter_rules.compile_rule(data.get("when", ""), preset, context)
            except filter_rules.RuleError as problem:
                form.add_error("when", str(problem))


class AvniRuleFilterRowInline(admin.TabularInline):
    model = AvniRuleFilterRow
    formset = RuleRowFormSet
    extra = 1
    fields = ("order", "label", "color", "when")

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == "when":
            kwargs["widget"] = forms.Textarea(attrs={"rows": 4, "cols": 80, "style": "font-family: monospace"})
        return super(AvniRuleFilterRowInline, self).formfield_for_dbfield(db_field, request, **kwargs)


@admin.register(AvniRuleFilter)
class AvniRuleFilterAdmin(DatedAdminMixin, admin.ModelAdmin):
    """A filter the team defines itself from conditions; the phone works it out from its own AVNI data."""

    list_display = ("label", "preset", "is_active", "row_count", "state")
    list_filter = ("is_active", "preset")
    search_fields = ("label", "notes")
    inlines = [AvniRuleFilterRowInline]

    def get_fieldsets(self, request, obj=None):
        return (
            (None, {"fields": ("preset", "label", "is_active", "notes")}),
            ("How to write the conditions", {"fields": (), "description": rule_help()}),
        )

    def row_count(self, rule_filter):
        return rule_filter.rows.count()

    row_count.short_description = "legend rows"

    def state(self, rule_filter):
        if not rule_filter.is_active:
            return "Switched off"
        problems = filter_rules.problems_of(rule_filter)
        if problems:
            return "NOT sent: " + " | ".join(problems)
        preset = rule_filter.preset
        if not preset.is_active:
            return "Ready, but its preset is switched off"
        if not preset.scopes.exists():
            return "Ready, but its preset is not given to any city or slum"
        return "Sent to phones"


CURRENT_KEYS = threading.local()


@admin.register(AvniFilterMenuItem)
class AvniFilterMenuItemAdmin(DatedAdminMixin, admin.ModelAdmin):
    """The app's "Colour houses by" list, top to bottom. Change the order numbers, names and headings here.

    Lines are added by the server (preset action "Fill the filter menu", or as a filter is saved),
    so there is nothing to add by hand; untick "show" to hide a filter, or delete a line whose
    filter no longer exists.
    """

    list_display = ("description", "order", "label", "heading", "is_active", "preset", "exists")
    list_editable = ("order", "label", "heading", "is_active")
    list_filter = ("preset", "is_active", "heading")
    search_fields = ("description", "label", "heading")
    ordering = ("preset", "order", "id")
    list_per_page = 200
    fields = ("preset", "description", "key", "order", "label", "heading", "is_active")
    readonly_fields = ("preset", "description", "key")

    def has_add_permission(self, request):
        return False

    def get_queryset(self, request):
        return super(AvniFilterMenuItemAdmin, self).get_queryset(request).select_related("preset")

    def changelist_view(self, request, extra_context=None):
        # The admin object is shared by every request and thread, so what one list page works out
        # is kept per thread and dropped when the page is done.
        CURRENT_KEYS.by_preset = {}
        try:
            return super(AvniFilterMenuItemAdmin, self).changelist_view(request, extra_context)
        finally:
            CURRENT_KEYS.by_preset = None

    def exists(self, line):
        cache = getattr(CURRENT_KEYS, "by_preset", None)
        if cache is None:
            return line.key in {key for key, _ in filter_menu.candidates(line.preset)}
        if line.preset_id not in cache:
            cache[line.preset_id] = {key for key, _ in filter_menu.candidates(line.preset)}
        return line.key in cache[line.preset_id]

    exists.boolean = True
    exists.short_description = "filter exists"
