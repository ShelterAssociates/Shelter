"""One setup step for monitoring: every seed it needs, in order. Safe to run again. Mails stay off."""

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

STEPS = (
    ("verification_refresh", "local copy of verification items"),
    ("seed_notification_config", "contacts, mail purposes (off) and jobs"),
    ("seed_monitoring_holidays", "holidays"),
    ("seed_menu", "side menu"),
    ("monitoring_refresh", "first build of the list"),
)


class Command(BaseCommand):
    help = "Run every setup step monitoring needs, in order (no AVNI calls, city mails stay off)."

    def handle(self, *args, **options):
        for number, (name, what) in enumerate(STEPS, start=1):
            self.stdout.write("step {} of {}: {} ({})".format(number, len(STEPS), name, what))
            try:
                call_command(name, stdout=self.stdout)
            except Exception as error:  # noqa: BLE001 - named, then stopped; the rest would build on a missing step
                raise CommandError("Stopped at {}: {}. Fix it and run monitoring_setup again.".format(name, error))
        self.stdout.write(self.style.SUCCESS("Monitoring is set up. City mails are off until monitoring_team_emails."))
