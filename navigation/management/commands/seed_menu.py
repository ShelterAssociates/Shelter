from django.core.management.base import BaseCommand

from navigation.items import ITEMS, default_position
from navigation.models import MenuItem


class Command(BaseCommand):
    help = "Adds a Menu items row for every side menu item in code; rows already there are left as they are."

    def handle(self, *args, **options):
        made = 0
        for entry in ITEMS:
            row, created = MenuItem.objects.get_or_create(key=entry.key, defaults={
                "badge": entry.badge, "placement": entry.placement, "section": entry.section,
                "position": default_position(entry.key), "icon": entry.icon})
            made += created
        self.stdout.write("Menu items: {} added, {} already there.".format(made, len(ITEMS) - made))
