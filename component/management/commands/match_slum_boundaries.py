"""Make a city's slum boundaries the same on the overall map (Slum.shape) and in the slum-wise layer ("Slum boundary").

A slum with a slum-wise boundary passes it to the overall map; a slum without one gets it from the overall map.

    python manage.py match_slum_boundaries --city Ichalkaranji                         # list, change nothing
    python manage.py match_slum_boundaries --city Ichalkaranji --apply --backup b.json # change, old outlines kept in b.json
    python manage.py match_slum_boundaries --only-missing                              # every city: slums with no slum-wise boundary
    python manage.py match_slum_boundaries --restore b.json                            # put the old outlines back

--only-missing copies the overall outline to slums with no slum-wise boundary and leaves every existing boundary alone.
"""

import json
import os

from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.geos import GEOSGeometry
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from component.boundaries import BOUNDARY_CODE, same_area_percent, save_overall
from component.models import Component, Metadata
from master.models import CityReference, Slum

MATCH_PERCENT = 99
CITY_NAME = "electoral_ward__administrative_ward__city__name__city_name"

TO_OVERALL = "slum-wise to overall"
TO_LAYER = "overall to slum-wise"
MATCH = "already match"
CHECK = "check by hand"


def city_of(slum):
    ward = slum.electoral_ward and slum.electoral_ward.administrative_ward
    return ward.city.name.city_name if ward and ward.city else "no city"


def plan_for(overall, pieces):
    """(action, same area percent, reason) for one slum."""
    has_overall = overall is not None and not overall.empty
    if not pieces:
        if not has_overall:
            return CHECK, None, "no outline in either place"
        return (TO_LAYER, None, "") if overall.valid else (CHECK, None, "overall outline is broken")
    if len(pieces) > 1:
        return CHECK, None, "{} pieces in slum-wise".format(len(pieces))
    if pieces[0].geom_type != "Polygon":
        return CHECK, None, "slum-wise is a {}".format(pieces[0].geom_type)
    if not pieces[0].valid:
        return CHECK, None, "slum-wise outline is broken"
    if not has_overall:
        return TO_OVERALL, 0, ""
    same = same_area_percent(overall, pieces[0])
    if same is None:
        return TO_OVERALL, None, "overall outline is broken"
    if same < 1:
        return CHECK, same, "outlines are in different places"
    return (MATCH if same >= MATCH_PERCENT else TO_OVERALL), same, ""


class Command(BaseCommand):
    help = "Make a city's slum boundaries the same on the overall map and in the slum-wise layer."

    def add_arguments(self, parser):
        parser.add_argument("--city", help="City name, exactly as in the city list (with --only-missing: leave out for every city)")
        parser.add_argument("--only-missing", action="store_true",
                            help="Only fill an empty slum-wise layer from the overall map; change no existing boundary")
        parser.add_argument("--apply", action="store_true", help="Make the changes (default: only list them)")
        parser.add_argument("--backup", help="New file for the old outlines (needed with --apply)")
        parser.add_argument("--restore", help="Put back the outlines kept in this file")

    def handle(self, *args, **options):
        if options["restore"]:
            return self.restore(options["restore"])
        only_missing = options["only_missing"]
        every_city = only_missing and options["city"] is None
        if not every_city and not CityReference.objects.filter(city_name=options["city"] or "").exists():
            raise CommandError("Give a city with --city, exactly as in the city list.")
        if options["apply"] and not options["backup"]:
            raise CommandError("--apply needs --backup, a new file for the old outlines.")

        metadata = Metadata.objects.get(code=BOUNDARY_CODE, type="C")
        content_type = ContentType.objects.get_for_model(Slum)
        with transaction.atomic():
            rows = self.rows(options["city"], metadata, content_type)
            if only_missing:
                has_layer = sum(1 for row in rows if row[1])
                rows = [row for row in rows if not row[1]]
            for slum, _, action, same, reason in rows:
                self.stdout.write("{:>6}  {:<20} {:<40} {:<22} {:<12} {}".format(
                    slum.id, city_of(slum)[:20], slum.name[:40], action, "" if same is None else "{:.1f}% same".format(same), reason).rstrip())
            if options["apply"]:
                self.apply(rows, metadata, content_type, options["backup"])
        if only_missing:
            self.stdout.write("already have a slum-wise boundary, not touched: {}".format(has_layer))
        for action in (TO_LAYER, CHECK) if only_missing else (TO_OVERALL, TO_LAYER, MATCH, CHECK):
            self.stdout.write("{}: {}".format(action, sum(1 for row in rows if row[2] == action)))
        self.stdout.write("Done. Old outlines are in {}".format(options["backup"]) if options["apply"]
                          else "Nothing was changed. Run again with --apply and --backup to change them.")

    def rows(self, city, metadata, content_type):
        slums = Slum.objects.select_for_update(of=("self",)).filter(status=True).select_related(
            "electoral_ward__administrative_ward__city__name").order_by(CITY_NAME, "name")
        slums = list(slums if city is None else slums.filter(**{CITY_NAME: city}))
        pieces = {}
        for component in Component.objects.filter(
                metadata=metadata, content_type=content_type, object_id__in=[slum.id for slum in slums]):
            pieces.setdefault(component.object_id, []).append(component.shape)
        return [(slum, pieces.get(slum.id, [])) + plan_for(slum.shape, pieces.get(slum.id, [])) for slum in slums]

    def apply(self, rows, metadata, content_type, path):
        saved = []
        for slum, pieces, action, _, _ in rows:
            if action == TO_OVERALL:
                saved.append({"slum": slum.id, "name": slum.name, "old": slum.shape.hex.decode() if slum.shape else None,
                              "new": pieces[0].hex.decode()})
                save_overall(slum, pieces[0])
            elif action == TO_LAYER:
                added = Component.objects.create(
                    metadata=metadata, housenumber="1", shape=slum.shape, content_type=content_type, object_id=slum.id)
                saved.append({"slum": slum.id, "name": slum.name, "added": added.id,
                              "new": slum.shape.hex.decode()})
        # "x": an existing backup is never overwritten; inside the transaction, so no backup means no change.
        try:
            with open(path, "x") as backup:
                json.dump(saved, backup)
                backup.flush()
                os.fsync(backup.fileno())
        except OSError as error:
            raise CommandError("The backup could not be written, so nothing was changed: {}".format(error))

    def restore(self, path):
        with open(path) as backup:
            saved = json.load(backup)
        done = 0
        with transaction.atomic():
            for row in saved:
                if "added" in row:
                    added = Component.objects.filter(
                        id=row["added"], object_id=row["slum"], metadata__code=BOUNDARY_CODE).first()
                    if added is None or added.shape.hex.decode() != row["new"]:
                        self.stdout.write("Left alone, changed since: {} {}".format(row["slum"], row["name"]))
                        continue
                    added.delete()
                    done += 1
                    continue
                slum = Slum.objects.select_for_update().filter(id=row["slum"]).first()
                if slum is None or slum.shape is None or slum.shape.hex.decode() != row["new"]:
                    self.stdout.write("Left alone, changed since: {} {}".format(row["slum"], row["name"]))
                    continue
                save_overall(slum, GEOSGeometry(row["old"], srid=4326) if row["old"] else None)
                done += 1
        self.stdout.write("Put back: {} of {}".format(done, len(saved)))
