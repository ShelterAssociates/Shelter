import datetime
import re
import unicodedata
from functools import lru_cache

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import DatabaseError, models, transaction
from django.db.models import Q
from django.utils import timezone

from jsonfield import JSONField

from master.models import City, Slum
from mastersheet.models import UNITS, MaterialType, household_key
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import Vendor as OldVendor
from mastersheet.sheet.challans import PHASE_NAMES
from sponsor.models import Sponsor, SponsorProject
from verification.models import AppendOnly, AppendOnlyError, Item
from utils.dated import Dated, Updated

PHASES = tuple((key, PHASE_NAMES[key]) for key in ("p1", "p2", "st", "p3"))
GST_MODES = (("added", "GST added on top"), ("none", "No GST added"))
KIT_TYPES = (
    ("A", "Case 1 (Type A) - 3 walls and 1 door wall"),
    ("B", "Case 2 (Type B) - 2 walls and 1 door wall"),
    ("C", "Case 3 (Type C) - 1 wall and 1 door wall"),
    ("D", "Case 4 (Type D) - door wall only"),
)
CASES = {"A": "Case 1", "B": "Case 2", "C": "Case 3", "D": "Case 4"}
STAGES = ((0, "New page off"), (1, "Old only, new page on trial"), (2, "Both live"), (3, "New only (old screen read-only)"))
OFF, TRIAL, BOTH, NEW_ONLY = 0, 1, 2, 3
CHALLAN_FROM = datetime.date(2026, 12, 1)
RATE_SOURCES = (("typed", "Typed"), ("copied", "Copied from old bills"), ("reused", "Earlier version used again"))
GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
GSTIN_CHARACTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_valid(gstin):
    """Format and the mod-36 check character of a GST number."""
    gstin = (gstin or "").strip().upper()
    if not GSTIN.match(gstin):
        return False
    total = 0
    for index, char in enumerate(gstin[:14]):
        product = GSTIN_CHARACTERS.index(char) * (1 if index % 2 == 0 else 2)
        total += product // 36 + product % 36
    return GSTIN_CHARACTERS[(36 - total % 36) % 36] == gstin[14]


def clean_gstin(text):
    """The GST number in capitals when it passes the format and check character; else ""."""
    text = (text or "").strip().upper()
    return text if gstin_valid(text) else ""


class AppendOnlyQuerySet(models.QuerySet):
    """History and rate rows are never changed or deleted, also not in bulk."""

    def update(self, **kwargs):
        raise AppendOnlyError("{} rows are never changed".format(self.model.__name__))

    def delete(self):
        raise AppendOnlyError("{} rows are never deleted".format(self.model.__name__))


class KeyedQuerySet(models.QuerySet):
    """Rows created in bulk get their compare keys too."""

    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        for obj in objs:
            obj.fill_keys()
        return super().bulk_create(objs, *args, **kwargs)


def plain(text):
    """Text as typed, without invisible characters (zero-width spaces and the like) and with NFKC forms."""
    text = unicodedata.normalize("NFKC", str(text))
    return "".join(char for char in text if unicodedata.category(char) not in ("Cf", "Cc") or char in "\t\n")


def bill_key(number):
    """A bill number as compared for repeats: spaces, invisible characters and case do not count."""
    return " ".join(plain(number).split()).upper()


@lru_cache(maxsize=20000)
def text_key(text):
    return household_key("".join(plain(text).split()))


def house_key(number):
    """A house number as compared for repeats: 07A, 7a and "7 A" are one house."""
    return text_key(str(number))


def money_field(*args, **options):
    return models.DecimalField(*args, max_digits=14, decimal_places=2, **options)


def rate_field(*args, **options):
    return models.DecimalField(*args, max_digits=14, decimal_places=4, **options)


def quantity_field(*args, **options):
    return models.DecimalField(*args, max_digits=12, decimal_places=3, **options)


def percent_field(*args, **options):
    return models.DecimalField(*args, max_digits=5, decimal_places=2, **options)


