"""Turns the synced records into items to check and keeps them in step with AVNI. Local database only."""

import logging
from collections import Counter, defaultdict, namedtuple

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from master.models import Slum
from notification.services import reporting
from survey.models import Record
from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, CHANGED, FACTSHEET, MONITORING, OPEN_STATUSES, REJECTED, SENT_AGAIN, STATUS_NAMES, VERIFIED,
    WAITING, WITHDRAWN, Event, Item,
)
from verification.services import facts as reader
from verification.services import form_history, gaps, scope, steps, system_checks

logger = logging.getLogger(__name__)

Draft = namedtuple(
    "Draft", "kind record_uuid household_uuid household_number phase label facts info findings uploaded_by uploaded_on"
)
DECISIONS = steps.PASSES + ("rejected",)


def city_of(slum):
    return slum.electoral_ward.administrative_ward.city_id


def slums_to_refresh(settings, slum_ids=None):
    """Slums of the switched-on cities that hold challans, toilet records or items."""
    if not settings:
        return []
    start = min(setting.verify_from for setting in settings.values())
    found = set(Record.objects.filter(is_voided=False, city_id__in=list(settings)).filter(
        Q(kind="subject", subject_type=reader.REGISTER)
        | Q(kind="program_encounter", encounter_type=reader.TRACKING)
        | Q(kind="program_encounter", encounter_type=reader.DAILY, last_modified_at__gte=reader.start_moment(start))
    ).exclude(slum_id__isnull=True).values_list("slum_id", flat=True).distinct())
    found |= set(Item.objects.exclude(status=WITHDRAWN).values_list("slum_id", flat=True).distinct())
    if slum_ids is not None:
        found &= set(slum_ids)
    slums = Slum.objects.filter(id__in=found).select_related("electoral_ward__administrative_ward")
    return [slum for slum in slums if city_of(slum) in settings]


def run(slum_ids=None, now=None):
    """Refresh every slum in scope (or the ones named). Returns counts of what moved."""
    now = now or timezone.now()
    settings = scope.settings_by_city()
    totals = Counter()
    for slum in slums_to_refresh(settings, slum_ids):
        totals.update(refresh_slum(slum, settings[city_of(slum)], now))
        totals["slums"] += 1
    return totals


def nightly():
    """The nightly step: one slum that fails is reported and the others still run."""
    settings = scope.settings_by_city()
    totals = Counter()
    for slum in slums_to_refresh(settings):
        with reporting.record(slum=slum.name):
            try:
                totals.update(refresh_slum(slum, settings[city_of(slum)]))
            except Exception as exc:  # noqa: BLE001 - reported on the run; the next slum goes on
                logger.exception("Verification of %s not refreshed", slum.name)
                reporting.fail(exc)
    reporting.note(**totals)
    return sum(totals.values())


def refresh_slum(slum, setting, now=None):
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    with transaction.atomic():
        # One refresh of a slum at a time (the nightly step and the page's button): the second waits, then reads afresh.
        Slum.objects.select_for_update().filter(pk=slum.pk).values_list("pk", flat=True).first()
        picture = reader.picture(slum.id, setting.verify_from)
        drafts = build(picture, today)
        counts = apply(slum, city_of(slum), drafts, now)
        counts.update(gaps.sync(slum, city_of(slum), picture, drafts, setting.verify_from, now))
    return counts


def same_delivery(one, other, days):
    """Whether two challans of a house and phase, of these dates, can only be for one delivery. days: the days material of the
    phase was given, more than one when extra material came. Each challan belongs to the nearest day."""
    if len(days) < 2 or not one or not other:
        return True
    nearest, others = (min(days, key=lambda day: abs((day - date).days)) for date in (one, other))
    return nearest == others and days.count(nearest) < 2


