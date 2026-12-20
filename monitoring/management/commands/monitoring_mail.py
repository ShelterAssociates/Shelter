"""Show or test-send the monitoring mail as it would go on a given day. Sends nothing real and writes no sent record:
with --to the mail goes to that address only, subject starting [TEST]."""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from monitoring import cycles
from monitoring.jobs import cities_of, preview_kind
from monitoring.services import build, mail, summary


class Command(BaseCommand):
    help = "Preview the monitoring mail for a day (--today YYYY-MM-DD); --to sends it to one address as a test."

    def add_arguments(self, parser):
        parser.add_argument("--today", help="The day to pretend it is, YYYY-MM-DD.")
        parser.add_argument("--city", help="Only this city.")
        parser.add_argument("--to", help="Send the test mail to this address.")

    def handle(self, *args, **options):
        today = cycles.parse(options["today"]) if options["today"] else timezone.localdate()
        cycle = cycles.review_cycle(today, build.floor_day())
        cities = cities_of({"city": options["city"]})
        if not cities:
            raise CommandError("No such city")
        kind = preview_kind(today, cycle)
        for city in cities:
            houses = mail.houses_for(city, cycle, today)
            todo = [house for house in houses if house["combo"]]
            self.stdout.write("{}: {} house(s), cycle {}, kind {}, {}".format(
                city, len(todo), cycles.label(cycle), kind, summary.counts(todo) or "nothing to monitor"))
            if options["to"]:
                mail.send_city(city, cycle, kind, today, options["to"])
                self.stdout.write("  test mail sent to {}".format(options["to"]))
