"""Items, events and gaps as the screens show them."""

from django.utils import timezone

from mastersheet.sheet.challans import PHASE_NAMES
from verification.models import (
    EVENT_NAMES, EXCEPTION_NAMES, KIND_NAMES, REJECTED, SENT_AGAIN, STATUS_NAMES, CheckPoint,
)
from verification.services import decide, form_history, steps
from verification.services.gaps import SHOWN_NAMES, notes_of, shown_kinds

FIELD_NAMES = {
    "number": "Challan number", "day": "Date", "phase": "Phase", "materials": "Materials", "photos": "Photos",
    "house": "House number", "head": "Head of household", "form_day": "Toilet form date",
    "cancelled": "Agreement cancelled on", "written_off": "Written off", "number_inside": "House number on the factsheet",
}


SHOWN_STATUS = dict(STATUS_NAMES, sent_again="Re-check", rejected="Sent back")


def shown_day(value):
    """2026-12-05 -> 05-12-2026."""
    if not value:
        return ""
    parts = str(value)[:10].split("-")
    return "-".join(reversed(parts)) if len(parts) == 3 else str(value)


def shown_moment(moment):
    return timezone.localtime(moment).strftime("%d-%m-%Y %H:%M") if moment else ""


def person(user):
    if user is None:
        return "System"
    return user.get_full_name() or user.username


def points_by_kind():
    """{kind: [{code, text, text_mr}]} of the active points."""
    found = {}
    for point in CheckPoint.objects.filter(is_active=True).order_by("order", "id"):
        found.setdefault(point.kind, []).append({"code": point.code, "text": point.text, "text_mr": point.text_mr})
    return found


def point_texts():
    texts = {point.code: point.text for point in CheckPoint.objects.all()}
    texts[decide.OTHER] = "Other (see the comment)"
    return texts


def plain(value):
    """A fact as short text for the before/after lines."""
    if isinstance(value, list):
        return ", ".join(plain(entry) for entry in value) or "none"
    if isinstance(value, dict):
        return "{}: {}".format(value.get("q", ""), (value.get("url") or "").rsplit("/", 1)[-1])
    if value in (None, ""):
        return "none"
    return PHASE_NAMES.get(value) or (shown_day(value) if len(str(value)) == 10 and str(value)[4:5] == "-" else str(value))


def photos_of(item):
    """[{q, url}] whatever shape the kind keeps its photos in."""
    return [photo if isinstance(photo, dict) else {"q": "Challan photo", "url": photo}
            for photo in item.facts.get("photos", [])]


def event(row, texts):
    return {
        "kind": row.kind,
        "kind_name": EVENT_NAMES.get(row.kind, row.kind),
        "when": shown_moment(row.created_on),
        "who": person(row.user),
        "level": row.step_name,
        "comment": row.comment,
        "category": EXCEPTION_NAMES.get(row.category, ""),
        "wrong": [texts.get(code, code) for code, right in sorted(row.points.items()) if right is False],
        "changes": [{"field": FIELD_NAMES.get(change["field"], change["field"]),
                     "before": plain(change.get("before")), "after": plain(change.get("after"))}
                    for change in row.changes],
    }


def same_photo_as_rejected(item, events):
    """True when an item sent again still shows the photo that was rejected."""
    if item.status != SENT_AGAIN:
        return False
    rejected = [row for row in events if row.kind == "rejected"]
    return bool(rejected) and rejected[-1].facts.get("photos") == item.facts.get("photos")


def recheck(item, events, texts):
    """For a paper uploaded again after it was sent back: when and why it was sent back, and what changed since."""
    if item.status != SENT_AGAIN:
        return None
    sent = [row for row in events if row.kind == "rejected"]
    if not sent:
        return None
    again = [row for row in events if row.kind == "sent_again" and row.pk > sent[-1].pk]
    last = event(sent[-1], texts)
    changes = []
    for row in again:
        for change in event(row, texts)["changes"]:
            if change not in changes:
                changes.append(change)
    return {
        "sent_back_on": last["when"], "by": last["who"], "wrong": last["wrong"], "comment": last["comment"],
        "again_on": event(again[0], texts)["when"] if again else "",
        "changes": changes,
        "same_photo": same_photo_as_rejected(item, events),
    }


