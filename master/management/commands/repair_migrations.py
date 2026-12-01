"""Record migrations whose changes the database already has, and run the steps it lacks (master/migration_repair.py)."""

from django.core.management.base import BaseCommand

from master.migration_repair import repair


class Command(BaseCommand):
    help = (
        "Make django_migrations match the tables, so `migrate` runs again. Dry run unless --apply. "
        "Migrations already in the database are recorded; missing steps are run with --apply; data steps "
        "(RunPython/RunSQL) cannot be checked and need --trust-unchecked."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Record and run; without it nothing changes")
        parser.add_argument("--trust-unchecked", action="store_true", help="Also record migrations with data steps")
        parser.add_argument("--app", action="append", dest="apps", help="Only these apps (repeatable)")

    def handle(self, *args, **options):
        summary = repair(apply=options["apply"], trust_unchecked=options["trust_unchecked"], apps=options["apps"],
                         out=self.stdout.write)
        verb = "" if options["apply"] else "would be "
        self.stdout.write("")
        self.stdout.write("{} migrations {}recorded as already in the database".format(len(summary["recorded"]), verb))
        self.stdout.write("{} migrations {}recorded after running their missing steps".format(len(summary["ran"]), verb))
        for key in summary["waiting"]:
            self.stdout.write("not recorded: " + key)
        if not options["apply"]:
            self.stdout.write("Dry run: nothing changed. Run again with --apply.")