class Vendor(Updated):
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=15, blank=True)
    email = models.CharField(max_length=254, blank=True)
    gstin = models.CharField("GST number", max_length=15, blank=True)
    city = models.ForeignKey(City, on_delete=models.PROTECT, related_name="+")
    gst_mode = models.CharField("GST", max_length=6, choices=GST_MODES, default="added")
    is_active = models.BooleanField(default=True)
    old_vendor = models.OneToOneField(OldVendor, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("city", "name")

    def __str__(self):
        return self.name

    def gstin_looks_valid(self):
        return bool(self.gstin) and clean_gstin(self.gstin) == self.gstin


class Material(Dated):
    name = models.CharField(max_length=200)
    unit = models.CharField(max_length=2, choices=UNITS, default="3")
    phase = models.CharField(max_length=2, choices=PHASES)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    old_material = models.OneToOneField(MaterialType, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ("phase", "display_order", "name")

    def __str__(self):
        return self.name


class Confirmed(models.Model):
    """A name from AVNI and what it stands for here; it counts only once someone confirmed it."""

    avni_name = models.CharField("Name in AVNI", max_length=200, unique=True)
    confirmed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    confirmed_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True
        ordering = ("avni_name",)

    def __str__(self):
        return self.avni_name

    def target(self):
        raise NotImplementedError

    @property
    def is_mapped(self):
        return self.target() is not None and self.confirmed_on is not None


class AvniVendorName(Confirmed):
    """One supplier can work in several cities, with a vendor row in each: a name stands for one vendor per city."""

    avni_name = models.CharField("Name in AVNI", max_length=200)
    vendor = models.ForeignKey(Vendor, null=True, blank=True, on_delete=models.SET_NULL, related_name="avni_names")

    class Meta(Confirmed.Meta):
        verbose_name = "AVNI vendor name"
        unique_together = (("avni_name", "vendor"),)

    def target(self):
        return self.vendor_id

    def clean(self):
        if self.vendor is None:
            return
        taken = AvniVendorName.objects.filter(avni_name=self.avni_name, vendor__city=self.vendor.city).exclude(
            pk=self.pk).exclude(vendor=self.vendor).select_related("vendor").first()
        if taken:
            raise ValidationError("{} already stands for {} in {}".format(self.avni_name, taken.vendor, self.vendor.city))


class AvniSponsorName(Confirmed):
    sponsor = models.ForeignKey(Sponsor, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta(Confirmed.Meta):
        verbose_name = "AVNI sponsor name"

    def target(self):
        return self.sponsor_id


class AvniCount(Dated):
    """Which AVNI count question gives the quantity of which material."""

    question = models.CharField(max_length=300)
    city = models.ForeignKey(City, null=True, blank=True, on_delete=models.CASCADE, related_name="+",
                             help_text="Blank: every city")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")

    class Meta:
        verbose_name = "AVNI count"
        ordering = ("question",)
        constraints = [
            models.UniqueConstraint(fields=["question", "city"], name="inv_count_per_city"),
            models.UniqueConstraint(fields=["question"], condition=Q(city=None), name="inv_count_every_city"),
        ]

    def __str__(self):
        return "{} -> {}".format(self.question, self.material)


class KitItem(AppendOnly):
    """Quantity per house of an item AVNI does not count, for a kit type, city and phase, from a day."""

    objects = AppendOnlyQuerySet.as_manager()

    city = models.ForeignKey(City, on_delete=models.PROTECT, related_name="+")
    kit_type = models.CharField(max_length=1, choices=KIT_TYPES)
    phase = models.CharField(max_length=2, choices=PHASES)
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    qty_per_house = quantity_field()
    valid_from = models.DateField()
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("valid_from", "id")
        indexes = [models.Index(fields=["city", "kit_type", "phase"], name="inv_kit_idx")]
        constraints = [models.CheckConstraint(check=Q(qty_per_house__gte=0), name="inv_kit_not_negative")]

    def __str__(self):
        return "{} {} {}: {} × {}".format(self.city, self.kit_type, self.phase, self.material, self.qty_per_house)

    @classmethod
    def kit_for(cls, city, kit_type, phase, day):
        """{material: quantity per house} on that day; a quantity of 0 takes the item out of the kit."""
        latest = {}
        rows = cls.objects.filter(city=city, kit_type=kit_type, phase=phase, valid_from__lte=day).select_related("material")
        for row in rows.order_by("valid_from", "id"):
            latest[row.material] = row.qty_per_house
        return {material: qty for material, qty in latest.items() if qty > 0}


class RateVersion(AppendOnly):
    """A vendor's whole rate card as locked on a day: Version 1, 2…; its rows no longer change."""

    objects = AppendOnlyQuerySet.as_manager()

    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="rate_versions")
    number = models.PositiveIntegerField()
    locked_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    locked_on = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("vendor", "-number")
        unique_together = (("vendor", "number"),)

    def __str__(self):
        return "{} Version {}".format(self.vendor, self.number)


class VendorRate(AppendOnly):
    """A vendor's rate and GST % for a material from a day. Used on bills at once; it can be corrected or removed until
    the card is locked, after that a new rate is a new row."""

    objects = AppendOnlyQuerySet.as_manager()

    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="rates")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    rate = rate_field()
    gst_percent = percent_field("GST %")
    valid_from = models.DateField()
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(default=timezone.now)
    source = models.CharField(max_length=6, choices=RATE_SOURCES, default="typed")
    stops = models.BooleanField(default=False, help_text="From this day the vendor no longer supplies this material")
    based_on = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
                                 help_text="The earlier version this row uses again")
    version = models.ForeignKey(RateVersion, null=True, blank=True, on_delete=models.PROTECT, related_name="rows",
                                help_text="The version it was locked in; empty while it is not locked")

    class Meta:
        verbose_name = "vendor rate row"
        ordering = ("valid_from", "id")
        indexes = [models.Index(fields=["vendor", "material", "valid_from"], name="inv_rate_idx")]
        constraints = [
            models.CheckConstraint(check=Q(rate__gte=0), name="inv_rate_not_negative"),
            models.CheckConstraint(check=Q(gst_percent__gte=0, gst_percent__lte=100), name="inv_rate_gst_percent"),
        ]

    def __str__(self):
        return "{} {}: {} from {}".format(self.vendor, self.material, self.rate, self.valid_from)

    def refuse_locked(self):
        if self.pk and VendorRate.objects.filter(pk=self.pk, version__isnull=False).exists():
            raise AppendOnlyError("A locked rate is never changed or deleted")

    def save(self, *args, **kwargs):
        self.refuse_locked()
        models.Model.save(self, *args, **kwargs)

    def delete(self, *args, **kwargs):
        self.refuse_locked()
        return models.Model.delete(self, *args, **kwargs)

    @classmethod
    def on(cls, vendor, material, day):
        return cls.objects.filter(vendor=vendor, material=material, valid_from__lte=day).order_by("-valid_from", "-id").first()


