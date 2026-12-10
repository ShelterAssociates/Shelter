"""Write the rows of the households in a restore_households report, as an older database copy holds them."""

from django.core.management.base import BaseCommand

from avni.sync import household_restore


class Command(BaseCommand):
    help = ("Export the rows, follow-ups and members of the households in a restore_households --find report from this "
            "database (or --database-name, a copy on the same server), for restore_households --rows. Internal data.")

    def add_arguments(self, parser):
        parser.add_argument("--report", required=True, help="The CSV restore_households --find wrote.")
        parser.add_argument("--out", required=True, help="File to write (JSON lines).")
        parser.add_argument("--database-name", help="Read from this database on the default server instead.")

    def handle(self, *args, **options):
        household_restore.export_rows(options["report"], options["out"], options["database_name"], out=self.stdout.write)
