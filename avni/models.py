"""Cached AVNI form definitions: which forms exist, what they are for, what they ask."""

from colorfield.fields import ColorField
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone
from jsonfield import JSONField
from utils.dated import Dated, Updated

# Form types the console offers for bulk update; cancellation/exit forms are not.
FORM_TYPES = (
    ("IndividualProfile", "Subject registration"),
    ("ProgramEnrolment", "Program enrolment"),
    ("ProgramEncounter", "Program encounter"),
    ("Encounter", "Encounter"),
)


class AvniForm(models.Model):
    uuid = models.CharField(max_length=100, unique=True)
    name = models.CharField(max_length=300)
    form_type = models.CharField(max_length=60, choices=FORM_TYPES)
    definition = JSONField(null=True, blank=True)
    fetched_on = models.DateTimeField(default=timezone.now)
    is_active = models.BooleanField(default=True)
    shows_map = models.BooleanField(
        default=False, verbose_name="opens the slum map",
        help_text="Subject registration forms only: the app picks the structure on the map before this form.")

    class Meta:
        ordering = ("name",)
        verbose_name = "AVNI form"

    def __str__(self):
        return "{} ({})".format(self.name, self.get_form_type_display())


class AvniFormMapping(models.Model):
    """Which subject type (and program / encounter type) a form belongs to."""

    uuid = models.CharField(max_length=100, unique=True)
    form = models.ForeignKey(AvniForm, on_delete=models.CASCADE, related_name="mappings")
    subject_type = models.CharField(max_length=300)
    program = models.CharField(max_length=300, blank=True)
    encounter_type = models.CharField(max_length=300, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("subject_type", "program", "encounter_type")
        verbose_name = "AVNI form mapping"

    def __str__(self):
        parts = [self.subject_type, self.program, self.encounter_type]
        return " / ".join(part for part in parts if part) + " -> " + self.form.name


class AvniFormQuestion(models.Model):
    """One question of a form: the name the team sees and the concept name AVNI needs."""

    form = models.ForeignKey(AvniForm, on_delete=models.CASCADE, related_name="questions")
    uuid = models.CharField(max_length=100)
    parent_uuid = models.CharField(max_length=100, blank=True, help_text="Form element uuid of the question group this belongs to")
    group_name = models.CharField(max_length=300, blank=True)
    question_name = models.CharField(max_length=500)
    concept_name = models.CharField(max_length=500)
    concept_uuid = models.CharField(max_length=100, blank=True)
    data_type = models.CharField(max_length=60)
    is_multi_select = models.BooleanField(default=False)
    answers = JSONField(null=True, blank=True)
    is_mandatory = models.BooleanField(default=False)
    display_order = models.FloatField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("form", "uuid")
        ordering = ("form", "display_order", "id")
        verbose_name = "AVNI form question"

    def __str__(self):
        return "{} -> {}".format(self.question_name, self.concept_name)


class AvniMapFilter(Dated):
    """A coded concept the mobile map offers as a household filter, picked from the cached AVNI form questions."""

    question = models.ForeignKey(
        AvniFormQuestion, on_delete=models.PROTECT, related_name="map_filters",
        limit_choices_to={"data_type": "Coded", "is_active": True}, verbose_name="concept",
    )
    concept_uuid = models.CharField(max_length=100, unique=True, editable=False)
    concept_name = models.CharField(max_length=500, editable=False)
    order = models.FloatField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("order", "concept_name")
        verbose_name = "Map filter"

    def save(self, *args, **kwargs):
        self.concept_uuid = self.question.concept_uuid
        self.concept_name = self.question.concept_name
        super(AvniMapFilter, self).save(*args, **kwargs)

    def __str__(self):
        return self.concept_name


# The prefix of a filter id, per form type; the app keys its per-household records by it.
FILTER_KIND = {
    "IndividualProfile": "reg",
    "ProgramEnrolment": "enrol",
    "ProgramEncounter": "penc",
    "Encounter": "enc",
}
DATE_QUESTION = {"data_type__in": ("Date", "DateTime"), "is_active": True}
WINDOW_CHOICES = (("overall", "Overall"), ("current_fy", "Current financial year"))
ROLLUP_CHOICES = (("household", "The household itself"), ("member", "The household's members"))
STAGE_KINDS = (("progress", "Progress"), ("cancelled", "Cancelled"))


class AvniFilterPreset(Updated):
    """A named, versioned set of form filters the mobile map offers, assigned to cities and slums."""

    name = models.CharField(max_length=200)
    version = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    created_on = models.DateTimeField(default=timezone.now)
    occupancy_question = models.ForeignKey(
        AvniFormQuestion, on_delete=models.PROTECT, null=True, blank=True, related_name="occupancy_presets",
        limit_choices_to={"data_type": "Coded", "is_active": True}, verbose_name="occupancy question",
        help_text="Coded question saying what the structure is. Forms are only expected for the answers below.",
    )
    occupied_answers = JSONField(
        null=True, blank=True, verbose_name="occupied answers",
        help_text='The answers that count as occupied, e.g. ["Occupied house"]. Blank expects every structure to be filled.',
    )
    offer_filled_by = models.BooleanField(
        default=True, verbose_name='offer "filled by" filters',
        help_text="Adds one 'filled by' filter per required form, showing which login filled it. Off keeps the list short.",
    )

    class Meta:
        unique_together = ("name", "version")
        ordering = ("name", "-version")
        verbose_name = "Map filter preset"

    def __str__(self):
        return "{} v{}".format(self.name, self.version)


class AvniFilterPresetItem(Dated):
    """One form of a preset: offered as a filled/absent filter, counted for completeness, or both."""

    preset = models.ForeignKey(AvniFilterPreset, on_delete=models.CASCADE, related_name="items")
    mapping = models.ForeignKey(
        AvniFormMapping, on_delete=models.PROTECT, related_name="preset_items",
        limit_choices_to={"is_active": True}, verbose_name="form",
    )
    label = models.CharField(max_length=200, blank=True, help_text="Blank uses the encounter, program or subject type name.")
    show_as_filter = models.BooleanField(default=True, verbose_name="offer as a filter")
    is_required = models.BooleanField(default=False, verbose_name="required for completeness")
    anchor_question = models.ForeignKey(
        AvniFormQuestion, on_delete=models.PROTECT, null=True, blank=True, related_name="anchored_items",
        limit_choices_to=DATE_QUESTION, verbose_name="date question",
        help_text="The date a date filter compares against. Blank uses the encounter's own date.",
    )
    rollup = models.CharField(max_length=20, choices=ROLLUP_CHOICES, default="household")
    pairs_with = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="paired_from",
        help_text="The follow-up form, e.g. the post-impact form of a pre-impact form.",
    )
    default_window = models.CharField(max_length=20, choices=WINDOW_CHOICES, default="overall")
    filled_color = ColorField(default="#1F8A4C")
    absent_color = ColorField(default="#C0392B")
    order = models.FloatField(default=0)

    class Meta:
        unique_together = ("preset", "mapping")
        ordering = ("preset", "order", "id")
        verbose_name = "Preset form"

    @property
    def filter_id(self):
        mapping = self.mapping
        parts = [FILTER_KIND.get(mapping.form.form_type, "form"), mapping.subject_type, mapping.program, mapping.encounter_type]
        return ":".join(part for part in parts if part)

    @property
    def display_label(self):
        mapping = self.mapping
        return self.label or mapping.encounter_type or mapping.program or mapping.subject_type

    def __str__(self):
        return self.display_label


