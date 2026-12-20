"""Builds the list of entries from the local copy of AVNI data. No AVNI calls."""

import logging
from collections import Counter, defaultdict

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from master.models import City, Slum
from monitoring import cycles
from monitoring.models import Entry, Holiday
from monitoring.services import audit, flags, rule
from notification.services import reporting
from survey.models import Record
from verification.models import CHALLAN_HOUSE, WITHDRAWN, Item
from verification.services import facts, scope

logger = logging.getLogger(__name__)
FIELDS = ("slum", "city", "house_number", "state", "visit_day", "visit_uuid", "linked", "exception", "challan_state",
          "given", "cycle_start", "previous_given", "changed_on", "changes", "changed", "created_by", "modified_by",
          "modified_at", "backend", "is_current", "built_on")


def floor_day():
    return cycles.parse(settings.MONITORING_LIST_FROM)


def holidays():
    return set(Holiday.objects.values_list("date", flat=True))


def city_slums(city):
    return Slum.objects.filter(electoral_ward__administrative_ward__city=city)


def slums_to_build(city, floor):
    """Slums with toilet dates or entries in the window, or entries already listed."""
    ids = set(Entry.objects.filter(city=city, is_current=True).values_list("slum_id", flat=True))
    ids |= set(Record.objects.filter(
        city=city, kind="program_encounter", encounter_type__in=(facts.TRACKING, facts.DAILY), is_voided=False,
        last_modified_at__gte=facts.start_moment(floor)).exclude(slum_id__isnull=True).values_list("slum_id", flat=True))
    from mastersheet.models import ToiletConstruction

    toilets = ToiletConstruction.objects.filter(slum__in=city_slums(city)).filter(
        Q(phase_one_material_date__gte=floor) | Q(phase_two_material_date__gte=floor) | Q(phase_three_material_date__gte=floor))
    ids |= set(toilets.values_list("slum_id", flat=True))
    return city_slums(city).filter(id__in=ids)


def challan_states(slum_id):
    found = defaultdict(list)
    for item in Item.objects.filter(slum_id=slum_id, kind=CHALLAN_HOUSE).exclude(status=WITHDRAWN):
        found[(item.household_uuid, item.phase)].append(item.status)
    return {key: flags.challan_state(statuses) for key, statuses in found.items()}


def new_entry(slum, city, row, found, now, baseline, off):
    start, filed = flags.counted_start(row["given"], found, now, off, baseline)
    return Entry(household_uuid=row["uuid"], phase=row["phase"], slum=slum, city=city, given=row["given"],
                 first_given=row["given"], cycle_start=start, filed_on=filed, baseline=baseline, first_seen_on=now,
                 built_on=now)


def fill(entry, slum, city, row, found, states, now, off):
    """Copy the current reading onto an entry; a changed date is noted first."""
    if entry.pk is not None and entry.given != row["given"]:
        flags.date_moved(entry, row["given"], found, now, off)
    entry.slum, entry.city, entry.house_number = slum, city, row["number"]
    entry.state, entry.visit_day, entry.visit_uuid = row["state"], row["visit_day"], row["visit_uuid"]
    entry.linked, entry.exception = row["linked"], row["exception"]
    entry.challan_state = "n/a" if row["legacy"] else states.get((row["uuid"], row["phase"]), "no_challan")
    entry.created_by, entry.modified_by = (found or {}).get("created_by", ""), (found or {}).get("modified_by", "")
    entry.modified_at = (found or {}).get("modified_at")
    entry.backend = flags.edited_after_close(entry.given, found, off)
    entry.is_current, entry.built_on = True, now


def refresh_slum(slum, city, setting, now, baseline, off):
    """One slum at a time (the job and the page's button): the second waits for the first, then reads afresh."""
    with transaction.atomic():
        Slum.objects.select_for_update().filter(pk=slum.pk).values_list("pk", flat=True).first()
        return build_slum(slum, city, setting, now, baseline, off)


def build_slum(slum, city, setting, now, baseline, off):
    floor = floor_day()
    rows = rule.wanted(slum, setting, floor)
    uuids = {row["uuid"] for row in rows}
    found = audit.audit_of(slum.id, uuids)
    states = challan_states(slum.id)
    held = {(entry.household_uuid, entry.phase): entry
            for entry in Entry.objects.filter(Q(slum=slum) | Q(household_uuid__in=uuids))}
    counts, fresh, changed, seen = Counter(), [], [], set()
    for row in rows:
        key = (row["uuid"], row["phase"])
        seen.add(key)
        entry = held.get(key)
        if entry is None:
            entry = new_entry(slum, city, row, found.get(row["uuid"]), now, baseline, off)
            fill(entry, slum, city, row, found.get(row["uuid"]), states, now, off)
            fresh.append(entry)
        else:
            fill(entry, slum, city, row, found.get(row["uuid"]), states, now, off)
            changed.append(entry)
    gone = [entry for key, entry in held.items() if key not in seen and entry.slum_id == slum.id and entry.is_current]
    for entry in gone:
        entry.is_current = False
    Entry.objects.bulk_create(fresh)
    Entry.objects.bulk_update(changed + gone, FIELDS)
    counts["new"], counts["updated"], counts["left"] = len(fresh), len(changed), len(gone)
    return counts


def refresh_city(city, now=None):
    """Rebuild one city's list. One slum that fails is reported and the others still run."""
    now = now or timezone.now()
    setting = scope.setting_for(city.id)
    baseline = not Entry.objects.filter(city=city).exists()
    off, totals = holidays(), Counter()
    for slum in slums_to_build(city, floor_day()):
        with reporting.record(slum=slum.name):
            try:
                totals.update(refresh_slum(slum, city, setting, now, baseline, off))
            except Exception as exc:  # noqa: BLE001 - reported on the run; the next slum goes on
                logger.exception("Monitoring list of %s not built", slum.name)
                reporting.fail(exc)
                totals["failed"] += 1
    return totals


def refresh_all(now=None):
    totals = Counter()
    for city in City.objects.select_related("name"):
        totals.update(refresh_city(city, now))
    return totals


def built_on(city_ids=None):
    """Latest build time, for the page's freshness line."""
    rows = Entry.objects.all()
    if city_ids is not None:
        rows = rows.filter(city_id__in=city_ids)
    latest = rows.order_by("-built_on").values_list("built_on", flat=True).first()
    return latest
