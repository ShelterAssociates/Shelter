"""Collect what is new to check and bring every item in step with the synced copy of AVNI."""

from django.core.management.base import BaseCommand

from verification.services import refresh


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--slum", type=int, action="append", help="Only this slum id (may be repeated)")

    def handle(self, *args, **options):
        counts = refresh.run(slum_ids=options["slum"])
        self.stdout.write(", ".join("{} {}".format(value, key) for key, value in sorted(counts.items())) or "nothing to do")