def build(picture, today):
    """{(kind, record uuid, household uuid): Draft} for everything in scope in the slum."""
    challans, houses, toilets = picture["challans"], picture["houses"], picture["toilets"]
    # One paper challan with two phases is entered once per phase (same number, often the same photo) since
    # 2026-12-24: such entries are one challan, not a repeat. S4 counts by number AND phase.
    # A number with no digit other than zero ("0000", "NA", "-") is a placeholder: never one paper challan.
    numbers = Counter((system_checks.number_key(challan["number"]), challan["phase"]) for challan in challans)
    paper_of = {challan["uuid"]: system_checks.same_paper_key(challan["number"]) for challan in challans}
    on_paper = defaultdict(list)
    on_photo = defaultdict(list)
    for challan in challans:
        if paper_of[challan["uuid"]] is not None:
            on_paper[paper_of[challan["uuid"]]].append(challan)
        for photo in challan["photos"]:
            on_photo[photo["url"]].append(challan)

    def same_paper(one, other):
        key = paper_of[one["uuid"]]
        return key is not None and key == paper_of[other["uuid"]] and one["phase"] != other["phase"]

    def photo_counts(challan):
        """{url: entries carrying it}, leaving out the other phases of the same paper challan (S5)."""
        return {photo["url"]: len([other for other in on_photo[photo["url"]] if not same_paper(challan, other)])
                for photo in challan["photos"]}

    def same_challan(challan):
        """Phase names of the other entries of this paper challan."""
        return sorted({other["phase_name"] or "no phase" for other in on_paper.get(paper_of[challan["uuid"]], ())
                       if same_paper(challan, other)})
    on_phase = defaultdict(list)
    for challan in challans:
        for uuid in challan["households"]:
            on_phase[(uuid, challan["phase"])].append(challan)
    agreement_photos = Counter(photo["url"] for toilet in toilets.values() for photo in toilet["photos"])
    sheet_photos = Counter(photo["url"] for sheet in picture["factsheets"].values() for photo in sheet["photos"])
    drafts = {}

    def add(draft):
        drafts[(draft.kind, draft.record_uuid, draft.household_uuid)] = draft

    for challan in challans:
        if not challan["in_scope"]:
            continue
        number = challan["number"] or "(no number)"
        other_phases = same_challan(challan)
        facts = {
            "number": challan["number"], "day": reader.iso(challan["day"]), "phase": challan["phase"],
            "materials": challan["materials"], "photos": challan["photos"],
        }
        info = {
            "comment": challan["comment"], "households": len(challan["households"]), "source": challan["uuid"],
            "modified_by": challan["modified_by"], "modified_on": reader.iso(challan["modified_on"]),
            "saved": reader.iso(challan["modified_on"]),
            "shared_with": picture.get("elsewhere", {}).get(challan["uuid"], []),
            "same_challan": other_phases,
        }
        peers = {"numbers": numbers, "photos": photo_counts(challan), "households": len(challan["households"])}
        add(Draft(CHALLAN, challan["uuid"], "", "", challan["phase"], short("Challan {}".format(number)), facts, info,
                  system_checks.challan(facts, peers, today), challan["by"], challan["on"]))
        for uuid in challan["households"]:
            house, toilet = houses.get(uuid), toilets.get(uuid)
            facts = {
                "house": house["number"] if house else "", "head": house["head"] if house else "",
                "phase": challan["phase"], "photos": [photo["url"] for photo in challan["photos"]],
                "form_day": reader.iso(toilet["dates"].get(challan["phase"])) if toilet else None,
                "agreement_cancelled": bool(toilet and toilet["is_cancelled"]),
                "shifted": bool(toilet and toilet["shifted"]),
            }
            info = {
                "challan": challan["number"], "challan_day": reader.iso(challan["day"]),
                "problem": picture["missing"].get(uuid, ""),
                "form": toilet["form"] if toilet else "",
                "agreement_day": reader.iso(toilet["agreement"]) if toilet else None,
                "agreement_cancelled": bool(toilet and toilet["is_cancelled"]),
                "shifted": bool(toilet and toilet["shifted"]),
                "comment": challan["comment"], "same_challan": list(other_phases), "saved": reader.iso(challan["modified_on"]),
            }
            extra = toilet["extra_days"].get(challan["phase"], []) if toilet else []
            days = [day for day in [toilet["dates"].get(challan["phase"])] + extra if day] if extra else []
            if extra:
                info["extra_days"] = [reader.iso(day) for day in extra]
            if toilet and toilet["written_off"]:
                info["written_off"] = True
            others = [other["number"] or "(no number)" for other in on_phase[(uuid, challan["phase"])]
                      if other["uuid"] != challan["uuid"] and same_delivery(challan["day"], other["day"], days)]
            label = short("House {} on challan {}".format(facts["house"] or "?", number))
            add(Draft(CHALLAN_HOUSE, challan["uuid"], uuid, facts["house"], challan["phase"], label, facts, info,
                      system_checks.challan_house(facts, info, {"same_phase": others}), challan["by"], challan["on"]))

    for uuid, toilet in toilets.items():
        house = houses[uuid]
        facts = {
            "house": house["number"], "head": house["head"], "day": reader.iso(toilet["agreement"]),
            "photos": toilet["photos"], "cancelled": reader.iso(toilet["cancelled"]), "is_cancelled": toilet["is_cancelled"],
        }
        if toilet["written_off"]:
            facts["written_off"] = True
        info = {
            "form": toilet["form"], "source": toilet["uuid"], "completed": reader.iso(toilet["completed"]),
            "phases": {phase: reader.iso(day) for phase, day in toilet["dates"].items()},
            "is_cancelled": toilet["is_cancelled"], "saved": reader.iso(toilet["saved"]), "other": toilet.get("other"),
        }
        add(Draft(AGREEMENT, uuid, uuid, house["number"], "", "Agreement, house {}".format(house["number"]), facts,
                  info, system_checks.agreement(facts, {"photos": agreement_photos, "other": toilet.get("other")}, today), toilet["by"], toilet["on"]))

    for uuid, visits_of in picture.get("monitoring", {}).items():
        house, toilet = houses.get(uuid), toilets.get(uuid)
        if house is None:
            continue
        given = {phase: reader.iso(day) for phase, day in (toilet["dates"] if toilet else {}).items() if phase in reader.MONITORED_PHASES}
        for visit in visits_of:
            facts = {
                "house": house["number"], "head": house["head"], "day": reader.iso(visit["day"]), "phases": visit["phases"],
                "photos": visit["photos"], "answers": visit["answers"],
            }
            info = {"given": {phase: day for phase, day in given.items() if day}, "project": visit["project"],
                    "updated": reader.iso(visit["updated"]), "saved": reader.iso(visit["saved"])}
            label = short("Monitoring, house {}, {}".format(house["number"], visit["day"].strftime("%d-%m-%Y")))
            add(Draft(MONITORING, visit["uuid"], uuid, house["number"], "", label, facts, info,
                      system_checks.monitoring(facts, info, today), visit["by"], visit["on"]))

    for uuid, sheet in picture["factsheets"].items():
        house, toilet = houses[uuid], toilets[uuid]
        facts = {
            "house": house["number"], "head": sheet["head"], "number_inside": sheet["number"], "photos": sheet["photos"],
            "completed": reader.iso(toilet["completed"]), "registered_head": house["head"],
        }
        info = {
            "registered_head": house["head"], "day": reader.iso(sheet["day"]), "source": sheet["uuid"],
            "completed": reader.iso(toilet["completed"]), "saved": reader.iso(sheet["saved"]), "other": sheet.get("other"),
        }
        add(Draft(FACTSHEET, uuid, uuid, house["number"], "", "Factsheet, house {}".format(house["number"]), facts,
                  info, system_checks.factsheet(facts, info, {"photos": sheet_photos}), sheet["by"], sheet["on"]))
    return drafts


