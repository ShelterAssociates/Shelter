from django.db import models
from django.contrib.auth.models import User
from django.contrib import messages
from django.core.exceptions import ValidationError
from master.models import City, Slum
from graphs.models import *
from jsonfield import JSONField
import datetime
import re
from datetime import date
import pandas
import django.dispatch
from django.db.models.signals import pre_save, post_save
from django.dispatch import receiver
from django.conf import settings
from sponsor.models import SponsorProject
from mastersheet.writeoff import frozen_q, is_frozen


class VendorType(models.Model):
    """
    All the type of vendors.
    """

    name = models.CharField(max_length=512)
    description = models.TextField(null=True, blank=True)
    display_flag = models.BooleanField()
    display_order = models.FloatField()
    created_date = models.DateTimeField(default=datetime.datetime.now)

    class Meta:
        verbose_name = "Vendor type"
        verbose_name_plural = "Vendor types"

    def __str__(self):
        """Returns string representation of object"""
        return self.name


class Vendor(models.Model):
    """
    Vendor name accordingly to the vendor types.
    """

    name = models.CharField(max_length=512)
    phone_number = models.CharField(max_length=15, null=True, blank=True)
    email_address = models.CharField(max_length=512, null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    gst_number = models.CharField(max_length=100)
    city = models.ForeignKey(City, on_delete=models.CASCADE)
    created_date = models.DateTimeField(default=datetime.datetime.now)

    class Meta:
        verbose_name = "Vendor"
        verbose_name_plural = "Vendors"

    def __str__(self):
        """Returns string representation of object"""
        return self.name


class VendorHouseholdInvoiceDetail(models.Model):
    """
    Account invoice details with respective household numbers.
    """

    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE)
    slum = models.ForeignKey(Slum, on_delete=models.CASCADE)
    invoice_number = models.CharField(max_length=100)
    invoice_date = models.DateField()
    household_number = JSONField(null=True, blank=True)
    quantity = models.CharField(max_length=100, null=True, blank=True)
    amount = models.CharField(max_length=100, null=True, blank=True)
    created_date = models.DateTimeField(default=datetime.datetime.now)

    class Meta:
        unique_together = ("vendor", "slum", "invoice_number")
        verbose_name = "Vendor to household invoice detail"
        verbose_name_plural = "Vendor to household invoice details"

    def __str__(self):
        return (
            self.vendor.name + " - " + self.slum.name + "(" + self.invoice_number + ")"
        )


def household_list(value):
    """InvoiceItems.household_numbers as a list; anything else stored there counts as no households."""
    return value if isinstance(value, list) else []


HOUSE_NUMBER = re.compile(r"^[0-9]+[A-Z]*$")


def household_key(value):
    """A household number as a comparison key: 415, "415" and "0415" are one house, and so are "565a" and "565A"."""
    return str(value).strip().upper().lstrip("0") or "0"


def stored_household_number(value):
    """A typed household number as it is stored: 415 for a plain number, "565A" for one with a letter.

    Raises ValueError for anything that is not digits with an optional letter after them.
    """
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(value)
    if not HOUSE_NUMBER.match(str(value).strip().upper()):
        raise ValueError(value)
    key = household_key(value)
    return int(key) if key.isdigit() else key


def repeated_households(slum, material_type, household_numbers, exclude_id=None):
    """[(invoice item, [house, ...])]: the other items of this slum and material that already list one of these houses."""
    wanted = {household_key(number) for number in household_list(household_numbers)}
    others = InvoiceItems.objects.filter(slum=slum, material_type=material_type).select_related("invoice__vendor")
    if exclude_id is not None:
        others = others.exclude(id=exclude_id)
    found = []
    for other in others:
        common = wanted.intersection(household_key(number) for number in household_list(other.household_numbers))
        if common:
            found.append((other, sorted(common, key=lambda house: (len(house), house))))
    return found


def item_total(household_numbers, quantity, rate, tax):
    """Same formula as static/js/calculate_total_invoice.js."""
    households = len(household_list(household_numbers))
    return round(households * (quantity or 0) * (rate or 0) * (1 + (tax or 0) / 100.0), 2)


