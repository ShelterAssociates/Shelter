"""Put back household rows removed while AVNI still held a live registration for them."""

from django.core.management.base import BaseCommand, CommandError

from avni.sync import household_restore


def listed(values):
    """["383,559", "572"] -> ["383", "559", "572"]."""
    return [part.strip() for value in values for part in str(value).split(",") if part.strip()]


class Command(BaseCommand):
    help = ("--find lists the households live in AVNI that have no row; --rows FILE puts the rows and members "
            "of an export_removed_households file back (only with --apply).")

    def add_arguments(self, parser):
        parser.add_argument("--find", action="store_true", help="List the households of --slum that AVNI holds live with no row.")
        parser.add_argument("--slum", action="append", default=[], help="slum id; repeatable, or a comma-separated list")
        parser.add_argument("--household", action="append", default=[], help="only these household numbers (with --find)")
        parser.add_argument("--report", default="restore_households_report.csv", help="CSV --find writes.")
        parser.add_argument("--rows", help="File from export_removed_households: its rows are put back.")
        parser.add_argument("--apply", action="store_true", help="Write (default only counts).")

    def handle(self, *args, **options):
        if options["find"]:
            slum_ids = [int(value) for value in listed(options["slum"])]
            if not slum_ids:
                raise CommandError("--find needs --slum ID[,ID...].")
            household_restore.find(slum_ids, numbers=listed(options["household"]), report=options["report"],
                                   out=self.stdout.write)
        elif options["rows"]:
            household_restore.restore(options["rows"], apply=options["apply"], out=self.stdout.write)
        else:
            raise CommandError("Give --find --slum ID[,ID...] or --rows FILE.")
