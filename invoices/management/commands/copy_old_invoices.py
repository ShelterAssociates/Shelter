"""Copy the old screen's bills into the invoices tables (dry run unless --apply), with a replay workbook."""

import datetime

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from invoices import copying


class Command(BaseCommand):
    help = "Copy old mastersheet bills into the invoices tables; never overwrites a bill changed in the new page."

    def add_arguments(self, parser):
        parser.add_argument("--user", help="Username the copies are recorded under; default the first superuser")
        parser.add_argument("--apply", action="store_true", help="Write; without it nothing is kept")
        parser.add_argument("--report", metavar="XLSX", help="Write the replay workbook here")
        parser.add_argument("--today", help="YYYY-MM-DD; default today")

    def handle(self, *args, **options):
        users = User.objects.filter(username=options["user"]) if options["user"] else \
            User.objects.filter(is_superuser=True, is_active=True).order_by("id")
        user = users.first()
        if user is None:
            raise CommandError("Give --user with an existing username.")
        today = datetime.datetime.strptime(options["today"], "%Y-%m-%d").date() if options["today"] else datetime.date.today()
        report = copying.copy_all(user, apply=options["apply"], today=today)
        for line in copying.summary_lines(report):
            self.stdout.write(line)
        if options["report"]:
            copying.write_report(report, options["report"])
            self.stdout.write("Workbook: {}".format(options["report"]))
        if not options["apply"]:
            self.stdout.write("Dry run: nothing written. Add --apply to write.")
