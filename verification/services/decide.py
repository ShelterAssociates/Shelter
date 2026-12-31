"""The only place a decision is written: verify, verify with exception, reject, reopen, note."""

from django.db import transaction
from django.utils import timezone

from verification.models import (
    CHALLAN, CHALLAN_HOUSE, EXCEPTION_NAMES, FACTSHEET, MONITORING, OPEN_STATUSES, REJECTED, VERIFIED, WAITING, WITHDRAWN, CheckPoint, Event, Gap, GapNote,
    Item,
)
from verification.services import gaps, steps, system_checks

MIN_REASON = 10
PHASE_NAMES = {"p1": "Phase 1", "p2": "Phase 2", "p3": "the door", "st": "the septic tank"}
OTHER = "OTHER"


class Refused(Exception):
    """Nothing was saved. `status` is the HTTP answer: 400 bad input, 403 not allowed, 409 out of date."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def points_of(kind):
    return list(CheckPoint.objects.filter(kind=kind, is_active=True).order_by("order", "id"))


def locked(item_id):
    item = Item.objects.select_for_update().select_related("slum").filter(pk=item_id).first()
    if item is None:
        raise Refused("This item no longer exists", 404)
    return item


def monitored_first(item, step):
    """A level that needs monitoring refuses a challan while a house on it has no monitoring visit for its phase."""
    if item.kind != CHALLAN or not step.needs_monitoring:
        return
    from verification.services import monitoring

    held = monitoring.unmonitored_on_challan(item)
    if held:
        raise Refused("Not yet: no monitoring visit for {} of house {}. The data team links a visit or accepts it "
                      "as an exception on the household's page.".format(PHASE_NAMES.get(item.phase, "this phase"),
                                                                        ", ".join(held)), 400)


def due(user, item, fingerprint, step_order):
    """The level the user is deciding at, after every check that what they saw is still true."""
    if item.status not in OPEN_STATUSES:
        raise Refused("This was already decided. The page shows how it stands now.", 409)
    if item.fingerprint != fingerprint:
        raise Refused("This changed in AVNI since you opened it. The page shows how it stands now.", 409)
    step = steps.due_step(item)
    if step is None:
        raise Refused("No level is set for this kind of item. Ask an administrator.", 400)
    if step.order != int(step_order):
        raise Refused("Someone else decided this level meanwhile. The page shows how it stands now.", 409)
    allowed, reason = steps.may_decide(user, item)
    if not allowed:
        raise Refused(reason, 403)
    monitored_first(item, step)
    return step


def clean(text):
    return (text or "").strip()


def advance(item, step, now):
    """Move to the next level, or finish."""
    later = steps.next_step(item, step)
    if later is not None:
        item.status, item.step_order, item.due_since = WAITING, later.order, now
    else:
        item.status, item.decided_on = VERIFIED, now
    item.rejected_on, item.escalated = None, False


def record(item, step, user, kind, now, **fields):
    return Event.objects.create(
        item=item, kind=kind, step_order=step.order if step else item.step_order, step_name=step.name if step else "",
        user=user, created_on=now, fingerprint=item.fingerprint, facts=item.facts, **fields
    )


@transaction.atomic
def verify(user, item_id, fingerprint, step_order, seen=(), comment=""):
    """Every point is right. Findings the system raised must have been ticked as seen."""
    now = timezone.now()
    item = locked(item_id)
    step = due(user, item, fingerprint, step_order)
    first = step.order == steps.chain(item.kind, item.city_id)[0].order
    if system_checks.stops(item.findings) and (first or not item.exception):
        raise Refused("This cannot be verified as it is: {}. {}".format(
            "; ".join(finding["text"] for finding in system_checks.stops(item.findings)), system_checks.STOP_HINT))
    unseen = [finding["text"] for finding in item.findings if finding["code"] not in set(seen)]
    if unseen:
        raise Refused("Tick what the system found as seen first: {}".format("; ".join(unseen)))
    points = {point.code: True for point in points_of(item.kind)}
    if first:
        item.exception = False
    advance(item, step, now)
    item.save()
    event = record(item, step, user, "verified", now, points=points, seen=list(seen), comment=clean(comment))
    if item.kind == CHALLAN_HOUSE and seen:
        gaps.accept_for_item(item, user, "other", clean(comment) or "Seen and accepted when verifying", gaps.ON_LINE, now)
    return event


SECOND_PERSON = "You checked this challan at the data team's level; a second person verifies it for Accounts"


def passed_a_level(user, item):
    """The user already passed this version of the challan at a level, so a direct check would be their second."""
    return Event.objects.filter(item=item, user=user, kind__in=steps.PASSES, fingerprint=item.fingerprint).exists()


def direct_blockers(user, item):
    """[{text, houses}]: why Accounts cannot verify this challan directly right now, read-only, before they try."""
    from verification.permissions import city_ids
    from verification.services import monitoring

    if item.kind != CHALLAN:
        return [{"text": "Only a challan and its houses can be verified directly by Accounts", "houses": []}]
    if item.status not in OPEN_STATUSES:
        return [{"text": "This challan was already decided. Reload the page to see how it stands.", "houses": []}]
    chain = steps.chain(item.kind, item.city_id)
    if not chain:
        return [{"text": "No level is set for challans. Ask an administrator.", "houses": []}]
    last, found = chain[-1], []
    allowed = city_ids(user)
    if (not user.groups.filter(pk=last.group_id).exists()
                                  or (allowed is not None and item.city_id not in allowed)):
        found.append({"text": "Only the {} team of this city can verify a challan directly. Ask the data team to check it instead."
                      .format(last.group.name), "houses": []})
    if passed_a_level(user, item):
        found.append({"text": SECOND_PERSON, "houses": []})
    if last.needs_monitoring:
        held = monitoring.unmonitored_on_challan(item)
        if held:
            found.append({"text": "No monitoring visit yet for {} of house{} {}. The data team links a visit or accepts it "
                                  "without one on the household page.".format(PHASE_NAMES.get(item.phase, "this phase"),
                                                                             "" if len(held) == 1 else "s", ", ".join(held)),
                          "houses": list(held)})
    stops = system_checks.stops(item.findings)
    if stops:
        found.append({"text": "This challan cannot be verified as it is: {}. {}".format(
            "; ".join(finding["text"] for finding in stops), system_checks.STOP_HINT), "houses": []})
    return found


@transaction.atomic
def verify_direct(user, item_id, fingerprint, seen=(), comment=""):
    """Accounts pass a challan and its open house lines at every level in one decision; agreements are never touched.

    The same rules as at the Accounts level: the paper unchanged, findings seen, the needs-monitoring rule, the city.
    A house line the system stops stays open and is returned in "left".
    """
    from verification.permissions import city_ids

    now = timezone.now()
    item = locked(item_id)
    if item.kind != CHALLAN:
        raise Refused("Only a challan and its houses can be verified directly by Accounts")
    if item.status not in OPEN_STATUSES:
        raise Refused("This was already decided. The page shows how it stands now.", 409)
    if item.fingerprint != fingerprint:
        raise Refused("This changed in AVNI since you opened it. The page shows how it stands now.", 409)
    chain = steps.chain(item.kind, item.city_id)
    if not chain:
        raise Refused("No level is set for challans. Ask an administrator.", 400)
    last = chain[-1]
    allowed = city_ids(user)
    if (not user.groups.filter(pk=last.group_id).exists()
                                  or (allowed is not None and item.city_id not in allowed)):
        raise Refused("Only the {} team of this city can verify a challan directly".format(last.group.name), 403)
    if passed_a_level(user, item):
        raise Refused(SECOND_PERSON, 403)
    monitored_first(item, last)
    if system_checks.stops(item.findings):
        raise Refused("This cannot be verified as it is: {}. {}".format(
            "; ".join(finding["text"] for finding in system_checks.stops(item.findings)), system_checks.STOP_HINT))
    unseen = [finding["text"] for finding in item.findings if finding["code"] not in set(seen)]
    if unseen:
        raise Refused("Tick what the system found as seen first: {}".format("; ".join(unseen)))
    passed, left = [item], []
    for line in Item.objects.select_for_update().filter(kind=CHALLAN_HOUSE, record_uuid=item.record_uuid,
                                                        status__in=OPEN_STATUSES):
        (left if system_checks.stops(line.findings) else passed).append(line)
    unseen = ["house {}: {}".format(line.household_number, finding["text"]) for line in passed[1:]
              for finding in line.findings if finding["code"] not in set(seen)]
    if unseen:
        raise Refused("Tick what the system found as seen first: {}".format("; ".join(unseen)))
    events = []
    for paper in passed:
        paper.exception = False
        paper.status, paper.step_order, paper.decided_on = VERIFIED, last.order, now
        paper.rejected_on, paper.escalated = None, False
        paper.save()
        events.append(record(paper, last, user, "verified_direct", now,
                             points={point.code: True for point in points_of(paper.kind)},
                             seen=[finding["code"] for finding in paper.findings], comment=clean(comment)))
    return {"events": events, "passed": passed, "left": left}


@transaction.atomic
def verify_with_exception(user, item_id, fingerprint, step_order, category, reason):
    """Pass an item that cannot be confirmed in the usual way, with a category and a reason."""
    now = timezone.now()
    item = locked(item_id)
    step = due(user, item, fingerprint, step_order)
    if not step.allow_exception:
        raise Refused("Verify with exception is switched off for {}".format(step.name), 403)
    if category not in EXCEPTION_NAMES:
        raise Refused("Choose why this is an exception")
    reason = clean(reason)
    if len(reason) < MIN_REASON:
        raise Refused("Write the reason for the exception ({} characters or more)".format(MIN_REASON))
    item.exception = True
    advance(item, step, now)
    item.save()
    event = record(item, step, user, "verified_exception", now, category=category, comment=reason,
                   seen=[finding["code"] for finding in item.findings])
    gaps.accept_for_item(item, user, category, reason, ("no_photo",) + gaps.ON_LINE, now)
    return event


@transaction.atomic
def reject(user, item_id, fingerprint, step_order, points=(), comment=""):
    """Send it back to the field team with the reasons ticked; a note is needed only when none fits."""
    now = timezone.now()
    item = locked(item_id)
    step = due(user, item, fingerprint, step_order)
    comment = clean(comment)
    known = {point.code for point in points_of(item.kind)}
    wrong = [code for code in points if code in known]
    if not wrong and len(comment) < MIN_REASON:
        raise Refused("Switch on a problem, or type it for the field team ({} characters or more)".format(MIN_REASON))
    wrong = wrong or [OTHER]
    item.status, item.rejected_on = REJECTED, now
    item.reminded_on, item.reminder_count, item.escalated = None, 0, False
    item.save()
    return record(item, step, user, "rejected", now, points={code: False for code in wrong}, comment=comment)


def may_reopen(user, item):
    if item.status not in (VERIFIED, REJECTED, WAITING) or not steps.covers(user, item.slum):
        return False
    return any(steps.holds(user, step) for step in steps.chain(item.kind, item.city_id))


@transaction.atomic
def reopen(user, item_id, reason):
    """Put a decided item back at the first level."""
    now = timezone.now()
    item = locked(item_id)
    if item.status == WITHDRAWN:
        raise Refused("This is no longer in AVNI")
    if not may_reopen(user, item):
        raise Refused("You cannot reopen this", 403)
    reason = clean(reason)
    if len(reason) < MIN_REASON:
        raise Refused("Write why it is reopened ({} characters or more)".format(MIN_REASON))
    chain = steps.chain(item.kind, item.city_id)
    item.status, item.step_order = WAITING, chain[0].order if chain else 1
    item.due_since, item.decided_on, item.rejected_on, item.escalated, item.exception = now, None, None, False, False
    item.save()
    return record(item, None, user, "reopened", now, comment=reason)


@transaction.atomic
def note(user, item_id, text):
    item = locked(item_id)
    if not item.slum.has_permission(user):
        raise Refused("This slum is outside your cities", 403)
    text = clean(text)
    if not text:
        raise Refused("Write the note first")
    return record(item, None, user, "note", timezone.now(), comment=text)


@transaction.atomic
def accept_gap(user, gap_id, category, reason):
    """Close a gap that cannot be corrected, as an exception."""
    gap = Gap.objects.select_for_update().select_related("slum").filter(pk=gap_id).first()
    if gap is None:
        raise Refused("This no longer exists", 404)
    if gap.closed_on is not None:
        raise Refused("This was already closed. The page shows how it stands now.", 409)
    owner = {"no_factsheet": FACTSHEET, "no_monitoring": MONITORING}.get(gap.kind, CHALLAN_HOUSE)
    first = steps.chain(owner, gap.city_id)[:1]
    if not gap.slum.has_permission(user) or not (first and steps.holds(user, first[0])):
        raise Refused("Only the first level of household checks can accept a missing paper", 403)
    if category not in EXCEPTION_NAMES:
        raise Refused("Choose why this is an exception")
    reason = clean(reason)
    if len(reason) < MIN_REASON:
        raise Refused("Write the reason for the exception ({} characters or more)".format(MIN_REASON))
    gaps.accept(gap, user, category, reason)
    return gap


@transaction.atomic
def note_gap(user, gap_id, text):
    """Tell the city team something about a missing paper; it goes in their next email with that paper."""
    gap = Gap.objects.select_for_update().select_related("slum").filter(pk=gap_id).first()
    if gap is None:
        raise Refused("This no longer exists", 404)
    if gap.closed_on is not None:
        raise Refused("This was already closed. The page shows how it stands now.", 409)
    if not gap.slum.has_permission(user) or not steps.notes_gaps(user):
        raise Refused("Only the data team can write to the city team about a missing paper", 403)
    text = clean(text)[:500]
    if not text:
        raise Refused("Write the note first")
    return GapNote.objects.create(gap=gap, user=user, text=text)


def may_link(user, slum, city_id):
    first = steps.chain(MONITORING, city_id)[:1]
    return slum.has_permission(user) and bool(first and steps.holds(user, first[0]))


@transaction.atomic
def link_visit(user, slum, household_uuid, visit_uuid, phases, comment):
    """Count a monitoring visit for phases of a household (the data team's word), with a comment."""
    from survey.models import Record
    from verification.models import MonitoringLink
    from verification.services.facts import MONITORED_PHASES, MONITORING_FORM

    city_id = slum.electoral_ward.administrative_ward.city_id
    if not may_link(user, slum, city_id):
        raise Refused("Only the first level of monitoring checks can link a visit", 403)
    phases = sorted({phase for phase in phases if phase in MONITORED_PHASES})
    if not phases:
        raise Refused("Tick the phases this visit covered")
    comment = clean(comment)
    if len(comment) < MIN_REASON:
        raise Refused("Write why this visit counts for these phases ({} characters or more)".format(MIN_REASON))
    house = Item.objects.filter(slum=slum, household_uuid=household_uuid, kind="agreement").exclude(status=WITHDRAWN).first()
    if house is None:
        raise Refused("This household is not being checked", 404)
    visit = Record.objects.filter(external_id=visit_uuid, kind="encounter", encounter_type=MONITORING_FORM,
                                  is_voided=False, slum=slum).first()
    if visit is None:
        raise Refused("That monitoring visit is not in this slum's synced copy", 404)
    if MonitoringLink.objects.filter(household_uuid=household_uuid, visit_uuid=visit_uuid, removed_on__isnull=True).exists():
        raise Refused("This visit is already linked to this household; remove that link first", 409)
    link = MonitoringLink.objects.create(slum=slum, city_id=city_id, household_uuid=household_uuid,
                                         household_number=house.household_number, visit_uuid=visit_uuid, phases=phases,
                                         user=user, comment=comment)
    target = Item.objects.filter(kind=MONITORING, record_uuid=visit_uuid).exclude(status=WITHDRAWN).first() or house
    words = ", ".join(PHASE_NAMES[phase] for phase in phases)
    record(target, None, user, "linked", timezone.now(),
           comment="Counts for house {}: {}. {}".format(house.household_number, words, comment))
    return link


@transaction.atomic
def unlink_visit(user, link_id, reason):
    from verification.models import MonitoringLink

    link = MonitoringLink.objects.select_for_update().select_related("slum").filter(pk=link_id).first()
    if link is None or link.removed_on is not None:
        raise Refused("This link is no longer there", 404)
    if not may_link(user, link.slum, link.city_id):
        raise Refused("Only the first level of monitoring checks can remove a link", 403)
    reason = clean(reason)
    if len(reason) < MIN_REASON:
        raise Refused("Write why the link is removed ({} characters or more)".format(MIN_REASON))
    now = timezone.now()
    link.removed_on, link.removed_by, link.removed_reason = now, user, reason
    link.save(update_fields=["removed_on", "removed_by", "removed_reason"])
    target = (Item.objects.filter(kind=MONITORING, record_uuid=link.visit_uuid).exclude(status=WITHDRAWN).first()
              or Item.objects.filter(kind="agreement", household_uuid=link.household_uuid).first())
    if target is not None:
        record(target, None, user, "unlinked", now, comment="No longer counts for house {}. {}".format(link.household_number, reason))
    return link
