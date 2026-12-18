"""Switch on each city team's daily data verification email (papers sent back and missing), where the team has a
To contact. A city with nobody to send to stays off and is named, so its contact can be added in admin first."""

from django.core.management.base import BaseCommand

from notification.models import EmailPurpose, EmailRecipient

PREFIX = "verification-team-"


class Command(BaseCommand):
    help = "Switch on the city teams' daily data verification emails (those with a To contact)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only say what would be switched on.")

    def handle(self, *args, **options):
        switched, waiting = [], []
        for purpose in EmailPurpose.objects.filter(key__startswith=PREFIX).order_by("key"):
            if purpose.is_active:
                continue
            if not EmailRecipient.objects.filter(purpose=purpose, kind="to").exists():
                waiting.append(purpose.display_name)
                continue
            if not options["dry_run"]:
                purpose.is_active = True
                purpose.save(update_fields=["is_active"])
            switched.append(purpose.display_name)
        verb = "would switch on" if options["dry_run"] else "switched on"
        self.stdout.write("{} {}: {}".format(verb, len(switched), ", ".join(switched) or "none"))
        if waiting:
            self.stdout.write("left off, no To contact: {}".format(", ".join(waiting)))
