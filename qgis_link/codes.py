"""Short codes that change when a slum's data, houses or outline change. The plugin fetches only what differs.

Every source is read once for all slums, never slum by slum.
"""

import hashlib
from collections import defaultdict

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import caches
from django.db.models import CharField, Count, F, Func, Max

from component.models import Component, ComponentChange
from graphs.models import FollowupData, HouseholdData
from invoices.models import InvoiceHouse
from master.models import AdministrativeWard, ElectoralWard, Slum
from mastersheet.models import (
    CommunityMobilization,
    CommunityMobilizationActivityAttendance,
    InvoiceItems,
    SBMUpload,
    ToiletConstruction,
)
from qgis_link.models import CheckSetting, ProblemReport
from qgis_link.shapes import HOUSE_LAYER_CODE, SHOP_LAYER_NAME
from survey.models import Record, SyncDuplicate
from verification.models import Event, Gap

# Raise it when the answers themselves change, so every laptop fetches again.
ANSWER_VERSION = "3"
OUTLINE = Func(F("shape"), template="md5(%(expressions)s::text)", output_field=CharField())


def short(*parts):
    return hashlib.sha1("|".join([ANSWER_VERSION] + [str(part) for part in parts]).encode("utf-8")).hexdigest()[:12]


def newest(rows, slum_ids, slum_path="slum_id", **values):
    """{slum_id: (value, ...)} with one grouped query."""
    grouped = rows.filter(**{slum_path + "__in": slum_ids}).order_by().values_list(slum_path).annotate(**values)
    return {row[0]: row[1:] for row in grouped}


def synced(slum_ids):
    """{slum_id: when its newest record arrived}"""
    return {slum_id: row[0] for slum_id, row in newest(Record.objects, slum_ids, last=Max("synced_on")).items()}


def data_sources(slum_ids):
    """Everything a slum's household table is made of, the parts the checks add included."""
    counted = [HouseholdData, FollowupData, ToiletConstruction, SBMUpload, CommunityMobilization,
               CommunityMobilizationActivityAttendance, InvoiceItems]
    found = [newest(model.objects, slum_ids, last=Max("id"), times=Count("id")) for model in counted]
    if settings.INVOICES_READ_NEW:
        found.append(newest(InvoiceHouse.objects.filter(is_active=True), slum_ids, last=Max("id"), times=Count("id"),
                            changed=Max("line__invoice__modified_on")))
    found.append(newest(Event.objects, slum_ids, "item__slum_id", last=Max("id")))
    found.append(newest(Gap.objects, slum_ids, closed=Max("closed_on")))
    found.append(newest(SyncDuplicate.objects.filter(kind=SyncDuplicate.HOUSEHOLD, status=SyncDuplicate.OPEN), slum_ids,
                        last=Max("id"), times=Count("id")))
    found.append(newest(ProblemReport.objects.filter(status="open"), slum_ids, last=Max("id"), times=Count("id")))
    return found


def generations(slum_ids):
    """The mastersheet's own rebuild number of each slum (build.generation), in one read."""
    names = {"generation:{}".format(slum_id): slum_id for slum_id in slum_ids}
    return {names[name]: value for name, value in caches["mastersheet"].get_many(list(names)).items()}


def drawn(slum_ids, **layer):
    """{slum_id: (newest shape, how many)} of one layer."""
    slum_type = ContentType.objects.get_for_model(Slum)
    return newest(Component.objects.filter(content_type=slum_type, **layer), slum_ids, "object_id", last=Max("id"),
                  times=Count("id"))


def house_codes(slum_ids):
    """Of the houses alone. The household data is checked against them, not against a pipe or a tree."""
    houses = drawn(slum_ids, metadata__code=HOUSE_LAYER_CODE)
    changes = newest(ComponentChange.objects.exclude(kind=ComponentChange.METRIC), slum_ids, last=Max("id"))
    return {slum_id: short("houses", houses.get(slum_id), changes.get(slum_id)) for slum_id in slum_ids}


def shape_codes(slum_ids, houses=None):
    """Of everything drawn in the slum, and of how its layers are named and shown."""
    houses = house_codes(slum_ids) if houses is None else houses
    slum_type = ContentType.objects.get_for_model(Slum)
    everything = newest(Component.objects.filter(content_type=slum_type), slum_ids, "object_id", last=Max("id"), times=Count("id"),
                        layers=Max("metadata__updated_on"))
    statuses = dict(Slum.objects.filter(pk__in=slum_ids).order_by().values_list("pk", "current_status"))
    return {slum_id: short("shape", houses.get(slum_id), everything.get(slum_id), statuses.get(slum_id)) for slum_id in slum_ids}


def gap_code(slum_ids, synced_on, shape_of):
    """One code for what the gaps of these slums are counted from: the registrations, the houses and the shops."""
    registered = newest(HouseholdData.objects, slum_ids, last=Max("id"), times=Count("id"))
    shops = drawn(slum_ids, metadata__name=SHOP_LAYER_NAME)
    rebuilt = generations(slum_ids)
    return short("gaps", *[(slum_id, shape_of[slum_id], synced_on.get(slum_id), registered.get(slum_id), shops.get(slum_id),
                            rebuilt.get(slum_id)) for slum_id in sorted(slum_ids)])


def codes_for(slum_ids, profile, synced_on=None):
    """{slum_id: {"data", "shape", "outline"}}; the data code also moves with the profile and the check settings."""
    slum_ids = list(slum_ids)
    synced_on = synced(slum_ids) if synced_on is None else synced_on
    sources, rebuilt, houses = data_sources(slum_ids), generations(slum_ids), house_codes(slum_ids)
    shapes = shape_codes(slum_ids, houses)
    shown = short(*CheckSetting.objects.order_by("key").values_list("key", "show_to_gis", "needs_care"))
    sharing = [sorted(chosen or []) for chosen in (profile.groups, profile.columns, profile.personal)] if profile else ()
    outlines = Slum.objects.filter(pk__in=slum_ids).order_by().annotate(outline=OUTLINE)
    return {
        slum_id: {
            "data": short("data", sharing, shown, synced_on.get(slum_id), rebuilt.get(slum_id), houses[slum_id],
                          *[source.get(slum_id) for source in sources]),
            "shape": shapes[slum_id],
            "outline": short("outline", name, code, outline),
        }
        for slum_id, name, code, outline in outlines.values_list("pk", "name", "shelter_slum_code", "outline")
    }


def slum_codes(city, profile):
    return codes_for(Slum.objects.filter(electoral_ward__administrative_ward__city=city).order_by()
                     .values_list("pk", flat=True), profile)


def ward_code(city):
    """One code for the names and outlines of the city's wards."""
    found = defaultdict(list)
    for model, path in ((AdministrativeWard, "city"), (ElectoralWard, "administrative_ward__city")):
        rows = model.objects.filter(**{path: city}).order_by("pk").annotate(outline=OUTLINE)
        found[model.__name__] = list(rows.values_list("pk", "name", "outline"))
    return short("wards", sorted(found.items()))