def short(text, size=120):
    return text if len(text) <= size else text[:size - 1] + "\u2026"


def undone(item, print_of):
    """True when a paper sent back by a change in AVNI returns to exactly what was decided before, with nobody having
    decided anything since (the Sanitation desk's Undo, or the field team putting the old photo back)."""
    if item.status not in (CHANGED, SENT_AGAIN):
        return False
    last = item.events.filter(kind__in=("changed", "sent_again")).last()
    if last is None or (last.points or {}).get("before", {}).get("fingerprint") != print_of:
        return False
    return not item.events.filter(pk__gt=last.pk, kind__in=DECISIONS + ("reopened",)).exists()


def first_order(kind, city_id, cache):
    chain = steps.chain(kind, city_id, cache)
    return chain[0].order if chain else 1


def log(item, kind, now, changes=None, comment=""):
    Event.objects.create(
        item=item, kind=kind, created_on=now, fingerprint=item.fingerprint, facts=item.facts,
        changes=changes or [], comment=comment, step_order=item.step_order,
    )


def compare_visits(drafts, existing, today):
    """Note on each monitoring visit what changed since it was last read, and word its remarks by that."""
    for key, draft in list(drafts.items()):
        if draft.kind != MONITORING:
            continue
        info = dict(draft.info, known=form_history.visit_history(existing.get(key), draft.facts, draft.info["updated"] or ""))
        drafts[key] = draft._replace(info=info, findings=system_checks.monitoring(draft.facts, info, today))


