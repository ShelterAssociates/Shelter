"""Move toilet records left under the number their household had before AVNI renumbered it."""

from django.core.management.base import BaseCommand

from avni.sync import renumbered_toilets


class Command(BaseCommand):
    help = "List toilet records still under a household's old number; with --apply move them to its number."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Move them (default only lists).")

    def handle(self, *args, **options):
        renumbered_toilets.run(apply=options["apply"], out=self.stdout.write)
