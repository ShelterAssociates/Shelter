"""Surveyed households that are not on the map, and houses on the map that nobody surveyed. Numbers only."""

import json
import logging
from collections import Counter, defaultdict

from django.contrib.contenttypes.models import ContentType
from django.core.cache import caches
from django.db.models import F, Func, TextField, Value
from django.db.models.functions import Cast

from component.models import Component
from graphs.models import HouseholdData
from master.models import Slum
from qgis_link.busy import CITY_GAPS, building
from qgis_link.numbers import drawn_key, in_order, match_key
from qgis_link.shapes import HOUSE_LAYER_CODE, SHOP_LAYER_NAME

logger = logging.getLogger(__name__)

KEEP_SECONDS = 15 * 60
LISTS = ("surveyed_not_on_map", "on_map_not_surveyed", "number_used_twice")
# Read in the database: a registration is about 2 KB, and a big city has tens of thousands of them.
PARENT = Func(Cast(F("rhs_data"), TextField()), Value(r'"Parent_household_number"\s*:\s*"?([^",}]*)'),
              function="substring", output_field=TextField())


def compare(drawn, households, shops):
    """The gaps of one slum from house numbers on the map, (number, parent) of each household, and shop numbers.

    A household is on the map when its own number or its parent's is drawn. A house whose households are filed
    under it as parent is surveyed, although no household has its number.
    """
    outlines = Counter(number for number in drawn if number)
    missing, on_shop_layer, reached, in_house = set(), set(), set(), Counter()
    for number, parent in households:
        reached.update((number, parent))
        if number in outlines:
            in_house[number] += 1
        elif parent in outlines:
            in_house[parent] += 1
        elif number and number in shops:
            on_shop_layer.add(number)
        elif number:
            missing.add(number)
    return {
        "houses": len(drawn),
        "households": len(households),
        "surveyed_not_on_map": sorted(missing, key=in_order),
        "on_map_not_surveyed": sorted(set(outlines) - reached, key=in_order),
        "number_used_twice": sorted((number for number, times in outlines.items() if times > 1), key=in_order),
        "on_shop_layer": sorted(on_shop_layer, key=in_order),
        "households_in_house": dict(in_house),
    }


def numbers_on_map(slum_ids, **layer):
    """{slum_id: [number, ...]} of one layer; a number drawn twice is in the list twice."""
    found = defaultdict(list)
    rows = Component.objects.filter(content_type=ContentType.objects.get_for_model(Slum), object_id__in=slum_ids, **layer)
    for slum_id, raw in rows.order_by().values_list("object_id", "housenumber").iterator():
        found[slum_id].append(drawn_key(raw))
    return found


def parent_key(text):
    """match_key of a parent's number cut out of stored JSON, where a Marathi letter is written as \\u0915."""
    if text in (None, "null"):
        return ""
    try:
        return match_key(json.loads('"{}"'.format(text.strip())))
    except ValueError:
        return ""


def households_of(slum_ids):
    """{slum_id: [(number, parent's number), ...]}"""
    found = defaultdict(list)
    rows = HouseholdData.objects.filter(slum_id__in=slum_ids).order_by().values_list("slum_id", "household_number", PARENT)
    for slum_id, number, parent in rows.iterator():
        found[slum_id].append((match_key(number), parent_key(parent)))
    return found


def gaps_of(slum_ids):
    slum_ids = list(slum_ids)
    drawn = numbers_on_map(slum_ids, metadata__code=HOUSE_LAYER_CODE)
    shops = numbers_on_map(slum_ids, metadata__name=SHOP_LAYER_NAME)
    households = households_of(slum_ids)
    return {slum_id: compare(drawn[slum_id], households[slum_id], set(shops[slum_id])) for slum_id in slum_ids}


def house_gaps(slum):
    """Counts and number lists of one slum."""
    return gaps_of([slum.pk])[slum.pk]


def counts(gaps):
    return dict({key: len(gaps[key]) for key in LISTS}, houses=gaps["houses"], households=gaps["households"])


def city_gaps(city):
    """{slum_id: counts} for every slum of a city, in the same few queries however many there are."""
    slum_ids = Slum.objects.filter(electoral_ward__administrative_ward__city=city).order_by().values_list("pk", flat=True)
    return {slum_id: counts(gaps) for slum_id, gaps in gaps_of(slum_ids).items()}


def kept(name):
    """What the shared cache holds. One that can't be read counts as empty."""
    try:
        return caches["qgis"].get(name)
    except Exception as error:
        logger.error("QGIS gaps not read, the cache failed: %s", type(error).__name__)
        return None


def keep(name, value):
    try:
        caches["qgis"].set(name, value, KEEP_SECONDS)
    except Exception as error:
        logger.error("QGIS gaps not kept, the cache failed: %s", type(error).__name__)


def kept_city_gaps(slum_ids, code):
    """{slum_id: counts} for a laptop's check, kept under `code` (codes.gap_code) because every registration of the city is
    read for it. One request on the whole server counts; the others get Busy and ask again."""
    name = "gaps-{}".format(code)
    found = kept(name)
    if found is None:
        with building(CITY_GAPS):
            found = kept(name)      # another request may have counted it since
            if found is None:
                found = {slum_id: counts(gaps) for slum_id, gaps in gaps_of(slum_ids).items()}
                keep(name, found)
    return found


def numbers_used_twice(slum):
    return set(compare(numbers_on_map([slum.pk], metadata__code=HOUSE_LAYER_CODE)[slum.pk], [], ())["number_used_twice"])
