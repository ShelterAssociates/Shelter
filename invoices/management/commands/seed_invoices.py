"""Proposes the invoices masters in a workbook (--propose), and loads the workbook once a person has checked it (--load)."""

import datetime

import openpyxl
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from invoices import seeding


VENDOR_SHEETS = ("Vendors", "AVNI vendors")


class Command(BaseCommand):
    help = "Write the proposal workbook for vendors, materials, AVNI names, kits and rates, or load a checked one."

    def add_arguments(self, parser):
        parser.add_argument("--propose", metavar="XLSX", help="Write the proposals to this workbook")
        parser.add_argument("--today", help="YYYY-MM-DD; default today")
        parser.add_argument("--load", metavar="XLSX", help="Load a checked workbook (dry run unless --apply)")
        parser.add_argument("--user", help="Username the loaded rows are recorded under")
        parser.add_argument("--apply", action="store_true", help="Write; without it nothing is kept")
        parser.add_argument("--vendors-only", action="store_true",
                            help="Load only the Vendors sheet and the AVNI vendor names that point to them")
        parser.add_argument("--materials-in-use", action="store_true",
                            help="Switch on the materials of old-screen bills of the last --months months (default 12)")
        parser.add_argument("--months", type=int, default=12)
        parser.add_argument("--tidy-names", action="store_true",
                            help="Drop the phase and the Case 1 counts from material names (Bricks-230 Phase-1 -> Bricks)")
        parser.add_argument("--counts-now", action="store_true",
                            help="Link each AVNI count question to the material it counts (matched by name); links made are kept")
        parser.add_argument("--vendors-now", action="store_true",
                            help="Propose and load the vendors (and AVNI vendor names matched exactly) in one go, with no "
                                 "workbook to check; recorded under --user or the first administrator")

    def handle(self, *args, **options):
        if options["tidy_names"]:
            return self.tidy_names(options["user"])
        if options["counts_now"]:
            return self.counts_now(options["user"])
        if options["materials_in_use"]:
            return self.materials_in_use(options["user"], options["months"])
        if options["vendors_now"]:
            return self.vendors_now(options["user"], options["today"])
        if options["propose"]:
            return self.propose(options["propose"], options["today"])
        if options["load"]:
            return self.load(options["load"], options["user"], options["apply"], options["vendors_only"])
        raise CommandError("Give --propose <workbook> or --load <workbook> --user <username>.")

    def load(self, path, username, apply, vendors_only=False):
        user = User.objects.filter(username=username).first() if username else None
        if user is None:
            raise CommandError("Give --user with an existing username.")
        try:
            sheets = seeding.read_workbook(path)
        except (ValueError, OSError) as problem:
            raise CommandError(str(problem))
        if vendors_only:
            sheets = {name: (rows if name in VENDOR_SHEETS else []) for name, rows in sheets.items()}
        messages = seeding.validate(sheets)
        if messages:
            for message in messages:
                self.stderr.write(message)
            raise CommandError("{} problems; nothing written.".format(len(messages)))
        counts = seeding.load(sheets, user, apply=apply, now=timezone.now())
        for name, value in counts.items():
            if isinstance(value, tuple):
                self.stdout.write("{}: {} new, {} changed".format(name, *value))
            else:
                self.stdout.write("{}: {} rows added".format(name, value))
        if not apply:
            self.stdout.write("Dry run: nothing written. Add --apply to write.")

    def admin_or(self, username):
        user = User.objects.filter(username=username).first() if username else User.objects.filter(
            is_superuser=True, is_active=True).order_by("id").first()
        if user is None:
            raise CommandError("No active administrator to record the change under; give --user.")
        return user

    def tidy_names(self, username):
        from invoices import setup

        renamed = setup.tidy_material_names(self.admin_or(username))
        for before, after in renamed:
            self.stdout.write("renamed: {} -> {}".format(before, after))
        self.stdout.write("Materials renamed: {}.".format(len(renamed)))

    def counts_now(self, username):
        from invoices import setup

        made = setup.counts_from_avni(self.admin_or(username), datetime.date.today())
        for question, name in made:
            self.stdout.write("linked: {} -> {}".format(question, name))
        self.stdout.write("AVNI count questions linked: {}.".format(len(made)))

    def materials_in_use(self, username, months):
        from invoices import setup

        user = User.objects.filter(username=username).first() if username else User.objects.filter(
            is_superuser=True, is_active=True).order_by("id").first()
        if user is None:
            raise CommandError("No active administrator to record the change under; give --user.")
        names = setup.materials_in_use(user, datetime.date.today(), months)
        for name in names:
            self.stdout.write("switched on: {}".format(name))
        self.stdout.write("Materials switched on: {}.".format(len(names)))

    def vendors_now(self, username, today):
        import os
        import tempfile

        if not username:
            admin = User.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
            if admin is None:
                raise CommandError("No active administrator to record the vendors under; give --user.")
            username = admin.username
        handle, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(handle)
        try:
            self.propose(path, today)
            self.load(path, username, apply=True, vendors_only=True)
        finally:
            os.remove(path)

    def propose(self, path, today):
        day = datetime.datetime.strptime(today, "%Y-%m-%d").date() if today else datetime.date.today()
        sheets = seeding.propose(day)
        book = openpyxl.Workbook()
        notes = book.active
        notes.title = "Read me"
        notes.append(["Sheet", "What it is and what may be edited"])
        for row in seeding.READ_ME:
            notes.append(list(row))
        notes.append(["", "A blank id means not mapped. Loading refuses the whole file if any row is wrong."])
        for name, columns in seeding.SHEETS:
            sheet = book.create_sheet(name)
            sheet.append(list(columns))
            for row in sheets[name]:
                sheet.append([row[column] for column in columns])
            self.stdout.write("{}: {} rows".format(name, len(sheets[name])))
        book.save(path)
        self.stdout.write("Written to {}".format(path))