def apply(slum, city_id, drafts, now):
    """Create, update, send back or withdraw the slum's items so they match the drafts."""
    # Locked, so a decision made while the nightly step runs waits for it instead of being overwritten.
    records = {draft.record_uuid for draft in drafts.values()}
    existing = {(item.kind, item.record_uuid, item.household_uuid): item
                for item in Item.objects.select_for_update().filter(Q(slum=slum) | Q(record_uuid__in=records)).order_by("pk")}
    cache = steps.chains()      # read after the papers are locked: the Levels page moves both together
    counts, again = Counter(), set()
    compare_visits(drafts, existing, timezone.localtime(now).date())
    for key, draft in drafts.items():
        item = existing.get(key)
        print_of = reader.fingerprint(draft.facts)
        shown = {
            "household_number": draft.household_number, "phase": draft.phase, "label": draft.label,
            "info": draft.info, "findings": draft.findings, "uploaded_by": draft.uploaded_by,
            "uploaded_on": draft.uploaded_on,
        }
        if item is None:
            item = Item.objects.create(
                kind=draft.kind, slum=slum, city_id=city_id, record_uuid=draft.record_uuid,
                household_uuid=draft.household_uuid, facts=draft.facts, fingerprint=print_of,
                step_order=first_order(draft.kind, city_id, cache), first_seen=now, due_since=now, **shown
            )
            log(item, "arrived", now)
            counts["arrived"] += 1
            continue
        for field, value in shown.items():
            setattr(item, field, value)
        other_levels = steps.chain(item.kind, item.city_id, cache) != steps.chain(item.kind, city_id, cache)
        if item.slum_id != slum.id:
            words = "Moved in AVNI from {} to {}".format(item.slum.name, slum.name)
            if other_levels and item.is_open:       # its level number means another level in the new city
                item.step_order, item.due_since, item.escalated = first_order(item.kind, city_id, cache), now, False
                words += "; that city has other levels, so it is checked again from the first"
            Event.objects.create(item=item, kind="reopened" if other_levels and item.is_open else "changed", created_on=now,
                                 fingerprint=item.fingerprint, facts=item.facts, step_order=item.step_order, comment=words)
            item.slum, item.city_id = slum, city_id
            counts["moved"] += 1
        if item.status == WITHDRAWN:
            gone = item.events.filter(kind="withdrawn").last()
            unchanged = gone is not None and gone.fingerprint == print_of and gone.category in STATUS_NAMES
            if unchanged:
                item.status, item.step_order = gone.category, gone.step_order or item.step_order
                note = "Back in AVNI unchanged; its earlier decisions stand"
                if other_levels and item.is_open:
                    item.step_order, item.due_since = first_order(item.kind, city_id, cache), now
                    note = "Back in AVNI in a city with other levels; checked again from the first level"
            else:
                item.changes_on_return = reader.changes(item.facts, draft.facts)
                item.status, item.step_order, item.due_since = WAITING, first_order(item.kind, city_id, cache), now
                item.decided_on, item.exception = None, False
                note = "Back in AVNI with changes; checked again from the first level" if gone else "Back in AVNI"
            item.facts, item.fingerprint = draft.facts, print_of
            item.save()
            log(item, "arrived", now, changes=getattr(item, "changes_on_return", None), comment=note)
            counts["arrived"] += 1
        elif item.fingerprint != print_of and undone(item, print_of):
            last = item.events.filter(kind__in=("changed", "sent_again")).last()
            before = last.points.get("before", {})
            changed = reader.changes(item.facts, draft.facts)
            item.facts, item.fingerprint = draft.facts, print_of
            item.status, item.step_order = before["status"], before["step_order"]
            item.exception = before.get("exception", False)
            item.save()
            log(item, "arrived", now, changes=changed, comment="The change was undone in AVNI; the earlier decisions stand again")
            counts["restored"] += 1
        elif item.fingerprint != print_of:
            changed = reader.changes(item.facts, draft.facts)
            decided = item.events.filter(kind__in=DECISIONS).exists()
            before = {"fingerprint": item.fingerprint, "status": item.status, "step_order": item.step_order,
                      "exception": item.exception}
            item.facts, item.fingerprint = draft.facts, print_of
            if item.status == REJECTED:
                item.status = SENT_AGAIN
                if item.kind == CHALLAN:
                    again.add(item.record_uuid)
            elif decided and item.status in (VERIFIED, WAITING):
                item.status = CHANGED
            if decided:
                item.step_order, item.due_since, item.decided_on = first_order(item.kind, city_id, cache), now, None
                item.escalated = item.exception = False
                Event.objects.create(item=item, kind="sent_again" if item.status == SENT_AGAIN else "changed", created_on=now,
                                     fingerprint=item.fingerprint, facts=item.facts, changes=changed,
                                     step_order=item.step_order, points={"before": before})
                counts[item.status] += 1
            item.save()
        else:
            item.save()
    for key, item in existing.items():
        if key not in drafts and item.status != WITHDRAWN and item.slum_id == slum.id:
            before = item.status
            item.status = WITHDRAWN
            item.save(update_fields=["status"])
            Event.objects.create(item=item, kind="withdrawn", created_on=now, fingerprint=item.fingerprint, facts=item.facts,
                                 step_order=item.step_order, category=before,
                                 comment="No longer in AVNI or no longer in scope (voided, taken off the challan, or moved)")
            counts["withdrawn"] += 1
    counts.update(lined_up(again, cache, now))
    counts.update(settle(Item.objects.filter(slum=slum, status__in=OPEN_STATUSES), cache, now))
    return counts