class Invoice(models.Model):
    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE)
    sponsor_project = models.ForeignKey(SponsorProject, on_delete=models.SET_NULL, null=True, blank=True)
    invoice_date = models.DateField(null=True, blank=True)
    invoice_number = models.CharField(max_length=100, null=True, blank=True)
    challan_number = models.CharField(max_length=100, null=True, blank=True)
    total = models.FloatField(default=0)
    loading_unloading_charges = models.FloatField(default=0)
    transport_charges = models.FloatField(default=0)
    roundoff = models.FloatField(default=0)
    final_total = models.FloatField(default=0)
    paid = models.BooleanField(default=False)
    created_on = models.DateTimeField(default=datetime.datetime.now)
    created_by = models.ForeignKey(
        User, related_name="invoice_created_by", on_delete=models.DO_NOTHING
    )
    modified_on = models.DateTimeField(default=datetime.datetime.now)
    modified_by = models.ForeignKey(
        User, related_name="invoice_modified_by", on_delete=models.DO_NOTHING
    )

    class Meta:
        unique_together = ("vendor", "invoice_number")
        verbose_name = "Invoice"
        verbose_name_plural = "Invoices"

    def __str__(self):
        """Returns string representation of object"""
        return self.vendor.name + "(" + self.invoice_number + ")"

    def recalculate_totals(self):
        """Stores totals computed from the items; values sent by the browser are never kept."""
        total = 0
        for item in self.invoiceitems_set.all():
            item_total = item.computed_total()
            if item.total != item_total:
                InvoiceItems.objects.filter(pk=item.pk).update(total=item_total)
            total += item_total
        self.total = round(total, 2)
        self.final_total = round(
            self.total + self.loading_unloading_charges + self.transport_charges + self.roundoff, 2
        )
        Invoice.objects.filter(pk=self.pk).update(total=self.total, final_total=self.final_total)


class MaterialType(models.Model):
    name = models.CharField(max_length=512)
    description = models.TextField(null=True, blank=True)
    display_flag = models.BooleanField()
    display_order = models.FloatField()
    created_date = models.DateTimeField(default=datetime.datetime.now)

    class Meta:
        verbose_name = "Material Type"
        verbose_name_plural = "Material Types"

    def __str__(self):
        """Returns string representation of object"""
        return self.name


UNITS = (("1", "Tempo/Piago"), ("2", "Bags"), ("3", "Nos"))
PHASE = (("1", "Phase One"), ("2", "Phase Two"), ("3", "Phase Three"))


class InvoiceItems(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE)
    material_type = models.ForeignKey(MaterialType, on_delete=models.CASCADE)
    slum = models.ForeignKey(Slum, on_delete=models.CASCADE)
    household_numbers = JSONField()
    phase = models.CharField(max_length=2, choices=PHASE, null=True, blank=True)
    quantity = models.FloatField(default=0)
    unit = models.CharField(max_length=100, choices=UNITS, null=True, blank=True)
    rate = models.FloatField(default=0)
    tax = models.FloatField(default=0)
    total = models.FloatField(default=0)
    created_on = models.DateTimeField(default=datetime.datetime.now)
    created_by = models.ForeignKey(
        User, related_name="invoiceitem_created_by", on_delete=models.DO_NOTHING
    )
    modified_on = models.DateTimeField(default=datetime.datetime.now)
    modified_by = models.ForeignKey(
        User, related_name="invoiceitem_modified_by", on_delete=models.DO_NOTHING
    )

    class Meta:
        verbose_name = "Invoice item"
        verbose_name_plural = "Invoice items"

    def __str__(self):
        """Returns string representation of object"""
        return self.material_type.name

    def computed_total(self):
        return item_total(self.household_numbers, self.quantity, self.rate, self.tax)


