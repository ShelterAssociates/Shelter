"""The waiting lists of the workbench."""

from collections import defaultdict

from django.utils import timezone

from mastersheet.sheet.challans import PHASE_NAMES
from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, MONITORING, REJECTED, SENT_AGAIN, VERIFIED, WITHDRAWN, Item,
)
from verification.permissions import in_cities
from verification.services import steps
from verification.services.present import shown_day

TABS = (CHALLAN, AGREEMENT, MONITORING, FACTSHEET)
PAGE = 40


def for_me(item, mine, cache, passed=None, sent_back=None):
    """True when the item waits at a level of this user's list, is not held by its challan being sent back, and
    this user did not pass it at another level (a second person must)."""
    if not item.is_open or steps.held(item, sent_back):
        return False
    step = steps.due_step(item, cache)
    if step is None or step.id not in mine:
        return False
    return not any(print_of == item.fingerprint and order != step.order for print_of, order in (passed or {}).get(item.pk, ()))


def waiting_for(user, items, cache):
    """The items of `items` waiting for this user."""
    mine = steps.my_steps(user, cache)
    passed = steps.passed_by(user, [item for item in items if item.is_open])
    sent_back = steps.sent_back_challans()
    return [item for item in items if for_me(item, mine, cache, passed, sent_back)]


def overdue(item, cache, sent_back=None):
    """Waiting longer than its level allows; a house held by its sent-back challan is not waiting for anyone."""
    step = steps.due_step(item, cache) if item.is_open and not steps.held(item, sent_back) else None
    return bool(step and (timezone.now() - item.due_since).days > step.due_days)


def visible(user, filters):
    rows = in_cities(Item.objects.exclude(status=WITHDRAWN).select_related("slum"), user)
    if filters.get("city"):
        rows = rows.filter(city_id=filters["city"])
    if filters.get("slum"):
        rows = rows.filter(slum_id=filters["slum"])
    return rows


def parts_of_challans(items):
    """{challan uuid: [the challan and the houses written on it]}. Agreements are checked in their own list."""
    parts = defaultdict(list)
    for item in items:
        if item.kind == CHALLAN:
            parts[item.record_uuid].insert(0, item)
        elif item.kind == CHALLAN_HOUSE:
            parts[item.record_uuid].append(item)
    return parts


def first_order(item, cache):
    chain = steps.chain(item.kind, item.city_id, cache)
    return chain[0].order if chain else item.step_order


def on_phase(item, phase):
    """Challans by their phase, monitoring visits by the phases they covered; other papers have no phase."""
    if not phase or item.kind not in (CHALLAN, MONITORING):
        return True
    return phase == item.phase if item.kind == CHALLAN else phase in (item.facts.get("phases") or [])


def matches(status, parts, todo, cache=None, sent_back=None):
    head = parts[0]
    if status == "todo":
        return todo > 0
    if status == "unchecked":
        return head.is_open and head.step_order <= first_order(head, cache)
    if status == "next_level":
        return head.is_open and head.step_order > first_order(head, cache)
    if status == "open":
        return any(part.is_open and not steps.held(part, sent_back) for part in parts)
    if status == "rejected":
        return any(part.status == REJECTED for part in parts)
    if status == "recheck":
        return any(part.status == SENT_AGAIN for part in parts)
    if status == "verified":
        return all(part.status == VERIFIED for part in parts)
    if status == "exception":
        return any(part.exception for part in parts)
    if status == "overdue":
        return False
    return True


def row_of(item, parts, todo, cache, sent_back=None):
    late = any(overdue(part, cache, sent_back) for part in parts)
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
        "recheck": any(part.status == SENT_AGAIN for part in parts),
        "exception": any(part.exception for part in parts),
        "done": all(part.status == VERIFIED for part in parts),
        "since": item.due_since,
    }


def build(user, tab, filters):
    """{rows, total, pages, page, tabs} for one tab; `tabs` counts what waits for this user in each."""
    cache = steps.chains()
    mine = steps.my_steps(user, cache)
    items = list(visible(user, filters))
    passed = steps.passed_by(user, [item for item in items if item.is_open])
    sent_back = steps.sent_back_challans()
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
            if not on_phase(head, filters.get("phase")):
                continue
            todo = sum(1 for part in parts if for_me(part, mine, cache, passed, sent_back))
            counts[name] += 1 if todo else 0
            if name != tab:
                continue
            row = row_of(head, parts, todo, cache, sent_back)
            if status == "overdue" and not row["overdue"]:
                continue
            if status != "overdue" and not matches(status, parts, todo, cache, sent_back):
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
