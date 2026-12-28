import datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from invoices import bills, compose, rates, setup, sources
from invoices.models import KIT_TYPES, KitItem, Material, SetupChange, Vendor, VendorRate
from master.models import City

"""Quantity per house by city and phase, as on Navkar's bill NH-45/2026-27 and New Alfa's door bills."""
KITS = {
    "Navi Mumbai": {
        "p2": (("12x18 Tiles", "4"), ("Tiles 12x12", "1"), ('Pan (16"X20")', "1"), ("P-Trap", "1"), ('4"Pipe (10 FT)', "1"),
               ('4"Plug Bend', "1"), ('4"Tee', "1"), ("75MM Vent Cowel", "1"), ("White Cement (1 kg)", "1"),
               ("Solvent/Solution (100 ml)", "1")),
        "p3": (("Door", "1"),),
    },
}
"""City, vendor and the name AVNI uses for it."""
VENDOR_NAMES = (("Navi Mumbai", "New Alfa", "New Alfa traders"),)
"""Rates typed with the day of entry as start day: city, vendor, that day, materials. They start on RATES_FROM instead."""
RATES_FROM = datetime.date(2026, 10, 1)
RATE_DAYS = (
    ("Navi Mumbai", "Navkar Hardware and Trading", datetime.date(2026, 12, 24),
     ("P-Trap", "Solvent/Solution (100 ml)", "12x18 Tiles", "75MM Vent Cowel")),
    ("Navi Mumbai", "Navkar Hardware and Trading", datetime.date(2026, 12, 19),
     ('Pan (16"X20")', '4"Pipe (10 FT)', '4"Plug Bend', '4"Tee', "White Cement (1 kg)")),
    ("Navi Mumbai", "New Alfa", datetime.date(2026, 12, 25), ("Door",)),
    ("Navi Mumbai", "M S BUILDPRO", datetime.date(2026, 12, 19), ("Bricks", "River Sand")),
)


class Command(BaseCommand):
    help = "Adds the kits (quantity per house) and AVNI vendor names a city needs for billing and moves RATE_DAYS; what is there is kept."

    def add_arguments(self, parser):
        parser.add_argument("--user", help="Username the rows are recorded under; default the first administrator")
        parser.add_argument("--dry-run", action="store_true", help="Show what would be added; nothing is kept")

    def handle(self, *args, **options):
        user = User.objects.filter(username=options["user"]).first() if options["user"] else User.objects.filter(
            is_superuser=True, is_active=True).order_by("id").first()
        if user is None:
            raise CommandError("No active administrator to record the rows under; give --user.")
        with transaction.atomic():
            for city_name, phases in KITS.items():
                self.kits(user, self.city(city_name), phases)
            for city_name, vendor_name, avni_name in VENDOR_NAMES:
                self.vendor_name(user, self.city(city_name), vendor_name, avni_name)
            for city_name, vendor_name, typed, names in RATE_DAYS:
                self.rate_days(user, self.city(city_name), vendor_name, typed, names)
            if options["dry_run"]:
                transaction.set_rollback(True)
                self.stdout.write("Dry run: nothing written.")

    def city(self, name):
        found = [city for city in City.objects.select_related("name") if str(city) == name]
        if len(found) != 1:
            raise CommandError("{} cities named {}; nothing written.".format(len(found), name))
        return found[0]

    def kits(self, user, city, phases):
        City.objects.select_for_update().get(pk=city.pk)
        start, added, kept = compose.challan_from(city), 0, 0
        for phase, items in phases.items():
            for name, quantity in items:
                material = Material.objects.filter(name=name, phase=phase, is_active=True).first()
                if material is None:
                    raise CommandError("No active material {} in {}; nothing written.".format(name, phase))
                for kit_type, label in KIT_TYPES:
                    if KitItem.objects.filter(city=city, kit_type=kit_type, phase=phase, material=material).exists():
                        kept += 1
                        continue
                    KitItem.objects.create(city=city, kit_type=kit_type, phase=phase, material=material,
                                           qty_per_house=Decimal(quantity), valid_from=start, created_by=user)
                    added += 1
                self.stdout.write("{} {}: {} x {}".format(city, phase, name, quantity))
        self.stdout.write("{} kit rows from {}: {} added, {} already there.".format(
            city, start.strftime("%d-%b-%Y"), added, kept))

    def vendor_name(self, user, city, vendor_name, avni_name):
        vendor = Vendor.objects.filter(city=city, name=vendor_name).first()
        if vendor is None:
            raise CommandError("{} has no vendor named {}; nothing written.".format(city, vendor_name))
        current = sources.vendors_by_city().get(city.id, {}).get(avni_name)
        if current is not None:
            self.stdout.write("{}: {} already stands for {}.".format(city, avni_name, current))
            return
        try:
            with transaction.atomic():
                setup.map_name(user, vendor, avni_name)
        except IntegrityError:
            raise CommandError("Run makemigrations and migrate for invoices first; nothing written.")
        except bills.Refused as problem:
            raise CommandError("{}; nothing written.".format(problem.message))
        self.stdout.write("{}: {} now stands for {}.".format(city, avni_name, vendor))

    def rate_days(self, user, city, vendor_name, typed, names):
        """A rate that is locked, starts on another day, or was corrected since it was typed is left alone."""
        for name in names:
            row = VendorRate.objects.filter(vendor__city=city, vendor__name=vendor_name, material__name=name, valid_from=typed,
                                            stops=False, version__isnull=True).select_related("vendor").last()
            if row is None or SetupChange.objects.filter(kind="rate", object_id=row.vendor_id, field=name[:40]).exists():
                self.stdout.write("{}, {}: start day left as it is.".format(vendor_name, name))
                continue
            try:
                rates.edit_rate(user, row.vendor, {"row": row.pk, "rate": str(row.rate), "gst_percent": str(row.gst_percent),
                                                   "valid_from": RATES_FROM.isoformat()})
            except bills.Refused as problem:
                raise CommandError("{}, {}: {}; nothing written.".format(vendor_name, name, problem.message))
            self.stdout.write("{}, {}: starts {} (was {}).".format(vendor_name, name, rates.day_text(RATES_FROM), rates.day_text(typed)))