class SBMUpload(models.Model):
    """
    SBM upload detials
    """

    slum = models.ForeignKey(Slum, on_delete=models.CASCADE)
    household_number = models.CharField(max_length=5)
    name = models.CharField(max_length=512)
    application_id = models.CharField(max_length=512, null=True, blank=True)
    phone_number = models.CharField(max_length=15, null=True, blank=True)
    aadhar_number = models.CharField(max_length=15, null=True, blank=True)
    photo_uploaded = models.BooleanField(default=False)
    photo_verified = models.BooleanField(default=False)
    photo_approved = models.BooleanField(default=False)
    application_verified = models.BooleanField(default=False)
    application_approved = models.BooleanField(default=False)
    sbm_comment = models.TextField(null=True, blank=True)
    created_date = models.DateTimeField(default=datetime.datetime.now)

    class Meta:
        unique_together = ("slum", "household_number")
        verbose_name = "SBM application upload"
        verbose_name_plural = "SBM application uploads"

    def __str__(self):
        return self.household_number


STATUS_CHOICES = (
    ("1", "Agreement done"),
    ("2", "Agreement cancel"),
    ("3", "Material not given"),
    ("4", "Construction not started"),
    ("5", "Under construction"),
    ("6", "Completed"),
    ("7", "Written-off"),
)


class ToiletConstruction(models.Model):
    """
    Toilet construction track of dates at each level of construction.
    """

    slum = models.ForeignKey(Slum, on_delete=models.CASCADE)
    household_number = models.CharField(max_length=5)
    pocket = models.IntegerField(null=True, blank=True)
    agreement_date = models.DateField(null=True, blank=True)
    agreement_cancelled = models.NullBooleanField(null=True, blank=True)
    septic_tank_date = models.DateField(null=True, blank=True)
    phase_one_material_date = models.DateField(null=True, blank=True)
    phase_two_material_date = models.DateField(null=True, blank=True)
    phase_three_material_date = models.DateField(null=True, blank=True)
    completion_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        choices=STATUS_CHOICES, max_length=2, null=True, blank=True
    )
    comment = models.TextField(null=True, blank=True)
    p1_material_shifted_to = models.CharField(max_length=5, null=True, blank=True)
    p2_material_shifted_to = models.CharField(max_length=5, null=True, blank=True)
    p3_material_shifted_to = models.CharField(max_length=5, null=True, blank=True)
    st_material_shifted_to = models.CharField(max_length=5, null=True, blank=True)
    use_of_toilet = models.DateField(null=True, blank=True)
    toilet_connected_to = models.DateField(null=True, blank=True)
    factsheet_done = models.DateField(null=True, blank=True)
    source_uuid = models.CharField(max_length=100, null=True, blank=True)
    FORM_DAILY_REPORTING = "daily_reporting"
    FORM_TRACKING = "tracking"
    SOURCE_FORMS = (
        (FORM_DAILY_REPORTING, "Daily Reporting"),
        (FORM_TRACKING, "Toilet Material & Construction Tracking"),
    )
    source_form = models.CharField(
        max_length=20, choices=SOURCE_FORMS, blank=True, default="",
        help_text="AVNI form the row was last saved from; blank for Kobo, upload and admin rows",
    )
    material_support_type = models.CharField(max_length=100, null=True, blank=True)
    # The AVNI entry a write-off came from. Status "7" without it is an old write-off: frozen (mastersheet/writeoff.py).
    written_off_uuid = models.CharField(max_length=100, null=True, blank=True, editable=False)

    class Meta:
        permissions = (
            ("can_view_mastersheet", "Can view the mastersheet"),
            ("can_view_mastersheet_members", "Can view family members on the mastersheet"),
            ("can_sync_toilet_status", "Can sync toilet status"),
            ("can_upload_mastersheet", "Can upload mastersheet"),
            ("can_delete_kobo_record", "Can delete kobo record"),
            ("can_view_mastersheet_report", "Can view mastersheet report"),
            ("can_export_mastersheet_report", "Can export mastersheet report"),
        )
        unique_together = ("slum", "household_number")
        verbose_name = "Toilet construction progress"
        verbose_name_plural = "Toilet construction progress"

    def __str__(self):
        return str(self.household_number) + ", " + str(self.slum)

    @staticmethod
    def get_status_display(z):
        return STATUS_CHOICES[int(z) - 1][1]

    @staticmethod
    def check_bool(s):
        if str(s).lower() == "yes" or str(s).lower() == "true":
            return True
        else:
            return False

    def update_model(self, df1):

        if check_bool(df1.loc["Agreement Cancelled"]) is not False:
            self.agreement_cancelled = True
        else:
            self.agreement_cancelled = False

        if not self.agreement_date:
            self.agreement_date = (
                df1.loc["Date of Agreement"]
                if pandas.isnull(df1.loc["Date of Agreement"]) is False
                else None
            )

        if not self.septic_tank_date:
            self.septic_tank_date = (
                df1.loc["Date of Septic Tank supplied"]
                if pandas.isnull(df1.loc["Date of Septic Tank supplied"]) is False
                else None
            )

        if not self.phase_one_material_date:
            self.phase_one_material_date = (
                df1.loc["Material Supply Date 1st"]
                if pandas.isnull(df1.loc["Material Supply Date 1st"]) is False
                else None
            )

        if not self.phase_two_material_date:
            self.phase_two_material_date = (
                df1.loc["Material Supply Date-2nd"]
                if pandas.isnull(df1.loc["Material Supply Date-2nd"]) is False
                else None
            )

        if not self.phase_three_material_date:
            self.phase_three_material_date = (
                df1.loc["Material Supply Date-3rd"]
                if pandas.isnull(df1.loc["Material Supply Date-3rd"]) is False
                else None
            )

        if not self.completion_date:
            self.completion_date = (
                df1.loc["Construction Completion Date"]
                if pandas.isnull(df1.loc["Construction Completion Date"]) is False
                else None
            )

        if not self.pocket:
            self.pocket = (
                df1.loc["Pocket"] if pandas.isnull(df1.loc["Pocket"]) is False else None
            )

        if not self.comment:
            self.comment = df1.loc["Comment"]

        stat = df1.loc["Final Status"]
        for j in range(len(STATUS_CHOICES)):
            if str(STATUS_CHOICES[j][1]).lower() == str(stat).lower():
                self.status = STATUS_CHOICES[j][0]

        self.save()

    def check_n(self, s):
        if pandas.isnull(s):
            return None
        else:
            return s


