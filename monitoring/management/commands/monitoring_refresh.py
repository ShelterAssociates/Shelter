"""Build (or rebuild) the monitoring list from the local copy of AVNI data. No AVNI calls."""

from django.core.management.base import BaseCommand

from master.models import City
from monitoring.services import build


class Command(BaseCommand):
    help = "Build the monitoring list from the local database (no AVNI calls)."

    def add_arguments(self, parser):
        parser.add_argument("--city", help="Only this city.")

    def handle(self, *args, **options):
        cities = City.objects.select_related("name")
        if options["city"]:
            cities = [city for city in cities if str(city).lower() == options["city"].lower()]
        for city in cities:
            totals = build.refresh_city(city)
            self.stdout.write("{}: {}".format(city, ", ".join("{} {}".format(key, value) for key, value in sorted(totals.items())) or "nothing"))