def shown(value):
    """A setting's value as the change log keeps it; blank for none."""
    return "" if value is None else str(value)


class BillEntrySwitch(models.Model):
    """The one switch saying which screen bills are entered in; a city's own stage overrides it."""
    mode = models.PositiveSmallIntegerField(choices=STAGES, default=TRIAL, help_text=(
        "Old only: the old screen is the real one, bills on the new page are trial. Both live: both are real. "
        "New only: the old screen is read-only. Move to New only after a period of Both live."))
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_on = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = verbose_name_plural = "bill entry switch"
        constraints = [models.CheckConstraint(check=Q(mode__gte=0, mode__lte=3), name="inv_switch_mode")]

    def __str__(self):
        return "Bill entry: {}".format(self.get_mode_display())

    @classmethod
    def current(cls):
        """The switch's mode; Old only (trial) until the row is made in Admin."""
        found = cls.objects.filter(pk=1).values_list("mode", flat=True).first()
        return TRIAL if found is None else found

    def change(self, user, mode, now=None):
        before = BillEntrySwitch.objects.filter(pk=1).values_list("mode", flat=True).first()
        self.pk, self.mode, self.updated_by = 1, mode, user
        self.save()
        if before != mode:
            CitySettingChange.objects.create(city=None, field="switch", before="" if before is None else str(before),
                                             after=str(mode), user=user, at=now or timezone.now())