class ActivityType(models.Model):
    """
    Types of Community mobilization activities
    """

    name = models.CharField(max_length=512)
    key = models.CharField(max_length=2)
    display_flag = models.BooleanField(default=False)
    display_order = models.FloatField()

    class Meta:
        verbose_name = "Activity type"
        verbose_name_plural = "Activity types"

    def __str__(self):
        return self.name


class CommunityMobilization(models.Model):
    """
    Track of household that were present for that particular mobilization activity.
    """

    slum = models.ForeignKey(Slum, on_delete=models.CASCADE)
    household_number = JSONField(null=True, blank=True)
    activity_type = models.ForeignKey(ActivityType, on_delete=models.CASCADE)
    activity_date = models.DateField(default=datetime.datetime.now)

    class Meta:
        unique_together = ("slum", "activity_type", "activity_date")
        verbose_name = "Community mobilization"
        verbose_name_plural = "Community mobilization"

    def __str__(self):
        return self.slum.name + "-" + self.activity_type.name


class CommunityMobilizationActivityAttendance(models.Model):
    """Details of mobilization activities attended by household members"""

    activity_type = models.ForeignKey(ActivityType, on_delete=models.CASCADE)
    date_of_activity = models.DateTimeField()
    household_number = models.CharField(max_length=10)
    slum = models.ForeignKey(Slum, on_delete=models.CASCADE)
    city = models.ForeignKey(City, on_delete=models.CASCADE)
    males_attended_activity = models.IntegerField()
    females_attended_activity = models.IntegerField()
    other_gender_attended_activity = models.IntegerField()
    girls_attended_activity = models.IntegerField()
    boys_attended_activity = models.IntegerField()

    def __str__(self):
        return str(self.activity_type) + "-" + self.household_number


