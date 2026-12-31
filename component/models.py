import re

from django.contrib.gis.db import models

# from picklefield.fields import PickledObjectField
from jsonfield import JSONField
from utils.dated import Dated
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType

METRIC_UNIT_CHOICES = (
    ("m", "Meters"),
    ("km", "Kilometers"),
    ("count", "Count"),
    ("other", "Other"),
)

DISPLAY_TYPE_CHOICES = (
    ("M", "Map"),
    ("T", "Tabular"),
)
LEVEL_CHOICES = (
    ("C", "City"),
    ("S", "Slum"),
    ("H", "Household"),
)
META_TYPE_CHOICES = (
    ("C", "Component"),
    ("F", "Filter"),
    ("S", "Sponsor"),
)
COMPONENT_ICON = "componentIcons/"


class Section(models.Model):
    """Section data"""

    name = models.CharField(max_length=2048)
    order = models.FloatField()

    def __str__(self):
        """Returns string representation of object"""
        return self.name

    class Meta:
        """Section of the components"""

        verbose_name = "Section"
        verbose_name_plural = "Sections"
        permissions = [
            ("can_refresh_section", "Can refresh sections"),
        ]


class Metadata(models.Model):
    """Metadata of component and analysis"""

    # def validate_image(fieldfile_obj):
    #     filesize = fieldfile_obj.file.size
    #     megabyte_limit = 1.0
    #     if filesize > megabyte_limit*1024*1024:
    #         raise ValidationError("Max file size is %sMB" % str(megabyte_limit))
    name = models.CharField(max_length=2048)
    section = models.ForeignKey(Section, on_delete=models.CASCADE)
    level = models.CharField(max_length=1, choices=LEVEL_CHOICES)  # slum/household
    type = models.CharField(max_length=1, choices=META_TYPE_CHOICES)  # component/filter
    display_type = models.CharField(
        max_length=1, choices=DISPLAY_TYPE_CHOICES
    )  # map/table
    visible = models.BooleanField()  # BooleanField
    authenticate = models.BooleanField(default=False)
    show_metric = models.BooleanField(default=True)  # show count/length badge on the feature box
    show_zoom_list = models.BooleanField(default=False)  # list button in the panel that zooms to each feature
    order = models.FloatField()
    blob = JSONField()
    icon = models.ImageField(upload_to=COMPONENT_ICON, blank=True, null=True)
    code = models.CharField(max_length=512, blank=True, null=True)

    def __str__(self):
        """Returns string representation of object"""
        return self.name

    class Meta:
        """Component metadata"""

        verbose_name = "Metadata"
        verbose_name_plural = "Metadata"


def get_default_slum_content_type():
    return ContentType.objects.get(model="slum")


# Create your models here.
class Component(models.Model):
    """Drawable Component Database"""

    metadata = models.ForeignKey(Metadata, on_delete=models.CASCADE)
    housenumber = models.CharField(max_length=100)
    shape = models.GeometryField(srid=4326)

    content_type = models.ForeignKey(
        ContentType, on_delete=models.CASCADE, default=get_default_slum_content_type
    )

    object_id = models.PositiveIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")

    def __str__(self):
        return (
            self.content_type.model
            + " - "
            + self.metadata.name
            + ":"
            + self.housenumber
        )


