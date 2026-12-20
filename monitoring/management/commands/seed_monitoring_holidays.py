"""Add the usual holidays the monitoring mails skip. Rows already there are kept; edit the list in Admin -> Holidays."""

import datetime

from django.core.management.base import BaseCommand

from monitoring.models import Holiday

HOLIDAYS = (
    (datetime.date(2026, 12, 25), "Christmas"), (datetime.date(2027, 1, 26), "Republic Day"),
    (datetime.date(2027, 4, 14), "Ambedkar Jayanti"), (datetime.date(2027, 5, 1), "Maharashtra Day"),
    (datetime.date(2027, 8, 15), "Independence Day"), (datetime.date(2027, 10, 2), "Gandhi Jayanti"),
)


class Command(BaseCommand):
    help = "Add the usual holidays (existing rows are kept)."

    def handle(self, *args, **options):
        added = 0
        for day, note in HOLIDAYS:
            _, created = Holiday.objects.get_or_create(date=day, defaults={"note": note})
            added += created
        self.stdout.write("holidays added: {}".format(added))