class KoboDDSyncTrack(models.Model):
    """
    Sync date track for each slum. The data will be pulled from kobotoolbox and accordingly date will be updated.
    """

    slum = models.ForeignKey(Slum, on_delete=models.CASCADE)
    sync_date = models.DateTimeField()
    created_on = models.DateTimeField(default=datetime.datetime.now)
    created_by = models.ForeignKey(User, on_delete=models.DO_NOTHING)

    class Meta:
        unique_together = ("slum", "sync_date")
        verbose_name = "KoBo daily reporting sync"
        verbose_name_plural = "KoBo daily reporting sync"

    def __str__(self):
        return self.slum.name + "-" + str(self.sync_date)


@receiver(pre_save, sender=ToiletConstruction)
def update_status(sender, instance, **kwargs):
    # instance.status = STATUS_CHOICES[4][0]#Under Construction
    if instance.status != STATUS_CHOICES[6][0]:
        if instance.agreement_cancelled is None:
            instance.status = ""
        if instance.agreement_date is None:
            instance.status = ""
        if instance.agreement_date:
            instance.status = STATUS_CHOICES[2][0]  # material not given

        """
            The method below is put in place because some unexpected data format ('Timestamp') was found with some
            agreement_date. The method covers inconsistencies only for agreement date. Requirement may arise in furture 
            to inculcate other date fields also.  
        """
        if type(instance.agreement_date) != datetime.date and instance.agreement_date:
            instance.agreement_date = instance.agreement_date.to_datetime()
            instance.agreement_date = instance.agreement_date.date()

        if (
            (instance.phase_one_material_date is None)
            and instance.agreement_date
            and (
                datetime.date.today() - instance.agreement_date
                > datetime.timedelta(days=8)
            )
        ):
            instance.status = STATUS_CHOICES[2][0]  # material not given

        if (
            instance.phase_one_material_date
            or instance.phase_two_material_date
            or instance.phase_three_material_date
        ):
            instance.status = STATUS_CHOICES[4][0]  # Under Construction

        if instance.completion_date:
            instance.status = STATUS_CHOICES[5][0]  # completed

        if instance.agreement_cancelled:
            instance.status = STATUS_CHOICES[1][0]  # agreement cancelled
    # if instance.p1_material_shifted_to is not None and instance.p2_material_shifted_to is not None instance.p3_material_shifted_to is not None instance.st_material_shifted_to is not None:
    # if len(instance.p1material_shifted_to) != 0 and len(instance.p2material_shifted_to) != 0 and len(instance.p3material_shifted_to) != 0 and len(instance.st_material_shifted_to) != 0:
    # instance.status = STATUS_CHOICES[1][0]#agreement cancelled


def is_old_write_off(slum, household_number):
    """Whether this house of the slum is an old write-off, whatever way its number is typed (43, "043")."""
    numbers = ToiletConstruction.objects.filter(frozen_q(), slum=slum).values_list("household_number", flat=True)
    return household_key(household_number) in {household_key(number) for number in numbers}


