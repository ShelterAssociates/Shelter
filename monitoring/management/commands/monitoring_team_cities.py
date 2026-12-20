"""Load or export which cities each team leader sees on the Monitoring page."""

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from openpyxl import Workbook, load_workbook

from master.models import City
from monitoring.models import TeamCity
from monitoring.permissions import in_group
from monitoring.services import summary


class Command(BaseCommand):
    help = "monitoring_team_cities --load file.xlsx [--dry-run] | --export file.xlsx"

    def add_arguments(self, parser):
        parser.add_argument("--load", help="Excel with columns User (username), City: adds those assignments.")
        parser.add_argument("--export", help="Write the assignments and the cities without a team leader to this Excel.")
        parser.add_argument("--dry-run", action="store_true", help="Only say what would be added.")

    def handle(self, *args, **options):
        if bool(options["load"]) == bool(options["export"]):
            raise CommandError("Give exactly one of --load or --export.")
        if options["export"]:
            return self.export(options["export"])
        self.load(options["load"], options["dry_run"])

    def export(self, path):
        book = Workbook()
        sheet = book.active
        sheet.title = "Assignments"
        sheet.append(["User", "City"])
        for row in TeamCity.objects.select_related("user", "city__name").order_by("user__username"):
            sheet.append([row.user.username, str(row.city)])
        lacking = book.create_sheet("No team leader")
        lacking.append(["City", "Houses to monitor"])
        found = summary.unassigned()
        for row in found:
            lacking.append([row["city"], row["houses"]])
        book.save(path)
        self.stdout.write("wrote {} assignments and {} cities without a team leader to {}".format(TeamCity.objects.count(), len(found), path))

    def load(self, path, dry_run):
        rows = list(load_workbook(path, read_only=True).active.iter_rows(values_only=True))
        if not rows:
            raise CommandError("The file is empty.")
        head = [str(cell or "").strip().lower() for cell in rows[0]]
        if not {"user", "city"} <= set(head):
            raise CommandError("The first row must have the columns User and City.")
        at = {name: head.index(name) for name in ("user", "city")}
        cities = list(City.objects.select_related("name"))
        added, existing, problems, notes, seen = 0, 0, [], set(), set()
        for number, row in enumerate(rows[1:], start=2):
            user_text, city_text = (str(row[at[name]] or "").strip() for name in ("user", "city"))
            if not (user_text or city_text):
                continue
            user = User.objects.filter(username__iexact=user_text).first()
            found = [city for city in cities if str(city).lower() == city_text.lower()]
            if user is None or len(found) != 1:
                problems.append("row {}: {}".format(number, "no user {}".format(user_text) if user is None else
                                                    "{} city(ies) named {}".format(len(found), city_text)))
                continue
            if not in_group(user, "Team leader"):
                notes.add(user.username)
            if (user.id, found[0].id) in seen or TeamCity.objects.filter(user=user, city=found[0]).exists():
                existing += 1
            else:
                seen.add((user.id, found[0].id))
                added += 1
                if not dry_run:
                    TeamCity.objects.get_or_create(user=user, city=found[0])
        self.stdout.write("{} {}, already there {}, problems {}".format("would add" if dry_run else "added", added, existing, len(problems)))
        for line in problems:
            self.stdout.write("  " + line)
        if notes:
            self.stdout.write("not in group Team leader (they cannot open the page): " + ", ".join(sorted(notes)))