class CitySetting(models.Model):
    city = models.OneToOneField(City, on_delete=models.CASCADE, related_name="invoice_setting")
    stage = models.PositiveSmallIntegerField(choices=STAGES, null=True, blank=True,
                                             help_text="Blank: same as the bill entry switch.")
    challan_from = models.DateField(default=CHALLAN_FROM, help_text="Material given on or after this day needs a challan")
    challan_one_sponsor = models.BooleanField(
        "A challan holds houses of one sponsor only", default=False,
        help_text="On: a challan is billed whole, and one with houses of several sponsors waits for the data team. "
                  "Off: the houses of one sponsor can be taken from a challan. A bill is always for one sponsor.")
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_on = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(check=Q(stage__gte=0, stage__lte=3), name="inv_city_stage")]

    def __str__(self):
        return "{}: {}".format(self.city, self.get_stage_display() if self.stage is not None else "same as the switch")

    def change(self, user, values, now=None):
        """Set stage / challan_from, logging each field that changed; True when any did."""
        before = {key: shown(getattr(self, key)) for key in values}
        differ = {key: value for key, value in values.items() if before[key] != shown(value)}
        if not differ:
            return False
        for key, value in differ.items():
            setattr(self, key, value)
        self.updated_by = user
        self.save()
        for key, value in differ.items():
            CitySettingChange.objects.create(city=self.city, field=key, before=before[key], after=shown(value), user=user,
                                             at=now or timezone.now())
        return True


