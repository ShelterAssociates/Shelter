"""Switch on each city's monitoring mail where someone would receive it: a To contact on its email purpose. A city
with nobody to send to stays off and is named."""

from django.core.management.base import BaseCommand

from master.models import City
from monitoring.services import mail
from notification.models import EmailPurpose


class Command(BaseCommand):
    help = "Switch on the cities' monitoring mails (those with a To contact)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only say what would be switched on.")

    def handle(self, *args, **options):
        switched, waiting = [], []
        for city in City.objects.select_related("name"):
            purpose = EmailPurpose.objects.filter(key=mail.purpose_key(str(city))).first()
            if purpose is None or purpose.is_active:
                continue
            to, _ = mail.recipients(str(city))
            if not to:
                waiting.append(str(city))
                continue
            if not options["dry_run"]:
                purpose.is_active = True
                purpose.save(update_fields=["is_active"])
            switched.append(str(city))
        verb = "would switch on" if options["dry_run"] else "switched on"
        self.stdout.write("{} {}: {}".format(verb, len(switched), ", ".join(switched) or "none"))
        if waiting:
            self.stdout.write("left off, nobody to send to: {}".format(", ".join(waiting)))