def lined_up(challans, cache, now):
    """The houses of a challan that came again are due from now, and from the first level: they waited while it
    was sent back, and the paper they are checked on is new."""
    counts = Counter()
    if not challans:
        return counts
    for line in Item.objects.select_for_update().filter(kind=CHALLAN_HOUSE, record_uuid__in=challans,
                                                         status__in=OPEN_STATUSES):
        first = first_order(CHALLAN_HOUSE, line.city_id, cache)
        line.due_since = now
        if line.step_order > first:
            line.step_order = first
            log(line, "changed", now, comment="Its challan came again; checked again from the first level")
            counts["lined_up"] += 1
        line.save(update_fields=["due_since", "step_order"])
    return counts


def settle(items, cache, now):
    """An open paper past the last level (that level was switched off): verified when somebody passed this version of it,
    else it waits at the first level. Nothing is verified that nobody checked."""
    counts, past = Counter(), []
    for item in items:
        chain = steps.chain(item.kind, item.city_id, cache)
        if chain and item.step_order > chain[-1].order:
            past.append((item, chain[0]))
    passed = steps.passed_now([item for item, _ in past])
    for item, first in past:
        if not passed.get(item.pk):
            item.step_order = first.order
            item.save(update_fields=["step_order"])
            continue
        item.status, item.decided_on = VERIFIED, now
        item.save(update_fields=["status", "decided_on"])
        Event.objects.create(item=item, kind="verified", created_on=now, fingerprint=item.fingerprint, facts=item.facts,
                             step_order=item.step_order, comment="The level it waited at was removed (switched off); every level before it "
                                                                 "had verified it")
        counts["settled"] += 1
    return counts
