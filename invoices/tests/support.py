"""Fixtures for the invoices tests: cities, slums, users, vendors, materials, rate cards and kits."""

import datetime
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.utils import timezone

from avni.tests.support import make_city, make_slum  # noqa: F401
from invoices.models import KitItem, Material, Vendor, VendorRate

DAY = datetime.date
NOW = timezone.make_aware(datetime.datetime(2026, 12, 18, 10, 0))


def make_user(name, *groups, superuser=False):
    person = User.objects.create_user(name, email=name + "@shelter-associates.org", password="pw",
                                      is_superuser=superuser, is_staff=superuser)
    for group in groups:
        person.groups.add(Group.objects.get_or_create(name=group)[0])
    return person


def make_vendor(city, name="Shree Sai Krupa Enterprises", gst_mode="added", **fields):
    return Vendor.objects.create(name=name, city=city, gst_mode=gst_mode, **fields)


def make_material(name="Bricks-230 Phase-1", phase="p1", unit="3", order=1):
    return Material.objects.create(name=name, phase=phase, unit=unit, display_order=order)


def add_rate(vendor, material, rate, gst, valid_from, user):
    return VendorRate.objects.create(vendor=vendor, material=material, rate=Decimal(rate), gst_percent=Decimal(gst),
                                     valid_from=valid_from, created_by=user)


def add_kit(city, kit_type, phase, material, qty, valid_from, user):
    return KitItem.objects.create(city=city, kit_type=kit_type, phase=phase, material=material,
                                  qty_per_house=Decimal(qty), valid_from=valid_from, created_by=user)


def sanitation_city(city):
    """A city counts in Invoices only where the sanitation programme has data: one toilet construction row."""
    from mastersheet.models import ToiletConstruction

    ToiletConstruction.objects.create(slum=make_slum(city, name="Sanitation " + str(city), code="SN{}".format(city.id)),
                                      household_number="1")
    return city


class Case(TestCase):
    def setUp(self):
        from invoices.models import BOTH, BillEntrySwitch

        BillEntrySwitch.objects.create(pk=1, mode=BOTH)
        self.city = make_city("Navi Mumbai")
        self.slum = make_slum(self.city)
        sanitation_city(self.city)
        self.admin = make_user("admin", superuser=True)
        self.accounts = make_user("sunita", "Account")
        self.vendor = make_vendor(self.city)
        self.bricks = make_material()
        self.pan = make_material('Pan (16"X20") Phase-2', "p2", order=2)
        self.trap = make_material("P-Trap Phase-2", "p2", order=3)