class ComponentMetric(models.Model):
    """Manually-entered metric (length, count, etc.) for one component type
    within one slum. Uploading/re-uploading a KML for a slum replaces
    exactly one component type's ("layer") worth of components at a time,
    so a metric override is scoped the same way — one row per (slum,
    metadata) pair. If no row exists here, the value is auto-calculated
    from geometry (see component.services.helper.compute_auto_metric)
    instead of ever being hardcoded.

    A "reason" is required to create/update this (enforced in the view),
    same as component delete; the reason is kept on the ComponentChange
    row written with it, not here.
    """

    slum = models.ForeignKey(
        "master.Slum", on_delete=models.CASCADE, related_name="component_metrics"
    )
    metadata = models.ForeignKey(Metadata, on_delete=models.CASCADE)
    value = models.DecimalField(max_digits=12, decimal_places=2)
    unit = models.CharField(max_length=16, choices=METRIC_UNIT_CHOICES)
    unit_label = models.CharField(max_length=32, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("slum", "metadata")

    def __str__(self):
        return "{} - {}: {} {}".format(
            self.slum.name, self.metadata.name, self.value, self.unit
        )


class ComponentChange(models.Model):
    """One KML upload, component delete or metric change, kept for the 9 AM summary email (morning_digest). Internal only."""

    UPLOAD = "upload"
    DELETE = "delete"
    METRIC = "metric"
    KINDS = ((UPLOAD, "KML uploaded"), (DELETE, "Component deleted"), (METRIC, "Metric set"))

    kind = models.CharField(max_length=10, choices=KINDS)
    level = models.CharField(max_length=10, blank=True)
    city = models.ForeignKey("master.City", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    slum = models.ForeignKey("master.Slum", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    place = JSONField(default=dict, blank=True)
    component_name = models.CharField(max_length=512, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reason = models.TextField(blank=True)
    details = JSONField(default=dict, blank=True)
    created_on = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ("created_on",)

    def __str__(self):
        return "{} {} {}".format(self.get_kind_display(), self.component_name, self.created_on)


class SubjectStructureMapping(models.Model):
    """Which building footprint an Avni household subject was registered on.

    Written by the Avni mobile app (component/avni_map.py) the moment a
    field worker saves a registration started from the map picker, so the
    survey record and the GIS polygon are linked at data entry rather than
    joined by house number afterwards.

    structure_id is the house number painted on the wall as the map knows
    it (Component.housenumber, no zero padding). It is only unique within a
    slum, hence the slum key. component is resolved at write time when a
    Structure footprint with that number exists and is left empty otherwise
    (e.g. the KML for the slum was re-uploaded with different numbers).
    """

    subject_uuid = models.CharField(max_length=100, unique=True, help_text="Avni subject (household) uuid")
    slum = models.ForeignKey("master.Slum", on_delete=models.PROTECT, related_name="subject_structure_mappings")
    structure_id = models.CharField(max_length=100, help_text="Component.housenumber of the tapped footprint")
    component = models.ForeignKey(
        Component, on_delete=models.SET_NULL, null=True, blank=True, related_name="subject_mappings",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["slum", "structure_id"], name="component_ssm_slum_structure")]
        verbose_name = "Avni subject ↔ structure mapping"
        verbose_name_plural = "Avni subject ↔ structure mappings"

    def __str__(self):
        return "{} -> {} #{}".format(self.subject_uuid, self.slum.name, self.structure_id)


class AreaSummarySetting(models.Model):
    """Which levels of the public map show the area summary in the right panel, per city."""

    city = models.OneToOneField("master.City", on_delete=models.CASCADE, related_name="area_summary_setting")
    city_level = models.BooleanField(default=True, help_text="Summary when the whole city is shown")
    admin_ward_level = models.BooleanField(default=True, help_text="Summary when an administrative ward is clicked")
    electoral_ward_level = models.BooleanField(default=True, help_text="Summary when an electoral ward is clicked")
    survey_in_progress = models.BooleanField(
        default=False, help_text="Say at the top of the summary and of each slum that the survey is still going on"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Area summary setting"
        verbose_name_plural = "Area summary settings"

    def __str__(self):
        return str(self.city)

    def levels(self):
        """Level codes the map asks the summary for: city, aw, ew."""
        flags = (("city", self.city_level), ("aw", self.admin_ward_level), ("ew", self.electoral_ward_level))
        return [code for code, on in flags if on]


HEAT_MAP_FOLDER = "heat_maps/"


class HeatMapLayer(models.Model):
    """A classified heat map image (e.g. land surface temperature) pinned over a city on the public map."""

    city = models.ForeignKey("master.City", on_delete=models.CASCADE, related_name="heat_map_layers")
    title = models.CharField(max_length=200, default="Land surface temperature")
    taken_on = models.DateField(help_text="When the satellite image was taken (the month is shown)")
    unit = models.CharField(max_length=20, default="°C", blank=True)
    source = models.CharField(max_length=300, blank=True, help_text="Credit shown under the legend, e.g. the satellite")
    source_image = models.FileField(
        upload_to=HEAT_MAP_FOLDER + "source/",
        help_text="The heat map exported as a flat image: class colours inside the city, white outside, no satellite background",
    )
    points_image = models.FileField(
        upload_to=HEAT_MAP_FOLDER + "source/",
        help_text="The same export with a coloured dot on each control point (any year's map from the same export works)",
    )
    points_file = models.FileField(
        upload_to=HEAT_MAP_FOLDER + "source/",
        help_text=".xlsx with a header row naming Lat and Long columns, one row per dot",
    )
    image = models.FileField(upload_to=HEAT_MAP_FOLDER, blank=True, editable=False)
    west = models.FloatField(null=True, blank=True, editable=False)
    south = models.FloatField(null=True, blank=True, editable=False)
    east = models.FloatField(null=True, blank=True, editable=False)
    north = models.FloatField(null=True, blank=True, editable=False)
    fit_error_m = models.FloatField(null=True, blank=True, editable=False, help_text="Worst distance between a dot and its point")
    published = models.BooleanField(default=False, help_text="Shown on the public map")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["city", "-taken_on"]
        verbose_name = "Heat map layer"
        verbose_name_plural = "Heat map layers"

    def __str__(self):
        return "{} · {} · {:%b %Y}".format(self.city, self.title, self.taken_on)

    def bounds(self):
        if None in (self.west, self.south, self.east, self.north):
            return None
        return (self.west, self.south, self.east, self.north)

    def is_ready(self):
        """Pinned, and every class has its value range: a layer is only shown in its own units."""
        return bool(self.image and self.bounds()) and self.has_ranges()

    def has_ranges(self):
        classes = list(self.classes.all())
        return bool(classes) and all(c.label() for c in classes)


class HeatMapClass(Dated):
    """One legend entry of a heat map layer; `order` 0 is the coolest class."""

    layer = models.ForeignKey(HeatMapLayer, on_delete=models.CASCADE, related_name="classes")
    order = models.PositiveSmallIntegerField()
    colour = models.CharField(max_length=7, help_text="#rrggbb as it appears on the image")
    low = models.FloatField(null=True, blank=True, help_text="Lower bound; empty for the coolest class")
    high = models.FloatField(null=True, blank=True, help_text="Upper bound; empty for the hottest class")

    class Meta:
        ordering = ["layer", "order"]
        unique_together = (("layer", "order"),)
        verbose_name = "Heat map class"
        verbose_name_plural = "Heat map classes"

    def __str__(self):
        return self.label() or self.colour

    def clean(self):
        if not re.match(r"^#[0-9a-fA-F]{6}$", self.colour or ""):
            raise ValidationError({"colour": "Use #rrggbb."})
        if self.low is not None and self.high is not None and self.low >= self.high:
            raise ValidationError("The lower bound must be below the upper bound.")

    def label(self):
        """'≤ 37.72', '37.72 – 40.68' or '> 49.55'; empty until a bound is entered."""
        number = lambda value: "{:g}".format(value)
        if self.low is None and self.high is None:
            return ""
        if self.low is None:
            return "≤ " + number(self.high)
        if self.high is None:
            return "> " + number(self.low)
        return "{} – {}".format(number(self.low), number(self.high))