class CitySettingChange(AppendOnly):
    objects = AppendOnlyQuerySet.as_manager()

    city = models.ForeignKey(City, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
                             help_text="Blank: the bill entry switch")
    field = models.CharField(max_length=30)
    before = models.CharField(max_length=60, blank=True)
    after = models.CharField(max_length=60, blank=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-at", "-id")


STATUSES = (("draft", "Draft"), ("entered", "Entered"), ("paid", "Paid"), ("cancelled", "Cancelled"))
BILL_SOURCES = (("page", "Invoice page"), ("copied", "Copied from old screen"))
LINE_SOURCES = (("challan", "Challan"), ("toilet", "Toilet data"), ("copied", "Copied"))
QTY_SOURCES = (("avni", "AVNI count"), ("kit", "Kit"), ("typed", "Typed on the bill"), ("copied", "Copied"))
BILL_EVENTS = (
    ("created", "Created"), ("changed", "Changed"), ("paid", "Marked paid"), ("unpaid", "Taken out of paid"),
    ("cancelled", "Cancelled"), ("copied", "Copied from old screen"), ("recopied", "Copied again"),
    ("practice", "Saved as trial"), ("made_real", "Made a real bill"),
    ("note", "Note"), ("collected", "Paper bill collected"), ("uncollect", "Paper bill not collected"), ("payment", "Payment date"),
    ("shifted", "House changed, material shifted"),
)
WHAT = (
    ("quantity", "Quantity wrong"), ("not_on_challan", "House not on this challan"), ("vendor", "Vendor wrong"),
    ("sponsor", "Sponsor wrong"), ("phase_date", "Phase or date wrong"), ("other", "Other"),
)
REQUEST_STATUSES = (
    ("open", "Open"), ("corrected", "Corrected, waiting for sync"), ("done", "Done"), ("rejected", "Rejected"),
    ("withdrawn", "Withdrawn"),
)
REQUEST_EVENTS = (
    ("asked", "Asked"), ("corrected", "Corrected in AVNI"), ("done", "Closed after sync"),
    ("still_wrong", "AVNI still shows the old value"), ("rejected", "Rejected"), ("withdrawn", "Withdrawn"),
    ("accepted", "AVNI accepted as it is"), ("note", "Note"),
)


class Invoice(models.Model):
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="bills")
    bill_number = models.CharField(max_length=100)
    bill_key = models.CharField(max_length=100, editable=False)
    bill_date = models.DateField()
    status = models.CharField(max_length=10, choices=STATUSES, default="draft")
    is_practice = models.BooleanField("trial", default=False)
    bill_total = money_field("Total on the bill", null=True, blank=True)
    subtotal = money_field(default=0)
    gst_total = money_field("GST", default=0)
    transport = money_field(default=0)
    loading = money_field(default=0)
    round_off = money_field(null=True, blank=True)
    system_total = money_field(default=0)
    reasons = JSONField(default=dict, blank=True)
    typed_quantities = JSONField(default=dict, blank=True, help_text=(
        "Kit quantities changed on this bill: {house uuid:material id: {quantity, reason}}"))
    paid_on = models.DateTimeField(null=True, blank=True)
    paid_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    payment_date = models.DateField(null=True, blank=True, db_index=True, help_text="The day the vendor was actually paid")
    collected_on = models.DateTimeField(null=True, blank=True, help_text="When the vendor's paper bill was marked as collected")
    collected_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    cancelled_on = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    cancel_reason = models.TextField(blank=True)
    created_on = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    modified_on = models.DateTimeField(default=timezone.now)
    modified_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    version = models.PositiveIntegerField(default=1)
    source = models.CharField(max_length=6, choices=BILL_SOURCES, default="page")
    old_invoice = models.OneToOneField(OldInvoice, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    old_id = models.IntegerField(null=True, blank=True, unique=True, help_text="The old bill's id, kept after it is deleted")
    old_fingerprint = models.CharField(max_length=64, blank=True)
    old_figures = JSONField(default=dict, blank=True)
    old_sponsor_project = models.ForeignKey(SponsorProject, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        verbose_name = "bill"
        ordering = ("-bill_date", "-id")
        constraints = [
            models.UniqueConstraint(fields=["vendor", "bill_key"], condition=~Q(status="cancelled") & Q(is_practice=False),
                                    name="inv_one_bill_number"),
            models.CheckConstraint(check=~Q(bill_key=""), name="inv_bill_key_set"),
            models.CheckConstraint(check=Q(transport__gte=0, loading__gte=0), name="inv_bill_charges_not_negative"),
            models.CheckConstraint(check=Q(bill_total__isnull=True) | Q(bill_total__gte=0), name="inv_bill_total_not_negative"),
        ]

    def __str__(self):
        return "{} ({})".format(self.bill_number, self.vendor)

    objects = KeyedQuerySet.as_manager()

    def fill_keys(self):
        self.bill_key = bill_key(self.bill_number)

    def save(self, *args, **kwargs):
        self.fill_keys()
        super().save(*args, **kwargs)


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="lines")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    phase = models.CharField(max_length=2, choices=PHASES)
    source = models.CharField(max_length=7, choices=LINE_SOURCES)
    challan_uuid = models.CharField(max_length=64, blank=True)
    challan_number = models.CharField(max_length=100, blank=True)
    challan_date = models.DateField(null=True, blank=True)
    rate = rate_field()
    rate_source = models.CharField(max_length=200, blank=True)
    gst_percent = percent_field("GST %")
    quantity = quantity_field(default=0)
    taxable = money_field(default=0)
    cgst = money_field(default=0)
    sgst = money_field(default=0)
    gst = money_field(default=0)
    line_total = money_field(default=0)
    reasons = JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("id",)
        constraints = [
            models.CheckConstraint(check=Q(quantity__gte=0, rate__gte=0, taxable__gte=0, gst__gte=0, gst_percent__gte=0,
                                           gst_percent__lte=100), name="inv_line_not_negative"),
        ]

    def __str__(self):
        return "{} · {} · {}".format(self.slum, self.get_phase_display(), self.material)


class InvoiceHouse(models.Model):
    line = models.ForeignKey(InvoiceLine, on_delete=models.PROTECT, related_name="houses")
    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    household_number = models.CharField(max_length=20)
    household_key = models.CharField(max_length=20, editable=False)
    household_uuid = models.CharField(max_length=64, blank=True)
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    phase = models.CharField(max_length=2, choices=PHASES)
    quantity = quantity_field()
    qty_source = models.CharField(max_length=6, choices=QTY_SOURCES)
    kit_type = models.CharField(max_length=1, choices=KIT_TYPES, blank=True)
    avni_vendors = JSONField(default=list, blank=True)
    shifted_from = models.CharField(max_length=20, blank=True)
    sponsor = models.ForeignKey(Sponsor, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    sponsor_project = models.ForeignKey(SponsorProject, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    avni_sponsor_name = models.CharField(max_length=200, blank=True)
    verified_at_save = JSONField(default=dict, blank=True)
    share = money_field(default=0)
    charges_share = money_field(default=0)
    is_active = models.BooleanField(default=True)
    repeat_reason = models.CharField(max_length=200, blank=True)
    kit_quantity = quantity_field(null=True, blank=True, help_text="The kit's quantity when it was changed on the bill")
    change_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ("id",)
        constraints = [
            models.UniqueConstraint(fields=["slum", "household_key", "material", "phase"],
                                    condition=Q(is_active=True, repeat_reason=""), name="inv_house_billed_once"),
            models.CheckConstraint(check=~Q(household_key=""), name="inv_house_key_set"),
            models.CheckConstraint(check=Q(quantity__gte=0), name="inv_house_not_negative"),
        ]
        indexes = [models.Index(fields=["slum", "household_key"], name="inv_house_idx")]

    def __str__(self):
        return "{} {}".format(self.household_number, self.material)

    objects = KeyedQuerySet.as_manager()

    def fill_keys(self):
        self.household_key = house_key(self.household_number)
        self.repeat_reason = (self.repeat_reason or "").strip()

    def save(self, *args, **kwargs):
        self.fill_keys()
        super().save(*args, **kwargs)


class InvoiceEvent(AppendOnly):
    objects = AppendOnlyQuerySet.as_manager()

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=10, choices=BILL_EVENTS)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now, db_index=True)
    before = JSONField(default=dict, blank=True)
    after = JSONField(default=dict, blank=True)
    comment = models.TextField(blank=True)

    class Meta:
        ordering = ("id",)

    def __str__(self):
        return "{} {}".format(self.get_kind_display(), self.invoice_id)


class ChangeRequest(models.Model):
    """Accounts asks the data team to correct a value AVNI gave; it closes when the synced value matches."""

    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    household_number = models.CharField(max_length=20)
    household_key = models.CharField(max_length=20, editable=False)
    household_uuid = models.CharField(max_length=64, blank=True)
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.PROTECT, related_name="change_requests")
    house = models.ForeignKey(InvoiceHouse, null=True, blank=True, on_delete=models.PROTECT, related_name="change_requests")
    what = models.CharField(max_length=15, choices=WHAT)
    material = models.ForeignKey(Material, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    current_value = models.CharField(max_length=200, blank=True)
    asked_value = models.CharField(max_length=200, blank=True)
    note = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=REQUEST_STATUSES, default="open", db_index=True)
    asked_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    asked_on = models.DateTimeField(default=timezone.now)
    answered_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    answered_on = models.DateTimeField(null=True, blank=True)
    answer_note = models.TextField(blank=True)
    source_record_uuid = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ("asked_on", "id")
        indexes = [models.Index(fields=["slum", "household_key", "status"], name="inv_request_house_idx")]

    def __str__(self):
        return "{} {}: {}".format(self.slum, self.household_number, self.get_what_display())

    def save(self, *args, **kwargs):
        self.household_key = house_key(self.household_number)
        super().save(*args, **kwargs)