@receiver(pre_save, sender=ToiletConstruction)
def handle_shifted_material(sender, instance, **kwargs):
    """Material shifted to another house moves its date there. An old write-off neither gives nor takes: it stays as it is."""
    if is_frozen(instance):
        return
    temp = {}
    temp["slum"] = instance.slum
    temp["defaults"] = {"agreement_cancelled": False}
    temp["flag"] = False

    if instance.p1_material_shifted_to is not None:
        flag = True
        try:
            hh_does_exist = ToiletConstruction.objects.get(
                slum=instance.slum, household_number=instance.p1_material_shifted_to
            )
            if hh_does_exist.phase_one_material_date:
                flag = False
        except Exception as e:
            pass
        if is_old_write_off(instance.slum, instance.p1_material_shifted_to):
            flag = False
        if (
            flag
            and len(instance.p1_material_shifted_to) != 0
            and instance.phase_one_material_date is not None
        ):
            temp["flag"] = True
            temp["household_number"] = int(instance.p1_material_shifted_to)
            temp["defaults"][
                "phase_one_material_date"
            ] = instance.phase_one_material_date
            instance.phase_one_material_date = None

    if instance.p2_material_shifted_to is not None:
        flag = True
        try:
            hh_does_exist = ToiletConstruction.objects.get(
                slum=instance.slum, household_number=instance.p2_material_shifted_to
            )
            if hh_does_exist.phase_two_material_date:
                flag = False
        except Exception as e:
            pass
        if is_old_write_off(instance.slum, instance.p2_material_shifted_to):
            flag = False
        if (
            flag
            and len(instance.p2_material_shifted_to) != 0
            and instance.phase_two_material_date is not None
        ):
            temp["flag"] = True
            temp["household_number"] = int(instance.p2_material_shifted_to)
            temp["defaults"][
                "phase_two_material_date"
            ] = instance.phase_two_material_date
            instance.phase_two_material_date = None

    if instance.p3_material_shifted_to is not None:
        flag = True
        try:
            hh_does_exist = ToiletConstruction.objects.get(
                slum=instance.slum, household_number=instance.p3_material_shifted_to
            )
            if hh_does_exist.phase_three_material_date:
                flag = False
        except Exception as e:
            pass
        if is_old_write_off(instance.slum, instance.p3_material_shifted_to):
            flag = False
        if (
            flag
            and len(instance.p3_material_shifted_to) != 0
            and instance.phase_three_material_date is not None
        ):
            temp["flag"] = True
            temp["household_number"] = int(instance.p3_material_shifted_to)
            temp["defaults"][
                "phase_three_material_date"
            ] = instance.phase_three_material_date
            instance.phase_three_material_date = None

    if instance.st_material_shifted_to is not None:
        flag = True
        try:
            hh_does_exist = ToiletConstruction.objects.get(
                slum=instance.slum, household_number=instance.st_material_shifted_to
            )
            if hh_does_exist.phase_septic_tank_material_date:
                flag = False
        except Exception as e:
            pass
        if is_old_write_off(instance.slum, instance.st_material_shifted_to):
            flag = False
        if (
            flag
            and len(instance.st_material_shifted_to) != 0
            and instance.septic_tank_date is not None
        ):
            temp["flag"] = True
            temp["household_number"] = int(instance.st_material_shifted_to)
            temp["defaults"]["septic_tank_date"] = instance.septic_tank_date
            instance.septic_tank_date = None

    if temp["flag"]:
        del temp["flag"]
        if (
            (instance.phase_one_material_date is None)
            and (instance.phase_two_material_date is None)
            and (instance.phase_three_material_date is None)
            and instance.agreement_date
            and (
                datetime.date.today() - instance.agreement_date
                > datetime.timedelta(days=8)
            )
        ):
            if instance.slum.electoral_ward.administrative_ward.city.id == 4:
                if instance.septic_tank_date is None:
                    temp["defaults"]["status"] = STATUS_CHOICES[2][0]
                else:
                    temp["defaults"]["status"] = STATUS_CHOICES[4][0]
            else:
                temp["defaults"]["status"] = STATUS_CHOICES[2][0]

        TC_instance, is_created = ToiletConstruction.objects.update_or_create(**temp)
        TC_instance.save()


@receiver(pre_save, sender=InvoiceItems)
def check_duplicate_house(sender, instance, **kwargs):
    """A house gets a material once per slum; the admin form says the same before the save gets here."""
    if not isinstance(instance.household_numbers, list):
        raise ValidationError("household_numbers must be a list of household numbers.")
    repeats = repeated_households(instance.slum, instance.material_type, instance.household_numbers, instance.id)
    if repeats:
        raise ValidationError([
            "Slum : %s(%s), household numbers %s are repeated in %s and %s"
            % (instance.slum, instance.slum_id, ", ".join(houses), other.invoice, instance.invoice)
            for other, houses in repeats
        ])


def check_bool(s):
    if str(s).lower() == "yes" or str(s).lower() == "true":
        return True
    else:
        return False
