"""Fill a map filter preset's menu: one line per filter it offers, so the order can be set in the admin.

    python manage.py sync_filter_menu --name "Shelter default"

Safe to run again: it only adds lines for filters the menu does not list yet, after the last one.
Order, names, headings and what is hidden are never changed.
"""

from django.core.management.base import BaseCommand, CommandError

from avni import filter_menu
from avni.models import AvniFilterPreset


class Command(BaseCommand):
    help = "Add a menu line for every filter a map filter preset offers and its menu does not list yet."

    def add_arguments(self, parser):
        parser.add_argument("--name", help="Preset name. Without it every preset is filled.")
        parser.add_argument("--preset-version", type=int, help="Preset version. Without it, the newest of that name.")

    def handle(self, *args, **options):
        presets = AvniFilterPreset.objects.order_by("name", "-version")
        if options.get("preset_version") and not options.get("name"):
            raise CommandError("--preset-version needs --name.")
        if options.get("name"):
            presets = presets.filter(name=options["name"])
            if options.get("preset_version"):
                presets = presets.filter(version=options["preset_version"])
            presets = presets[:1]
        presets = list(presets)
        if not presets:
            raise CommandError("No such preset.")
        for preset in presets:
            added = filter_menu.sync_menu(preset)
            stale = filter_menu.stale_keys(preset)
            self.stdout.write("{}: {} line(s) added, {} in the menu{}".format(
                preset, added, preset.menu_items.count(),
                ", {} whose filter no longer exists".format(len(stale)) if stale else ""))