def desk_url(row, user):
    """Where this paper is corrected in the Sanitation desk, for people who may open the desk."""
    from django.urls import NoReverseMatch, reverse

    try:
        from sanitation_desk.permissions import can_open
        base = reverse("sanitation_desk:slum", args=[row.slum_id])
    except (ImportError, NoReverseMatch):
        return ""
    if not can_open(user):
        return ""
    if row.kind in ("challan", "challan_house"):
        return base + "?open=" + row.record_uuid
    form = {"factsheet": "factsheet", "agreement": "tracking"}.get(row.kind, "tracking")
    return base + "?tab=households&house={}&form={}".format(row.household_uuid, form)


def item(row, user, cache=None, points=None, history=False, sent_back=None):
    """One item with everything a screen needs to show it and to decide it. `sent_back`: the record ids of
    challans now sent back, when the caller already has them (saves a query per house)."""
    step = steps.due_step(row, cache) if row.is_open else None
    chain = steps.chain(row.kind, row.city_id, cache)
    allowed, why = steps.may_decide(user, row, cache, sent_back) if step else (False, "")
    held = why == steps.HELD
    waited = (timezone.now() - row.due_since).days if row.is_open else 0
    data = {
        "id": row.pk,
        "kind": row.kind,
        "kind_name": KIND_NAMES[row.kind],
        "label": row.label,
        "status": row.status,
        "status_name": SHOWN_STATUS[row.status],
        "exception": row.exception,
        "passed_as_exception": bool(step and row.exception and step.order > chain[0].order),
        "phase": row.phase,
        "phase_name": PHASE_NAMES.get(row.phase, ""),
        "house": row.household_number,
        "household_uuid": row.household_uuid,
        "slum": row.slum.name,
        "slum_id": row.slum_id,
        "facts": row.facts,
        "info": row.info,
        "findings": row.findings,
        "fingerprint": row.fingerprint,
        "step_order": row.step_order,
        "photos": photos_of(row),
        "level": {"name": step.name, "position": chain.index(step) + 1, "of": len(chain)} if step else None,
        "can": {
            "decide": allowed,
            "why": why,
            "exception": bool(allowed and step.allow_exception),
            "reopen": decide.may_reopen(user, row) and not row.is_open,
        },
        "held": held,
        "desk_url": desk_url(row, user),
        "uploaded_by": row.uploaded_by,
        "uploaded_on": shown_moment(row.uploaded_on),
        "waiting_days": waited,
        "overdue": bool(step and waited > step.due_days and not held),
        "rejected_on": shown_moment(row.rejected_on) if row.status == REJECTED else "",
        "saved_again": shown_moment(form_history.saved_again(row)),
        "points": (points if points is not None else points_by_kind()).get(row.kind, []),
    }
    if history:
        events = list(row.events.select_related("user"))
        texts = point_texts()
        data["history"] = [event(entry, texts) for entry in reversed(events)]
        data["same_photo"] = same_photo_as_rejected(row, events)
        data["recheck"] = recheck(row, events, texts)
    return data


def gaps(rows):
    """Several gaps as the screens show them, in the order given."""
    rows = list(rows)
    kinds, notes = shown_kinds(rows), notes_of(rows)
    return [gap_row(row, kinds[row.pk], notes[row.pk]) for row in rows]


def gap(row):
    return gaps([row])[0]


def gap_note(row, note):
    told = row.reminded_on is not None and row.reminded_on >= note.created_on
    state = "sent to the team on " + shown_moment(row.reminded_on)[:10] if told else "goes in the team's next mail"
    return {"text": note.text, "who": person(note.user), "when": shown_moment(note.created_on), "state": "" if row.closed_on else state}


def gap_row(row, kind, notes):
    return {
        "id": row.pk,
        "kind": kind,
        "kind_name": SHOWN_NAMES[kind],
        "house": row.household_number,
        "phase_name": PHASE_NAMES.get(row.phase, ""),
        "detail": row.detail,
        "note": form_history.note(row.detail, shown_day),
        "team_notes": [gap_note(row, note) for note in notes],
        "since": shown_moment(row.first_seen),
        "days": (timezone.now() - row.first_seen).days,
        "closed": shown_moment(row.closed_on),
        "closed_as": row.closed_as,
        "reason": row.exception_reason,
        "category": EXCEPTION_NAMES.get(row.exception_category, ""),
        "by": person(row.excepted_by) if row.excepted_by_id else "",
    }
