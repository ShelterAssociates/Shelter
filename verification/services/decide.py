"""The only place a decision is written: verify, verify with exception, reject, reopen, note."""

from django.db import transaction
from django.utils import timezone

from utils.asked import plain_text
from verification.models import (
    CHALLAN, CHALLAN_HOUSE, EXCEPTION_NAMES, FACTSHEET, MONITORING, OPEN_STATUSES, REJECTED, VERIFIED, WAITING, WITHDRAWN, CheckPoint, Event, Gap, GapNote,
    Item,
)
from verification.services import agreement_check, gaps, steps, system_checks

MIN_REASON, MOST_TEXT = 10, 4000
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


def plural(houses):
    return "house{} {}".format("" if len(houses) == 1 else "s", ", ".join(houses))


def asked_first(item, step):
    """[{text, houses}]: what this level asks for before it passes a challan and is not there yet. Sending back is free."""
    from verification.services import agreements, monitoring, scope

    found = []
    if item.kind != CHALLAN:
        return found
    if step.needs_monitoring:
        houses = monitoring.unmonitored_on_challan(item)
        if houses:
            setting = scope.setting_for(item.city_id)
            visit = "monitoring visit" if setting and setting.monitoring_rule == "visit" else "checked monitoring visit"
            found.append({"houses": list(houses), "text": "Not yet: no {} for {} of {}. The data team checks or links a visit, or "
                          "accepts it without one on the household page.".format(
                              visit, PHASE_NAMES.get(item.phase, "this phase"), plural(houses))})
    if step.needs_agreement:
        houses = agreements.unverified_on_challan(item)
        if houses:
            found.append({"houses": list(houses), "text": "Not yet: the agreement of {} is not verified. The data team checks it "
                          "in the Agreements list.".format(plural(houses))})
    return found


def may_pass(item, step):
    asked = asked_first(item, step)
    if asked:
        raise Refused(" ".join(row["text"] for row in asked), 400)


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
    return step


def clean(text):
    text = plain_text(text)
    if len(text) > MOST_TEXT:
        raise Refused("Write at most {} characters".format(MOST_TEXT))
    return text


def lift_days(value):
    days = agreement_check.days_from(value)
    if days is None:
        raise Refused("Older delivery dates can be allowed for 0 to {} days".format(agreement_check.MAX_DAYS))
    return days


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


def first_level(item, step, cache=None):
    return step.order == steps.chain(item.kind, item.city_id, cache)[0].order


def stopped(item, step, cache=None):
    """The findings that stop a verification; after an exception at the first level the later levels may agree with it."""
    return system_checks.stops(item.findings) if first_level(item, step, cache) or not item.exception else []


def stop_text(stops, paper="This"):
    return "{} cannot be verified as it is: {}. {}".format(
        paper, "; ".join(finding["text"] for finding in stops), system_checks.STOP_HINT)


def pass_level(item, step, user, now, seen, comment):
    """Write one verification at one level."""
    if first_level(item, step):
        item.exception = False
    advance(item, step, now)
    item.save()
    event = record(item, step, user, "verified", now, points={point.code: True for point in points_of(item.kind)},
                   seen=list(seen), comment=clean(comment))
    if item.kind == CHALLAN_HOUSE and seen:
        gaps.accept_for_item(item, user, "other", clean(comment) or "Seen and accepted when verifying", gaps.ON_LINE, now)
    return event


@transaction.atomic
def verify(user, item_id, fingerprint, step_order, seen=(), comment="", days=0):
    """Every point is right. Findings the system raised must have been ticked as seen. `days`: how long the field team may
    enter older delivery dates in AVNI once an agreement is verified."""
    now, days = timezone.now(), lift_days(days)
    item = locked(item_id)
    step = due(user, item, fingerprint, step_order)
    may_pass(item, step)
    stops = stopped(item, step)
    if stops:
        raise Refused(stop_text(stops))
    unseen = [finding["text"] for finding in item.findings if finding["code"] not in set(seen)]
    if unseen:
        raise Refused("Tick what the system found as seen first: {}".format("; ".join(unseen)))
    event = pass_level(item, step, user, now, seen, comment)
    agreement_check.mark(item, days)
    return event


NOT_A_CHALLAN = "Only a challan and its houses can be checked from a bill"