class ChangeRequestEvent(AppendOnly):
    objects = AppendOnlyQuerySet.as_manager()

    request = models.ForeignKey(ChangeRequest, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=12, choices=REQUEST_EVENTS)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)
    comment = models.TextField(blank=True)

    class Meta:
        ordering = ("id",)


class CheckRequest(models.Model):
    """Accounts asks the data team to check a paper first, because a bill waits for it."""

    PAPER, MONITORING = "paper", "monitoring"

    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, default="paper", help_text="paper: check this paper; monitoring: the house "
                            "(its line on the challan) needs a monitoring visit for the challan's phase")
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    vendor = models.ForeignKey(Vendor, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    asked_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    asked_on = models.DateTimeField(default=timezone.now)
    closed_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("asked_on", "id")
        constraints = [models.UniqueConstraint(fields=["item", "kind"], condition=Q(closed_on=None), name="inv_one_open_check_kind")]

    @property
    def what(self):
        """What the data team is asked, as one line."""
        if self.kind == self.MONITORING:
            from mastersheet.sheet.challans import PHASE_NAMES

            return "Monitoring visit needed, or to check, for {} of house {}".format(
                PHASE_NAMES.get(self.item.phase, "the phase"), self.item.household_number or "?")
        return self.item.label


class ShiftedBill(models.Model):
    """A phase on a bill whose house gave its material to another house (shifted_bills.py): what was done with the bill."""

    CHANGED, CONFIRM, CHALLAN, CHECK, TAKEN_BACK, PUT_BACK, CLOSED = (
        "changed", "confirm", "challan", "check", "taken_back", "put_back", "closed")
    STATES = ((CHANGED, "House number changed"), (CONFIRM, "Paid bill: Accounts must confirm"), (CHALLAN, "Waits for the challan"),
              (CHECK, "A person must look"), (TAKEN_BACK, "AVNI no longer says the shift"), (PUT_BACK, "First house put back"),
              (CLOSED, "Nothing to do any more"))
    WAITING = (CONFIRM, CHALLAN, CHECK, TAKEN_BACK)
    SHOWN = (CHANGED,) + WAITING

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="shifted")
    slum = models.ForeignKey(Slum, on_delete=models.PROTECT, related_name="+")
    phase = models.CharField(max_length=2, choices=PHASES)
    giver_uuid = models.CharField(max_length=64, blank=True)
    giver_number = models.CharField(max_length=20)
    receiver_uuid = models.CharField(max_length=64, blank=True)
    receiver_number = models.CharField(max_length=100, help_text="Several numbers when the phase was split over houses")
    shifted_on = models.DateField()
    challan_number = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=10, choices=STATES, db_index=True)
    reason = models.TextField(blank=True)
    found_on = models.DateTimeField(default=timezone.now)
    changed_on = models.DateTimeField(null=True, blank=True)
    changed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    told = models.CharField(max_length=10, blank=True, help_text="The state the last email said")

    class Meta:
        ordering = ("-found_on", "-id")
        constraints = [models.UniqueConstraint(fields=["invoice", "slum", "phase", "giver_number", "receiver_number"], name="inv_shift_once")]

    def __str__(self):
        return "{}: {} of house {} to {}".format(self.invoice, self.get_phase_display(), self.giver_number, self.receiver_number)


