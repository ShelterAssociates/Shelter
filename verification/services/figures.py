"""The numbers of the overview page, per city."""

import datetime
from collections import Counter, defaultdict

from django.utils import timezone

from master.models import City
from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, GAP_NAMES, OPEN_STATUSES, REJECTED, VERIFIED, WITHDRAWN, Clearance, Event, Gap, Item,
)
from verification.permissions import in_cities
from verification.services import readiness, steps
from verification.services.gaps import still_missing


def changed_after_allocation(clearances, items):
    """Households whose checked papers no longer stand as they did when they went to a donor."""
    found = set()
    for line in clearances:
        for row in line.basis:
            if not row.get("item"):
                continue
            item = items.get(row["item"])
            if item is None or item.fingerprint != row.get("fingerprint") or item.status != VERIFIED:
                found.add((line.slum_id, line.household_number))
    return found


def overview(user):
    now = timezone.now()
    week = now - datetime.timedelta(days=7)
    cache = steps.chains()
    items = list(in_cities(Item.objects.exclude(status=WITHDRAWN), user))
    by_id = {item.pk: item for item in items}
    names = {city.id: city.name.city_name for city in City.objects.select_related("name")}
    cities = defaultdict(lambda: {
        "waiting": Counter(), "overdue": 0, "rejected": 0, "rejected_days": [], "gaps": Counter(), "ready": 0,
        "not_ready": 0, "exceptions": 0, "arrived": 0, "verified": 0, "sent_back": 0, "days": [], "changed": 0,
    })
    slums = defaultdict(set)
    uploaders = defaultdict(lambda: [0, 0])
    waiting_on_challan = steps.sent_back_challans()
    for item in items:
        row = cities[item.city_id]
        slums[item.city_id].add(item.slum_id)
        uploaders[item.uploaded_by or "Not recorded"][0] += 1
        row["exceptions"] += item.exception
        if item.status in OPEN_STATUSES:
            if steps.held(item, waiting_on_challan):
                continue
            step = steps.due_step(item, cache)
            row["waiting"][step.name if step else "No level"] += 1
            row["overdue"] += bool(step and (now - item.due_since).days > step.due_days)
        elif item.status == REJECTED:
            row["rejected"] += 1
            row["rejected_days"].append((now - (item.rejected_on or now)).days)
        elif item.status == VERIFIED and item.decided_on:
            row["days"].append((item.decided_on - item.first_seen).days)
    for kind, city_id, uploaded_by in Event.objects.filter(
            item_id__in=list(by_id), created_on__gte=week, kind__in=("arrived", "verified", "verified_exception", "rejected")
    ).values_list("kind", "item__city_id", "item__uploaded_by"):
        key = {"arrived": "arrived", "rejected": "sent_back"}.get(kind, "verified")
        cities[city_id][key] += 1
    for uploaded_by in Event.objects.filter(item_id__in=list(by_id), kind="rejected").values_list("item__uploaded_by", flat=True):
        uploaders[uploaded_by or "Not recorded"][1] += 1
    for gap in still_missing(in_cities(Gap.objects.filter(closed_on__isnull=True), user)):
        cities[gap.city_id]["gaps"][GAP_NAMES[gap.kind]] += 1
    for city_id, slum_ids in slums.items():
        for slum_id in slum_ids:
            for entry in readiness.households(slum_id).values():
                cities[city_id]["ready" if entry["ready"] else "not_ready"] += 1
    every = {item.pk: item for item in in_cities(Item.objects.all(), user)}
    for slum_id, number in changed_after_allocation(in_cities_clearances(user), every):
        cities[next((item.city_id for item in every.values() if item.slum_id == slum_id), None)]["changed"] += 1
    rows = []
    for city_id, row in sorted(cities.items(), key=lambda pair: names.get(pair[0], "")):
        rows.append({
            "city_id": city_id,
            "city": names.get(city_id, "Unknown"),
            "arrived": row["arrived"], "verified": row["verified"], "sent_back": row["sent_back"],
            "waiting": sorted(row["waiting"].items()), "waiting_total": sum(row["waiting"].values()),
            "overdue": row["overdue"], "rejected": row["rejected"],
            "rejected_days": round(sum(row["rejected_days"]) / len(row["rejected_days"])) if row["rejected_days"] else 0,
            "gaps": sorted(row["gaps"].items()), "gaps_total": sum(row["gaps"].values()),
            "ready": row["ready"], "not_ready": row["not_ready"], "changed": row["changed"],
            "exceptions": row["exceptions"],
            "days": round(sum(row["days"]) / len(row["days"]), 1) if row["days"] else None,
        })
    people = sorted(
        ({"name": name, "items": total, "sent_back": back, "share": round(100.0 * back / total) if total else 0}
         for name, (total, back) in uploaders.items()),
        key=lambda row: (-row["sent_back"], row["name"]),
    )
    return {"rows": rows, "uploaders": people[:20], "sent_back": sent_back(items, week, shown=20)}