def direct_blockers(user, item):
    """[{text, houses, waiting_for}]: why the user cannot verify this challan from a bill right now, read-only, before
    they try. `waiting_for` is set when it waits at a level that is not theirs."""
    def say(text, houses=(), waiting_for=""):
        return {"text": text, "houses": list(houses), "waiting_for": waiting_for}

    if item.kind != CHALLAN:
        return [say(NOT_A_CHALLAN)]
    if item.status not in OPEN_STATUSES:
        return [say("This challan was already decided. Reload the page to see how it stands.")]
    step = steps.due_step(item)
    if step is None:
        return [say("No level is set for challans. Ask an administrator.")]
    if not steps.holds(user, step):
        return [say("Waiting for {}.".format(steps.called(step)), waiting_for=steps.called(step))]
    allowed, reason = steps.may_decide(user, item)
    found = [] if allowed else [say(reason)]
    found += [say(row["text"], row["houses"]) for row in asked_first(item, step)]
    stops = stopped(item, step)
    return found + ([say(stop_text(stops, "This challan"))] if stops else [])


@transaction.atomic
def verify_direct(user, item_id, fingerprint, seen=(), comment=""):
    """Check now on a bill: an ordinary verification of a challan at the level it waits at, for a user who holds that
    level, together with its open house lines that wait for the same user. It moves one level on.

    {events, passed, left, done, waiting_for}: `left` are the house lines that wait for somebody else or that the
    system stops; `done` says the challan is verified at every level, `waiting_for` names the level it waits at next.
    Agreements are never touched.
    """
    item = locked(item_id)
    if item.kind != CHALLAN:
        raise Refused(NOT_A_CHALLAN)
    lines = list(Item.objects.select_for_update().select_related("slum").filter(
        kind=CHALLAN_HOUSE, record_uuid=item.record_uuid, status__in=OPEN_STATUSES).order_by("household_number", "id"))
    now, cache = timezone.now(), steps.chains()     # the levels as they are once every paper is locked
    step = steps.due_step(item, cache)
    if item.is_open and step is not None and not steps.holds(user, step):
        raise Refused("Waiting for {}.".format(steps.called(step)), 403)
    step = due(user, item, fingerprint, step.order if step else 0)
    may_pass(item, step)
    stops = stopped(item, step, cache)
    if stops:
        raise Refused(stop_text(stops))
    unseen = [finding["text"] for finding in item.findings if finding["code"] not in set(seen)]
    passing, left = [(item, step)], []
    for line in lines:
        own = steps.due_step(line, cache)
        if not steps.may_decide(user, line, cache, ())[0] or stopped(line, own, cache):
            left.append(line)
            continue
        passing.append((line, own))
        unseen += ["house {}: {}".format(line.household_number, finding["text"])
                   for finding in line.findings if finding["code"] not in set(seen)]
    if unseen:
        raise Refused("Tick what the system found as seen first: {}".format("; ".join(unseen)))
    events = [pass_level(paper, level, user, now, [finding["code"] for finding in paper.findings], comment)
              for paper, level in passing]
    return {"events": events, "passed": [paper for paper, _ in passing], "left": left,
            "done": item.status == VERIFIED, "waiting_for": steps.waiting_for(item, cache)}


@transaction.atomic
def verify_with_exception(user, item_id, fingerprint, step_order, category, reason, days=0):
    """Pass an item that cannot be confirmed in the usual way, with a category and a reason."""
    now, days = timezone.now(), lift_days(days)
    item = locked(item_id)
    step = due(user, item, fingerprint, step_order)
    may_pass(item, step)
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
    agreement_check.mark(item, days)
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
    event = record(item, step, user, "rejected", now, points={code: False for code in wrong}, comment=comment)
    agreement_check.mark(item)
    return event


def may_reopen(user, item, cache=None):
    """A level can take back what it or an earlier level passed; once a paper is verified, any of its levels can.
    A later level cannot reach back before its turn."""
    if item.status not in (VERIFIED, REJECTED, WAITING) or not steps.covers(user, item.slum):
        return False
    reached = None if item.status == VERIFIED else steps.due_step(item, cache)
    return any(steps.holds(user, step) for step in steps.chain(item.kind, item.city_id, cache)
               if reached is None or step.order <= reached.order)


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
    event = record(item, None, user, "reopened", now, comment=reason)
    agreement_check.mark(item)
    return event


@transaction.atomic
def note(user, item_id, text):
    """Anyone who can open the paper may write on it at any time; the history shows their name and level."""
    item = locked(item_id)
    if not item.slum.has_permission(user):
        raise Refused("This slum is outside your cities", 403)
    text = clean(text)
    if not text:
        raise Refused("Write the note first")
    levels = [step.name for step in steps.chain(item.kind, item.city_id) if steps.holds(user, step)]
    event = Event(item=item, kind="note", step_order=item.step_order, step_name=", ".join(levels)[:60], user=user,
                  fingerprint=item.fingerprint, facts=item.facts, comment=text)
    event.save()
    return event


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
