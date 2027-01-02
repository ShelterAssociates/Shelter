"""The database lock on old write-offs (mastersheet/writeoff.py), and their list for a before/after comparison."""

import json

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from mastersheet import writeoff


class Command(BaseCommand):
    help = ("Old write-offs (status 7 without an AVNI entry) are locked in the database. --check says whether the lock is on, "
            "--list prints every one with all its columns, always in the same order.")

    def add_arguments(self, parser):
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--install", action="store_true", help="Put the lock on (every migrate does this too).")
        action.add_argument("--remove", action="store_true",
                            help="Take the lock off, for a correction by hand or before un-migrating the column. The next migrate puts it back.")
        action.add_argument("--check", action="store_true", help="Fails when the lock is not on.")
        action.add_argument("--list", action="store_true", help="One line per old write-off. Also works before the migration.")

    def handle(self, *args, **options):
        if options["install"]:
            if not writeoff.install_lock(connection):
                raise CommandError("Not installed: run makemigrations and migrate for mastersheet first.")
            self.stdout.write("The lock on old write-offs is on.")
        elif options["remove"]:
            writeoff.remove_lock(connection)
            self.stdout.write("The lock on old write-offs is OFF. Put it back with --install.")
        elif options["check"]:
            if not writeoff.lock_installed(connection):
                raise CommandError("The lock on old write-offs is NOT on. Run: manage.py writeoff_lock --install")
            self.stdout.write("The lock on old write-offs is on.")
        else:
            self.list()

    def list(self):
        """`written_off_uuid` is left out (it is empty in all of them), so a list from before the migration compares equal."""
        old_only = " AND COALESCE({}, '') = ''".format(writeoff.COLUMN) if writeoff.has_column(connection) else ""
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM {} WHERE status = %s{} ORDER BY slum_id, household_number, id".format(
                writeoff.TABLE, old_only), [writeoff.WRITTEN_OFF])
            names = [column[0] for column in cursor.description]
            rows = [dict(zip(names, values)) for values in cursor.fetchall()]
        for row in rows:
            row.pop(writeoff.COLUMN, None)
            self.stdout.write("slum {} house {} {}".format(row["slum_id"], row["household_number"],
                                                           json.dumps(row, sort_keys=True, default=str)))
        self.stderr.write("{} old write-off(s)".format(len(rows)))
