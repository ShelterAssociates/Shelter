"""Create the Sanitation desk's access group. Safe to run on every deploy: it never removes anyone.

    python manage.py seed_sanitation_desk

Then add the people who may save to AVNI from the desk in Django admin: Authentication and Authorization > Groups >
"Sanitation desk editors". Administrators (superusers) may save without it.
"""

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand

from sanitation_desk.permissions import EDITOR_GROUP


class Command(BaseCommand):
    help = "Create the Sanitation desk editors group (who may save to AVNI from the desk)."

    def handle(self, *args, **options):
        group, created = Group.objects.get_or_create(name=EDITOR_GROUP)
        self.stdout.write("{} group \"{}\" ({} member{}).".format(
            "Created" if created else "Found", EDITOR_GROUP, group.user_set.count(), "" if group.user_set.count() == 1 else "s"))