class AvniStageFilter(Dated):
    """A stage of a form's progress, read from one of its date questions (the toilet construction phases)."""

    item = models.ForeignKey(AvniFilterPresetItem, on_delete=models.CASCADE, related_name="stages")
    label = models.CharField(max_length=200)
    question = models.ForeignKey(
        AvniFormQuestion, on_delete=models.PROTECT, related_name="stage_filters",
        limit_choices_to=DATE_QUESTION, verbose_name="date question",
    )
    kind = models.CharField(max_length=20, choices=STAGE_KINDS, default="progress")
    color = ColorField(default="#F0A30A")
    order = models.FloatField(default=0)

    class Meta:
        ordering = ("item", "order", "id")
        verbose_name = "Preset stage"

    def __str__(self):
        return self.label


class AvniFollowUpRule(Dated):
    """When a repeated visit may stop: enough good answers in a row finishes it, too many bad ones ends it.

    The menstrual cup follow-up is the first: two visits running that say the cup was used and no
    more are needed; three that say it was not and the cup is taken back.
    """

    item = models.ForeignKey(
        AvniFilterPresetItem, on_delete=models.CASCADE, related_name="follow_up_rules", verbose_name="follow-up form",
        help_text="The visit that is repeated, e.g. Menstrual hygiene Follow-up.",
    )
    label = models.CharField(max_length=200, help_text="The filter's name on the map, e.g. Cup follow-up.")
    question = models.ForeignKey(
        AvniFormQuestion, on_delete=models.PROTECT, related_name="follow_up_rules",
        limit_choices_to={"data_type": "Coded", "is_active": True},
        help_text="The question each visit answers, e.g. Did you use cup in the previous menstruation?",
    )
    positive_answers = JSONField(
        default=list, verbose_name="good answers", help_text='The answers that count as going well, e.g. ["Yes"].')
    done_after = models.PositiveSmallIntegerField(
        default=2, verbose_name="finished after", help_text="This many good answers in a row and no more visits are needed.")
    stop_after = models.PositiveSmallIntegerField(
        default=3, verbose_name="stopped after", help_text="This many other answers in total and the work is stopped.")
    stop_label = models.CharField(max_length=100, default="Take cup back", help_text="Shown in red on the map.")
    done_label = models.CharField(max_length=100, default="Done - using")
    starts_with = models.ForeignKey(
        AvniFilterPresetItem, on_delete=models.SET_NULL, null=True, blank=True, related_name="started_rules",
        help_text="Only those with this form are followed up, from its date question, e.g. the enrolment and its cup date.",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("item", "id")
        verbose_name = "Follow-up rule"

    def __str__(self):
        return self.label


class AvniRuleFilter(Dated):
    """A filter the team defines itself: legend rows, each with the conditions a house must meet.

    The phone works every house out from its own AVNI data, so the figures are as fresh as the
    worker's last sync. The first row a house matches is the one it is counted and coloured under.
    """

    preset = models.ForeignKey(AvniFilterPreset, on_delete=models.CASCADE, related_name="rule_filters")
    label = models.CharField(max_length=200, help_text="The filter's name on the map, e.g. Stuck toilets.")
    notes = models.TextField(blank=True, help_text="For the office only: why this filter exists, who asked for it.")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("preset", "id")
        verbose_name = "Custom map filter"

    def __str__(self):
        return self.label


class AvniRuleFilterRow(Dated):
    """One legend row of a custom filter, and the conditions (one per line) a house must all meet."""

    rule_filter = models.ForeignKey(AvniRuleFilter, on_delete=models.CASCADE, related_name="rows", verbose_name="filter")
    label = models.CharField(max_length=100, help_text="Shown in the legend, e.g. Stuck over 30 days.")
    color = ColorField(default="#C0392B")
    when = models.TextField(
        blank=True, verbose_name="when",
        help_text="One condition per line; a house must meet every line. Blank matches every house left over.",
    )
    order = models.FloatField(default=0, help_text="Rows are tried lowest first; the first one a house meets wins.")

    class Meta:
        ordering = ("rule_filter", "order", "id")
        verbose_name = "Legend row"

    def clean(self):
        from avni.filter_rules import RuleError, compile_rule  # filter_rules reads these models

        if not self.rule_filter_id:
            return  # a row saved along with a new filter is checked by the admin formset
        try:
            compile_rule(self.when, self.rule_filter.preset)
        except RuleError as problem:
            raise ValidationError({"when": str(problem)})

    def __str__(self):
        return self.label


class AvniFilterMenuItem(Dated):
    """One line of the app's "Colour houses by" list: which filter, where it sits, what it is called."""

    preset = models.ForeignKey(AvniFilterPreset, on_delete=models.CASCADE, related_name="menu_items")
    key = models.CharField(max_length=300, editable=False, help_text="Which filter this line is; set by the server.")
    description = models.CharField(max_length=300, editable=False, verbose_name="filter")
    label = models.CharField(max_length=200, blank=True, help_text="Blank keeps the filter's own name.")
    heading = models.CharField(
        max_length=100, blank=True,
        help_text="Lines with the same heading are grouped under it in the app. Blank stands alone.")
    order = models.FloatField(default=0, help_text="Lowest first.")
    is_active = models.BooleanField(default=True, verbose_name="show")

    class Meta:
        unique_together = ("preset", "key")
        ordering = ("preset", "order", "id")
        verbose_name = "Filter menu line"

    def __str__(self):
        return self.label or self.description


class AvniFilterPresetScope(Dated):
    """Where a preset applies: one slum, every slum of a city, or everywhere."""

    preset = models.ForeignKey(AvniFilterPreset, on_delete=models.CASCADE, related_name="scopes")
    city = models.ForeignKey(
        "master.City", on_delete=models.CASCADE, null=True, blank=True,
        help_text="Blank, with no slum, means every city.",
    )
    slum = models.ForeignKey(
        "master.Slum", on_delete=models.CASCADE, null=True, blank=True,
        help_text="Blank means every slum of the city.",
    )

    class Meta:
        unique_together = ("preset", "city", "slum")
        ordering = ("preset", "city", "slum")
        verbose_name = "Preset scope"

    def save(self, *args, **kwargs):
        # A slum row carries its city so city-wide and slum-specific rows can be fetched in one query.
        if self.slum_id and not self.city_id:
            self.city_id = city_id_of(self.slum)
        super(AvniFilterPresetScope, self).save(*args, **kwargs)

    def __str__(self):
        if self.slum_id:
            return "{} -> {}".format(self.preset, self.slum.name)
        return "{} -> {}".format(self.preset, self.city.name.city_name if self.city_id else "every city")


def city_id_of(slum):
    """The city a slum belongs to, through its electoral and administrative ward."""
    ward = slum.electoral_ward
    if ward is None or ward.administrative_ward is None:
        return None
    return ward.administrative_ward.city_id


VERSION_FORMAT = RegexValidator(r"^\d+(\.\d+){0,3}$", "Use numbers and dots only, e.g. 1.3.0")
DEFAULT_UPDATE_MESSAGE = (
    "This version of the app is no longer supported. "
    "Please install the latest version shared by the developer, then open the app again."
)


class AvniAppRelease(models.Model):
    """The oldest Avni app build field workers may still use; older phones are told to update and the app closes."""

    min_version = models.CharField(
        max_length=20, validators=[VERSION_FORMAT], verbose_name="minimum version",
        help_text="Phones below this version are blocked after their next sync, e.g. 1.3.0",
    )
    latest_version = models.CharField(
        max_length=20, blank=True, validators=[VERSION_FORMAT],
        help_text="Optional. Phones below this (but not below the minimum) see a dismissible reminder.",
    )
    message = models.TextField(default=DEFAULT_UPDATE_MESSAGE, help_text="Shown on the phone as plain text.")
    is_active = models.BooleanField(default=True)
    created_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_on", "-id")
        verbose_name = "Avni app release"

    def __str__(self):
        return "min {}{}".format(self.min_version, "" if self.is_active else " (off)")


class MissingSheetDate(models.Model):
    """A house whose toilet entry has dates the mastersheet lacks. Kept by avni.sync.missing_dates; gone once they are in."""

    record_uuid = models.CharField(max_length=100, unique=True, verbose_name="AVNI entry")
    encounter_type = models.CharField(max_length=300, verbose_name="form")
    slum = models.ForeignKey("master.Slum", on_delete=models.CASCADE)
    household_number = models.CharField(max_length=20)
    dates = models.CharField(max_length=200, verbose_name="dates not in the mastersheet")
    found_on = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-found_on", "slum", "household_number")
        verbose_name = "House with a date missing in the mastersheet"
        verbose_name_plural = "Houses with a date missing in the mastersheet"

    def __str__(self):
        return "{} {} ({})".format(self.slum, self.household_number, self.dates)
