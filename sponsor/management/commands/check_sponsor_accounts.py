"""Lists accounts whose sponsor setup is unusual, because they decide who lands on /sponsor/. Changes nothing."""

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from sponsor.landing import SPONSOR_GROUP


class Command(BaseCommand):
    help = "Lists sponsor accounts to look at: also staff, no Sponsor record, or outside the sponsor group. Read-only."

    def handle(self, *args, **options):
        members = User.objects.filter(groups__name=SPONSOR_GROUP)
        linked = User.objects.filter(sponsor__isnull=False).exclude(groups__name=SPONSOR_GROUP).distinct()
        self.section("In the sponsor group and marked as staff (they land on the sponsor page, and can still open "
                     "staff pages)", members.filter(is_staff=True, is_superuser=False))
        self.section("In the sponsor group and a superuser (they land where they did before)", members.filter(is_superuser=True))
        self.section("In the sponsor group without a Sponsor record (they see an empty page)",
                     members.filter(sponsor__isnull=True))
        self.section("Linked to a Sponsor record, not in the group, not staff (they land on the sponsor page)",
                     linked.filter(is_staff=False, is_superuser=False))
        self.section("Linked to a Sponsor record, not in the group, staff (they land where they did before)",
                     linked.filter(is_staff=True) | linked.filter(is_superuser=True))

    def section(self, title, users):
        names = sorted(user.username + ("" if user.is_active else " (inactive)") for user in users)
        self.stdout.write("%s: %d" % (title, len(names)))
        for name in names:
            self.stdout.write("  " + name)
