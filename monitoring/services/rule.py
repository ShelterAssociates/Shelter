"""Which phases of which households need a monitoring visit, and whether they have had one.

Days from the city's verification start day are read with the verification rule (visits, links and accepted
exceptions); days before it, and cities without verification, with the old mastersheet rule."""

from monitoring import cycles
from monitoring.services import legacy
from verification.models import AGREEMENT, WITHDRAWN, Item
from verification.services import monitoring


def verified_rows(slum, start):
    found = monitoring.by_household(slum.id, start)
    agreements = {item.household_uuid: item for item in Item.objects.filter(slum=slum, kind=AGREEMENT).exclude(status=WITHDRAWN)}
    links = monitoring.active_links(slum.id)
    rows = []
    for uuid, phases in found.items():
        agreement = agreements.get(uuid)
        if agreement is None or agreement.info.get("is_cancelled"):
            continue
        for phase, entry in phases.items():
            visit = entry["visit"]
            day = (entry["updated"] or visit.facts.get("day")) if visit is not None else None
            rows.append({
                "uuid": uuid, "number": agreement.household_number, "phase": phase,
                "given": cycles.parse(entry["given"]), "state": entry["state"],
                "visit_day": cycles.parse(day) if day else None,
                "visit_uuid": visit.record_uuid if visit is not None else "",
                "linked": any(phase in linked for linked in links.get(uuid, {}).values()),
                "exception": entry["state"] == monitoring.EXCEPTION, "legacy": False,
            })
    return rows


def cancelled_uuids(slum):
    items = Item.objects.filter(slum=slum, kind=AGREEMENT).exclude(status=WITHDRAWN)
    return {item.household_uuid for item in items if item.info.get("is_cancelled")}


def wanted(slum, setting, floor):
    """List of {uuid, number, phase, given, state, visit_day, visit_uuid, linked, exception, legacy} for the slum."""
    start = setting.verify_from if setting is not None else None
    rows = {}
    if start is None or floor < start:
        for row in legacy.wanted(slum, floor, start):
            rows[(row["uuid"], row["phase"])] = row
    if start is not None:
        for row in verified_rows(slum, max(start, floor)):
            rows[(row["uuid"], row["phase"])] = row
        dropped = cancelled_uuids(slum)
        rows = {key: row for key, row in rows.items() if row["uuid"] not in dropped}
    return list(rows.values())
