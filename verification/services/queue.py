"""The waiting lists of the workbench."""

from collections import defaultdict

from django.utils import timezone

from mastersheet.sheet.challans import PHASE_NAMES
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, MONITORING, REJECTED, VERIFIED, WITHDRAWN, Item
from verification.permissions import in_cities
from verification.services import steps
from verification.services.present import shown_day

TABS = (CHALLAN, AGREEMENT, MONITORING, FACTSHEET)
PAGE = 40


def for_me(item, mine, cache):
    """True when the item waits at a level this user holds."""
    if not item.is_open:
        return False
    step = steps.due_step(item, cache)
    return step is not None and step.id in mine


def overdue(item, cache):
    step = steps.due_step(item, cache) if item.is_open else None
    return bool(step and (timezone.now() - item.due_since).days > step.due_days)


def visible(user, filters):
    rows = in_cities(Item.objects.exclude(status=WITHDRAWN).select_related("slum"), user)
    if filters.get("city"):
        rows = rows.filter(city_id=filters["city"])
    if filters.get("slum"):
        rows = rows.filter(slum_id=filters["slum"])
    return rows


def parts_of_challans(items):
    """{challan uuid: [the challan, its household lines and those households' agreements]}."""
    lines = [item for item in items if item.kind == CHALLAN_HOUSE]
    agreements = {item.household_uuid: item for item in items if item.kind == AGREEMENT}
    parts = defaultdict(list)
    for item in items:
        if item.kind == CHALLAN:
            parts[item.record_uuid].append(item)
    for line in lines:
        parts[line.record_uuid].append(line)
        if line.household_uuid in agreements:
            parts[line.record_uuid].append(agreements[line.household_uuid])
    return parts


def first_order(item, cache):
    chain = steps.chain(item.kind, item.city_id, cache)
    return chain[0].order if chain else item.step_order


def matches(status, parts, todo, cache=None):
    head = parts[0]
    if status == "todo":
        return todo > 0
    if status == "unchecked":
        return head.is_open and head.step_order <= first_order(head, cache)
    if status == "next_level":
        return head.is_open and head.step_order > first_order(head, cache)
    if status == "open":
        return any(part.is_open for part in parts)
    if status == "rejected":
        return any(part.status == REJECTED for part in parts)
    if status == "verified":
        return all(part.status == VERIFIED for part in parts)
    if status == "exception":
        return any(part.exception for part in parts)
    if status == "overdue":
        return False
    return True


def row_of(item, parts, todo, cache):
    late = any(overdue(part, cache) for part in parts)
    return {
        "id": item.pk,
        "label": item.label,
        "slum": item.slum.name,
        "house": item.household_number,
        "phase_name": PHASE_NAMES.get(item.phase, ""),
        "day": shown_day(item.facts.get("day")),
        "houses": item.info.get("households") if item.kind == CHALLAN else None,
        "status": item.status,
        "todo": todo,
        "overdue": late,
        "look": any(part.findings for part in parts),
        "rejected": any(part.status == REJECTED for part in parts),
        "exception": any(part.exception for part in parts),
        "done": all(part.status == VERIFIED for part in parts),
        "since": item.due_since,
    }


def build(user, tab, filters):
    """{rows, total, pages, page, tabs} for one tab; `tabs` counts what waits for this user in each."""
    cache = steps.chains()
    mine = steps.my_steps(user, cache)
    items = list(visible(user, filters))
    challan_parts = parts_of_challans(items)
    groups = {
        CHALLAN: [(parts[0], parts) for parts in challan_parts.values() if parts and parts[0].kind == CHALLAN],
        AGREEMENT: [(item, [item]) for item in items if item.kind == AGREEMENT],
        FACTSHEET: [(item, [item]) for item in items if item.kind == FACTSHEET],
        MONITORING: [(item, [item]) for item in items if item.kind == MONITORING],
    }
    counts, rows = {}, []
    status = filters.get("status") or "todo"
    search = (filters.get("q") or "").strip().lower()
    for name, group in groups.items():
        counts[name] = 0
        for head, parts in group:
            todo = sum(1 for part in parts if for_me(part, mine, cache))
            counts[name] += 1 if todo else 0
            if name != tab:
                continue
            row = row_of(head, parts, todo, cache)
            if status == "overdue" and not row["overdue"]:
                continue
            if status != "overdue" and not matches(status, parts, todo, cache):
                continue
            if search and search not in "{} {} {}".format(row["label"], row["slum"], row["house"]).lower():
                continue
            rows.append(row)
    rows.sort(key=lambda row: (not row["overdue"], not row["todo"], row["since"]))
    for row in rows:
        row.pop("since")
    page = max(int(filters.get("page") or 1), 1)
    return {
        "rows": rows[(page - 1) * PAGE: page * PAGE],
        "total": len(rows),
        "page": page,
        "pages": max((len(rows) + PAGE - 1) // PAGE, 1),
        "tabs": counts,
    }