def sent_back(items, since, shown=10):
    """Challans and agreements sent back, by who filled them and by slum, and the reasons given most.

    A challan counts once however many of its household lines were sent back. Share = papers sent back / papers filled."""
    from verification.services.present import point_texts

    items = [item for item in items if item.kind in (CHALLAN, CHALLAN_HOUSE, AGREEMENT) and item.status != WITHDRAWN]
    challans = {item.record_uuid: item for item in items if item.kind == CHALLAN}
    by_id = {item.pk: item for item in items}

    def paper(item):
        if item.kind == AGREEMENT:
            return AGREEMENT, item.pk, item
        return CHALLAN, item.record_uuid, challans.get(item.record_uuid, item)

    blank = lambda: {CHALLAN: set(), AGREEMENT: set(), "back_" + CHALLAN: set(), "back_" + AGREEMENT: set(), "week": set()}
    people, slums, reasons = defaultdict(blank), defaultdict(blank), Counter()
    for item in items:
        if item.kind in (CHALLAN, AGREEMENT):
            kind, key, head = paper(item)
            for group, name in ((people, head.uploaded_by or "Not recorded"), (slums, head.slum.name)):
                group[name][kind].add(key)
    texts = point_texts()
    for item_id, created_on, points in Event.objects.filter(item_id__in=list(by_id), kind="rejected").values_list(
            "item_id", "created_on", "points"):
        kind, key, head = paper(by_id[item_id])
        for group, name in ((people, head.uploaded_by or "Not recorded"), (slums, head.slum.name)):
            group[name]["back_" + kind].add(key)
            if created_on >= since:
                group[name]["week"].add((kind, key))
        reasons.update(texts.get(code, code) for code, right in (points or {}).items() if right is False)

    def rows(group):
        found = []
        for name, row in group.items():
            filled = len(row[CHALLAN]) + len(row[AGREEMENT])
            back = len(row["back_" + CHALLAN]) + len(row["back_" + AGREEMENT])
            if back:
                found.append({"name": name, "challans": len(row[CHALLAN]), "challans_back": len(row["back_" + CHALLAN]),
                              "agreements": len(row[AGREEMENT]), "agreements_back": len(row["back_" + AGREEMENT]),
                              "week": len(row["week"]), "back": back, "share": round(100.0 * back / filled) if filled else 100})
        return sorted(found, key=lambda row: (-row["back"], -row["share"], row["name"]))[:shown]

    return {"people": rows(people), "slums": rows(slums), "reasons": reasons.most_common(5)}


def in_cities_clearances(user):
    from verification.permissions import city_ids

    allowed = city_ids(user)
    rows = Clearance.objects.filter(ready=True)
    if allowed is None:
        return rows
    return rows.filter(slum__electoral_ward__administrative_ward__city_id__in=allowed)