class DeletedTrialBill(AppendOnly):
    """One line kept for every trial bill deleted from the invoices page."""
    objects = AppendOnlyQuerySet.as_manager()

    city = models.ForeignKey(City, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    vendor_name = models.CharField(max_length=512)
    bill_number = models.CharField(max_length=100, blank=True)
    bill_date = models.DateField(null=True, blank=True)
    bill_total = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    houses = models.PositiveIntegerField(default=0)
    summary = JSONField(default=dict, blank=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-at", "-id")

    def __str__(self):
        return "{} {} deleted".format(self.vendor_name, self.bill_number)


SETUP_KINDS = (("vendor", "Vendor"), ("material", "Material"), ("avni_name", "AVNI vendor name"), ("count", "AVNI count"),
               ("rate", "Vendor rate"))


class SetupChange(AppendOnly):
    """Who added or changed a vendor, material, AVNI name or count question from the invoices pages, and what."""
    objects = AppendOnlyQuerySet.as_manager()

    kind = models.CharField(max_length=10, choices=SETUP_KINDS)
    object_id = models.PositiveIntegerField(null=True, blank=True)
    label = models.CharField(max_length=300)
    field = models.CharField(max_length=40)
    before = models.CharField(max_length=300, blank=True)
    after = models.CharField(max_length=300, blank=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-at", "-id")

    def __str__(self):
        return "{} {}: {}".format(self.get_kind_display(), self.label, self.field)


DEFAULT_QUANTITY_REASONS = (
    "Paper bill shows a different quantity",
    "House needed more material",
    "House needed less material",
    "Material replaced (damaged or stolen)",
    "Kit type on site differs from AVNI",
    "Item not given to this house",
)


class QuantityReason(Dated):
    """The reasons offered when a kit quantity is changed on a bill; Other lets the accountant type one."""
    text = models.CharField(max_length=120, unique=True)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("position", "text")

    def __str__(self):
        return self.text

    @classmethod
    def offered(cls):
        """The active reasons; the default list until the table has rows."""
        try:
            with transaction.atomic():
                rows = list(cls.objects.filter(is_active=True).values_list("text", flat=True))
        except DatabaseError:
            rows = []
        return rows or list(DEFAULT_QUANTITY_REASONS)
