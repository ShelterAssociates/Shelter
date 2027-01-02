"""Shifted houses on challans: when a phase was shifted from house 43 to 161, the original challan should name 161.

propose(slum)   reads the web app's copy only and says, line by line, which challan names a house whose material was
                shifted, and either that it can be changed or why a person must look at it. Any doubt is a reason.
refresh()       keeps those lines in ShiftedChallan, for the page "Shifted houses".
apply(user, ..) one line, through the desk's own checked and logged save (safe_write). The shift is worked out again
                from the copy, and then checked on AVNI's own records twice: at the review and right before the write.
after_sync()    the nightly step: the list again and, only with SHIFTED_CHALLANS_AUTOMATIC, the lines without any doubt.

A shift that is corrected or removed after the challan was changed is listed, never reversed.
"""

import hashlib
import json
import logging
import re
from collections import defaultdict

import requests
from dateutil import parser
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from avni.client import AvniError
from invoices.billed import OLD_PHASE_CODES
from invoices import shifted_bills
from invoices.models import Invoice, InvoiceHouse, InvoiceLine, house_key
from master.models import Slum
from mastersheet.extra_material import PHASE_CODES, shift_sources
from mastersheet.models import InvoiceItems, ToiletConstruction, household_key, household_list
from mastersheet.sheet.legacy import normalize_household_number
from mastersheet.writeoff import WRITTEN_OFF
from notification.services import queue, reporting
from sanitation_desk import permissions
from sanitation_desk.models import RecordChange, ShiftedChallan
from sanitation_desk.services import budget, copy_sync, days, entries, live, register, register_rules, rule_history, safe_write, slum_view
from survey.models import Answer, Record
from verification.services import system_checks

logger = logging.getLogger(__name__)

CATEGORY = "shifted"
NOT_APPLIED = "not_applied"
NOT_SAVED = ("failed", "written", "unverified")      # AVNI refused the save, or did not confirm it
CHANGES_A_NIGHT = 25          # the automatic run stops there; the rest waits for the next night
ERRORS_IN_A_ROW = 3           # the automatic run stops after so many: it is not about one challan then
CHANGED_SINCE = "This line changed since the list was made. Look at it again before changing the challan."


def tolerance():
    """Days a challan may differ from the original delivery date: the one data verification and Accounts compare with."""
    return settings.VERIFICATION_DATE_TOLERANCE_DAYS


# -- the list, worked out from the copy ------------------------------------------------

def propose(slum):
    """[line] for one slum: `reason` is empty when the challan can be changed by button. Reads the copy only."""
    return Picture(slum).lines()


class Picture(object):
    """One slum as the copy holds it, and what the shifts in it ask of its challans."""

    def __init__(self, slum):
        self.slum = slum
        self.houses = slum_view.households(slum)
        self.challans = slum_view.copy_challans(slum)
        self.entries = self.giving_entries()
        self.named = self.receiving_houses()
        self.applied = self.applied_changes()
        self.written_off = {house_key(number) for number in ToiletConstruction.objects.filter(
            slum=slum, status=WRITTEN_OFF).values_list("household_number", flat=True)}
        self._bills = None

    @property
    def bills(self):
        if self._bills is None:
            self._bills = Bills(self.slum)
        return self._bills

    def number(self, uuid, otherwise=""):
        row = self.houses.get(uuid)
        return (normalize_household_number(row["number"]) if row else normalize_household_number(otherwise or None)) or "(unknown)"

    def giving_entries(self):
        """{house: [tracking entry that shifted material]}; every done entry, because a house that started again has a new one."""
        owner = {entry["uuid"]: uuid for uuid, row in self.houses.items() for entry in (row.get("all_entries") or {}).get("tracking", ())}
        shifted = Record.objects.filter(kind="program_encounter", external_id__in=list(owner), is_voided=False,
                                        answers__question__name=register.IS_SHIFTED,
                                        answers__value_text__in=(register.WITHIN_SLUM, register.OUTSIDE_SLUM))
        newest = dict(shifted.order_by("version").values_list("external_id", "id"))      # one per entry, its latest version
        answers = slum_view.copy_answers(newest.values(), slum_view.TRACKING_QUESTIONS)
        found = defaultdict(list)
        for entry_uuid, record_id in sorted(newest.items()):
            found[owner[entry_uuid]].append(
                slum_view.as_record({"external_id": entry_uuid, "record_datetime": None, "last_modified_at": None},
                                    answers[record_id])["observations"])
        return found

    def receiving_houses(self):
        """{(giving house, phase): {receiving house: {"day", "shifted_on", "number" of the giver}}}, from each receiving
        house's own newest entry."""
        found = defaultdict(dict)
        for uuid, row in self.houses.items():
            observations = (row["tracking"] or {}).get("observations") or {}
            sources = shift_sources(observations.get(register.SHIFTED))
            for phase, code in PHASE_CODES.items():
                for house in sources.get(code, {}).get("houses", ()):
                    found[(house["uuid"], phase)][uuid] = {"day": sources[code]["day"], "shifted_on": house["shifted_on"],
                                                           "number": house["number"]}
        return found

    def applied_changes(self):
        """{(challan, giving house, phase): (RecordChange, its shift)}: the newest change this page saved."""
        found = {}
        rows = RecordChange.objects.filter(slum=self.slum, change_set__reason_category=CATEGORY, change_set__source="challan",
                                           status__in=safe_write.WRITTEN)
        for record in rows.select_related("change_set").order_by("id"):
            shift = (record.plan.get("item") or {}).get("shift")
            if shift:
                found[(record.record_uuid, shift["giver"], shift["phase"])] = (record, shift)
        return found

    # .. the lines ..

    def lines(self):
        found, standing = [], set()
        for giver, observed in self.entries.items():
            for observations in observed:
                for phase in register.PHASES:
                    if phase not in register.as_list(observations.get(register.GIVEN)):
                        continue
                    if observations.get(register.IS_SHIFTED) == register.OUTSIDE_SLUM:
                        found.extend(self.left_the_slum(giver, phase, observations))
                        continue
                    receivers = register.as_list(observations.get(register.SHIFTED_TO[phase]))
                    if receivers:
                        standing.add((giver, phase, frozenset(receivers)))
                        found.extend(self.lines_of(giver, phase, set(receivers), observations))
        for (giver, phase), named in self.named.items():
            said = {uuid for house, its_phase, receivers in standing if (house, its_phase) == (giver, phase) for uuid in receivers}
            if set(named) - said:
                found.extend(self.lines_of(giver, phase, set(named) - said, None))
        found.extend(self.corrected(standing))
        seen, kept = set(), []
        for line in sorted(found, key=lambda line: (line["reason"] != "", slum_view.natural(line["giver_number"]), line["phase"],
                                                    line["challan_number"], line["challan_uuid"])):
            if line["stamp"] not in seen:       # two entries of one house can say the same thing
                seen.add(line["stamp"])
                kept.append(line)
        return kept

    def lines_of(self, giver, phase, receivers, observations):
        """The lines of one shift; `observations` is the giving house's entry that records it, or None when none does."""
        problems, day, shifted_on = self.shift_problems(giver, phase, receivers, observations)
        listing = [challan for challan in self.challans if self.phase_of(challan) == phase and giver in self.houses_on(challan)]
        # A challan dated after the shift is the giving house's own new material (it started again): never touched.
        later = [challan for challan in listing if shifted_on and self.day_of(challan) and self.day_of(challan) > shifted_on]
        listing = [challan for challan in listing if challan not in later]
        fitting = [challan for challan in listing if self.fits(challan, day, tolerance())]
        done = any(self.phase_of(challan) == phase and giver not in self.houses_on(challan)
                   and self.arrived(receivers, phase, day, giver, set(self.houses_on(challan)))
                   and not self.for_an_extra(challan, phase, receivers)
                   and self.fits(challan, day, register.WINDOW_DAYS) for challan in self.challans)
        if fitting or done:       # one from long before is another delivery (an earlier agreement), not a doubt about this one
            listing = [challan for challan in listing if self.day_of(challan) is None or self.fits(challan, day, register.WINDOW_DAYS)]
        if not listing:
            if done:
                return []
            return [self.line(None, giver, phase, receivers, shifted_on, problems + [self.nothing_found(giver, phase, later)])]
        found = []
        for challan in listing:
            reasons = problems + self.challan_problems(challan, giver, phase, receivers, day, listing, shifted_on)
            change = self.changed_back(challan, giver, phase, receivers)
            if change and change.status == "verified":
                reasons.append("This challan was changed for this shift before and has been changed back since. Check it by hand.")
            elif change:
                reasons.append("The earlier change of this challan was not confirmed by AVNI. Open it and use “Check against AVNI” "
                               "before changing the challan again.")
            certain = not reasons and not receivers & set(self.houses_on(challan))
            found.append(self.line(challan, giver, phase, receivers, shifted_on, reasons, day=day, certain=certain, change=change))
        return found

    def arrived(self, receivers, phase, day, giver, on_challan):
        """Every receiving house is on the challan, or the houses it shifted the phase on to are."""
        def there(uuid, passed):
            if uuid in on_challan:
                return True
            onward = {house for house, said in self.named.get((uuid, phase), {}).items() if said["day"] == day}
            return bool(onward) and not onward & passed and all(there(house, passed | onward) for house in onward)
        return all(there(uuid, {giver} | receivers) for uuid in receivers)

    def materials_of(self, challan, phase):
        concept = register.items_concept(phase)
        return register.as_list(challan["observations"].get(concept)) if concept else []

    def entry_of(self, uuid):
        return ((self.houses.get(uuid) or {}).get("tracking") or {}).get("observations") or {}

    def for_an_extra(self, challan, phase, receivers):
        """The challan is for an extra delivery of one of these houses, not the one the shifted material came on."""
        return any(register_rules.brought_extra(self.entry_of(uuid), phase, self.materials_of(challan, phase), self.day_of(challan))
                   for uuid in receivers if uuid in self.houses_on(challan))

    def written_off_problems(self, uuid, observations):
        """A house written off in its entry or in the mastersheet (an old write-off too): a person decides."""
        name, problems = self.number(uuid), []
        if (observations or {}).get(register.WRITE_OFF) == "Yes":
            problems.append("House {}'s entry says the material was written off.".format(name))
        if house_key(name) in self.written_off:
            problems.append("House {} is written off in the mastersheet.".format(name))
        return problems

    def shift_problems(self, giver, phase, receivers, observations):
        """(why the shift itself is in doubt, original delivery day, day it was shifted), both records of it compared."""
        named, name = self.named.get((giver, phase), {}), self.number(giver, self.name_given(giver, phase))
        problems = []
        if giver not in self.houses:
            problems.append("House {}, which gave the material, is not a house of this slum in the web app's copy.".format(name))
        elif observations is None and self.houses[giver]["tracking"] is None:
            problems.append("House {} has no Toilet Material & Construction Tracking entry{}, so the shift cannot be checked.".format(
                name, ": its material is still in the old Daily Reporting form" if self.houses[giver]["daily"] else ""))
        elif observations is None:
            problems.append("House {}'s own entry does not say that {} was shifted to {}.".format(name, phase, self.together(receivers)))
        if giver in self.houses:
            problems.extend(self.written_off_problems(giver, observations))
        if self.gave_with_extra(giver, phase, observations):
            problems.append("House {} also has extra deliveries of {}. Whether they were shifted too has to be checked by hand.".format(
                name, phase))
        for uuid in sorted(receivers, key=self.order):
            problems.extend(self.receiver_problems(uuid, giver, phase, named.get(uuid)))
        given_days = {named[uuid]["day"] for uuid in receivers if uuid in named}
        shifted_days = {named[uuid]["shifted_on"] for uuid in receivers if uuid in named}
        if observations is not None:
            shifted_days.add(days.to_day(observations.get(register.SHIFTED_ON)))
        shifted_days -= {None}
        day, shifted_on = one_of(given_days), one_of(shifted_days)
        if given_days == {None}:
            problems.append("The original delivery date is missing in the entry of {}.".format(self.together(receivers)))
        elif len(given_days) > 1:
            problems.append("The entries of {} do not give the same original delivery date.".format(self.together(receivers)))
        if not shifted_days:
            problems.append("The date the material was shifted is missing.")
        elif len(shifted_days) > 1:
            problems.append("The entries do not give the same date for the shift ({}).".format(", ".join(map(days.show, sorted(shifted_days)))))
        elif day and shifted_on < day:
            problems.append("The date of the shift ({}) is before the original delivery date ({}).".format(days.show(shifted_on), days.show(day)))
        others = [uuid for uuid, said in named.items() if uuid not in receivers and observations is not None and said["day"] == day]
        if others:
            problems.append("The entry of {} also says it received {} from house {}.".format(self.together(others), phase, name))
        return problems, day, shifted_on

    def gave_with_extra(self, giver, phase, observations):
        return any(register_rules.extra_deliveries(entry, phase) for entry in (observations or {}, self.entry_of(giver)))

    def receiver_problems(self, uuid, giver, phase, said):
        name = self.number(uuid)
        if uuid == giver:
            return ["The entry says house {} shifted the material to itself.".format(name)]
        if uuid not in self.houses:
            return ["A house that received the material is not a house of this slum in the web app's copy."]
        if said is None:
            return ["House {}'s own entry does not say yet that {} came from house {}. It is filled in when the entry is opened and "
                    "saved in the app.".format(name, phase, self.number(giver))]
        observations = self.houses[uuid]["tracking"]["observations"]
        problems = self.written_off_problems(uuid, observations)
        if observations.get(register.STATUS) == register.CANCELLED:
            problems.append("The agreement of house {} is cancelled.".format(name))
        if phase not in register.as_list(observations.get(register.GIVEN)):
            problems.append("{} is not ticked in the entry of house {}.".format(phase, name))
        if said["day"] and not register_rules.came_by_shifting(observations, phase):
            problems.append("House {}'s own {} date is not the original delivery date.".format(name, phase))
        passed_on = [other for other, theirs in self.named.get((uuid, phase), {}).items() if theirs["day"] == said["day"]]
        if passed_on or register_rules.went_by_shifting(observations, phase):
            problems.append("House {} shifted {} on to another house.".format(name, phase))
        return problems

    def challan_problems(self, challan, giver, phase, receivers, day, listing, shifted_on=None):
        """Why this challan may not be the one the shifted material came on, or may not be changed."""
        observations, own_day, problems = challan["observations"], self.day_of(challan), []
        concept, materials = register.items_concept(phase), self.materials_of(challan, phase)
        if own_day is None:
            problems.append("The challan has no delivery date.")
        elif day and not self.fits(challan, day, tolerance()):
            problems.append("The challan's date is more than {} days from the original delivery date ({}).".format(tolerance(), days.show(day)))
        if concept and not materials:
            problems.append("The challan has no materials recorded.")
        received = {item for uuid in receivers if uuid in self.houses and self.houses[uuid]["tracking"]
                    for item in register.as_list(self.houses[uuid]["tracking"]["observations"].get(concept))}
        foreign = [material for material in materials if material not in received]
        if foreign:
            problems.append("The challan has {}, which the entry of {} does not have.".format(", ".join(foreign), self.together(receivers)))
        with_extra = self.gave_with_extra(giver, phase, None)      # said already: its challans can both be right
        if not with_extra and giver in register_rules.already_served(listing, challan["ID"], phase, materials):
            problems.append("House {} is on more than one challan of {} for the same material.".format(self.number(giver), phase))
        others = register_rules.OtherChallans(self.challans, challan["ID"], phase, materials)
        for uuid in sorted(receivers, key=self.order):
            entry, doubt = self.entry_of(uuid), False
            if register_rules.has_extra(entry, phase, materials):
                doubt = register_rules.may_be_the_extra(entry, phase, materials, own_day, uuid, others)
                if not doubt:
                    continue        # its other challans are for the extra deliveries
            if uuid in others.served:
                problems.append("House {} is {}.".format(self.number(uuid), others.served[uuid]))
            if doubt:
                problems.append("House {} also has extra deliveries of {}, and the dates do not say which challan is which.".format(
                    self.number(uuid), phase))
        billed = self.bills.holding(challan, phase, self.number(giver), [self.number(uuid) for uuid in receivers if uuid in self.houses],
                                    follows=len(receivers) == 1 and shifted_bills.is_followed(shifted_on))
        if billed:
            problems.append(billed)
        return problems or self.form_problems(phase, materials, own_day, receivers, others)

    def form_problems(self, phase, materials, own_day, receivers, others):
        """What the form's own rule would say of the receiving houses on the challan as it would be after the change: the
        phone app could not save the challan then."""
        problems = []
        for uuid in sorted(receivers, key=self.order):
            reason = register_rules.household_reason((self.houses.get(uuid) or {}).get("tracking"), phase, materials, own_day,
                                                     uuid=uuid, others=others)
            if reason:
                problems.append("The form would refuse this challan after the change: house {}, {}.".format(self.number(uuid), reason.text))
        return problems

    def nothing_found(self, giver, phase, later):
        name = self.number(giver, self.name_given(giver, phase))
        text = "No challan of {} in the Material Delivery Register lists house {}".format(phase, name)
        return text + (" from before the shift; a later one is its own new material." if later else ".")

    def left_the_slum(self, giver, phase, observations):
        day, shifted_on = days.to_day(observations.get(register.PHASE_DATE[phase])), days.to_day(observations.get(register.SHIFTED_ON))
        return [self.line(challan, giver, phase, (), shifted_on, [
                    "The material went to a house outside this slum, so no house of this slum takes its place on the challan."])
                for challan in self.challans if self.phase_of(challan) == phase and giver in self.houses_on(challan)
                and self.fits(challan, day, tolerance()) and not (shifted_on and self.day_of(challan) > shifted_on)]

    def changed_back(self, challan, giver, phase, receivers):
        """The change made here for this very shift, although the challan names the giving house again; or None."""
        record, shift = self.applied.get((challan["ID"], giver, phase), (None, None))
        return record if record is not None and set(shift["receivers"]) == receivers else None

    def corrected(self, standing):
        """Challans changed here whose shift the giving house's entry no longer records, or records for other houses."""
        found, by_uuid = [], {challan["ID"]: challan for challan in self.challans}
        for (uuid, giver, phase), (record, shift) in self.applied.items():
            challan, receivers = by_uuid.get(uuid), frozenset(shift["receivers"])
            if challan is None or giver in self.houses_on(challan) or not receivers & set(self.houses_on(challan)):
                continue        # voided, undone or corrected already
            if (giver, phase, receivers) in standing:
                continue
            found.append(self.line(challan, giver, phase, receivers, days.to_day(shift.get("shifted_on")), [
                "The shift was corrected after this challan was changed: house {}'s entry no longer says that {} went to {}. "
                "If the shift was wrong, undo the earlier change.".format(self.number(giver), phase, self.together(receivers))],
                change=record))
        return found

    # .. small helpers ..

    def phase_of(self, challan):
        return challan["observations"].get(register.PHASE)

    def day_of(self, challan):
        return days.to_day(challan["observations"].get(register.DATE))

    def houses_on(self, challan):
        return register.as_list(challan["observations"].get(register.HOUSEHOLDS))

    def fits(self, challan, day, window):
        own = self.day_of(challan)
        return bool(own and day) and abs((own - day).days) <= window

    def order(self, uuid):
        return slum_view.natural(self.number(uuid)), uuid

    def name_given(self, giver, phase):
        """The giving house's number as the receiving entries wrote it, for a house the copy does not hold."""
        return next((said["number"] for said in self.named.get((giver, phase), {}).values() if said["number"]), "")

    def together(self, uuids):
        numbers = [self.number(uuid) for uuid in sorted(uuids, key=self.order)]
        return "house{} {}".format("" if len(numbers) == 1 else "s", " and ".join(numbers))

    def line(self, challan, giver, phase, receivers, shifted_on, reasons, day=None, certain=False, change=None):
        line = {
            "challan_uuid": challan["ID"] if challan else "", "challan_number": live.number(challan) if challan else "",
            "challan_day": self.day_of(challan) if challan else None, "phase": phase,
            "giver_uuid": giver, "giver_number": self.number(giver, self.name_given(giver, phase)),
            "receivers": [{"uuid": uuid, "number": self.number(uuid)} for uuid in sorted(receivers, key=self.order)],
            "shifted_on": shifted_on, "reason": " ".join(reasons), "without_doubt": certain,
            "change_set_id": change.change_set_id if change else None,
        }
        modified = live.modified(challan) if challan else ""
        line["stamp"] = hashlib.sha256(json.dumps([line, modified, day], sort_keys=True, default=str).encode("utf-8")).hexdigest()
        if challan and not reasons:
            line["shift"] = {"giver": giver, "phase": phase, "receivers": [house["uuid"] for house in line["receivers"]],
                             "day": day.isoformat(), "shifted_on": shifted_on.isoformat(),
                             "challan_day": line["challan_day"].isoformat(), "modified": modified}
        return line


def one_of(values):
    return next(iter(values)) if len(values) == 1 else None


class Bills(object):
    """The bills of one slum, old screen and new. A bill counts until it is cancelled: drafts and trial bills too.
    A bill of the giving house does not stop a shift that bills follow (invoices.shifted_bills)."""

    def __init__(self, slum):
        lines = InvoiceLine.objects.filter(slum=slum).exclude(invoice__status="cancelled").exclude(challan_uuid="")
        self.by_challan = {line.challan_uuid: line.invoice for line in lines.select_related("invoice__vendor")}
        # a house on a trial bill is not is_active, and counts here
        houses = InvoiceHouse.objects.filter(slum=slum).exclude(line__invoice__status="cancelled")
        self.houses = [(house.household_key, house.phase, house.line.challan_uuid, house.line.invoice, house_key(house.shifted_from or ""))
                       for house in houses.select_related("line__invoice__vendor")]
        # old-screen bills that have a copy, which changes them too: {old bill: {(house, phase, the house it came from)}}
        self.copies = {old: set() for old in Invoice.objects.filter(source="copied", is_practice=False, old_invoice__isnull=False).exclude(
            status="cancelled").filter(old_invoice__invoiceitems__slum=slum).values_list("old_invoice_id", flat=True)}
        for key, its_phase, _, invoice, came_from in self.houses:
            if invoice.old_invoice_id in self.copies:
                self.copies[invoice.old_invoice_id].add((key, its_phase, came_from))
        self.old = [(item.phase, {household_key(number) for number in household_list(item.household_numbers)},
                     {system_checks.same_paper_key(part) for part in re.split(r"[,;/&]|\s+", item.invoice.challan_number or "")} - {None},
                     item.invoice) for item in InvoiceItems.objects.filter(slum=slum).select_related("invoice__vendor")]

    def holding(self, challan, phase, giver, receivers, follows=False):
        """What to say about the bill that holds this challan or this material of one of the houses, or ""."""
        code, came_from = PHASE_CODES[phase], house_key(giver)
        invoice = self.by_challan.get(challan["ID"])
        if invoice and not follows:
            return "Bill {} ({}) holds this challan.".format(invoice.bill_number, invoice.vendor)
        for number in [giver] + receivers:
            for key, its_phase, challan_uuid, invoice, source in self.houses:
                if follows and (number == giver or source == came_from):
                    continue
                # the giving house's bill for another challan is for other material: it may have started again
                if key == house_key(number) and its_phase == code and challan_uuid in ("", challan["ID"]):
                    return "Bill {} ({}) holds {} of house {}.".format(invoice.bill_number, invoice.vendor, phase, number)
            for its_phase, keys, challans, invoice in self.old:
                if follows and its_phase and invoice.pk in self.copies and (
                        number == giver or (house_key(number), code, came_from) in self.copies[invoice.pk]):
                    continue
                if its_phase in (OLD_PHASE_CODES[code], None, "") and household_key(number) in keys:
                    return "Bill {} ({}) of the old screen lists house {} {}.".format(
                        invoice.invoice_number, invoice.vendor.name, number, "for this phase" if its_phase else "without a phase")
        paper = system_checks.same_paper_key(live.number(challan))
        for its_phase, keys, challans, invoice in self.old:
            if follows and its_phase and invoice.pk in self.copies:
                continue
            if paper is not None and paper in challans and its_phase in (OLD_PHASE_CODES[code], None, ""):
                return "Bill {} ({}) of the old screen names this challan.".format(invoice.invoice_number, invoice.vendor.name)
        return ""


# -- the stored list ------------------------------------------------------------------

def slums_to_read(slum_ids=None):
    """Slums with a shift on a tracking entry, with a stored line, or with a challan changed here."""
    shifts = Answer.objects.filter(record__kind="program_encounter", record__encounter_type=register.TRACKING, record__is_voided=False)
    found = set(shifts.filter(Q(question__name=register.SHIFTED) & ~Q(value_text="") | Q(
        question__name=register.IS_SHIFTED, value_text__in=(register.WITHIN_SLUM, register.OUTSIDE_SLUM))).values_list("record__slum_id", flat=True))
    found |= set(ShiftedChallan.objects.values_list("slum_id", flat=True))
    found |= set(RecordChange.objects.filter(change_set__reason_category=CATEGORY).values_list("slum_id", flat=True))
    found.discard(None)
    if slum_ids is not None:
        found &= set(slum_ids)
    return Slum.objects.filter(pk__in=found).order_by("name", "pk")


def refresh_slum(slum):
    """Make this slum's lines again. The same copy gives the same lines, however often it is run."""
    with transaction.atomic():
        Slum.objects.select_for_update().filter(pk=slum.pk).values_list("pk", flat=True).first()      # one at a time
        lines = propose(slum)
        ShiftedChallan.objects.filter(slum=slum).delete()
        now = timezone.now()
        ShiftedChallan.objects.bulk_create([
            ShiftedChallan(slum=slum, listed_on=now, **{key: value for key, value in line.items() if key != "shift"}) for line in lines])
    return lines


def refresh(slum_ids=None):
    """Every slum's lines again; a slum that fails keeps its old lines and is reported. Returns how many can be changed."""
    ready = 0
    for slum in slums_to_read(slum_ids):
        with reporting.record(slum=slum.name):
            try:
                ready += sum(1 for line in refresh_slum(slum) if not line["reason"])
            except Exception as exc:  # noqa: BLE001 - reported on the run; the next slum goes on
                logger.exception("Shifted houses of slum %s not listed", slum.pk)
                reporting.fail(exc)
    return ready


# -- changing one challan ------------------------------------------------------------

def words(line):
    """"House 43 changed to 161: Phase 1 material shifted on 26-12-2026", for the comment and the change log."""
    return "House {} changed to {}: {} material shifted on {}".format(
        line["giver_number"], " and ".join(house["number"] for house in line["receivers"]), line["phase"], days.show(line["shifted_on"]))


def apply(user, slum, stamp, api=None):
    """Change the challan of the line the user saw. {"state", "state_label", "message", "url"}; Refused = nothing sent."""
    if not permissions.can_save(user) or not permissions.slum_allowed(user, slum):
        raise safe_write.Refused(permissions.READ_ONLY)
    line = next((line for line in propose(slum) if line["stamp"] == stamp), None)
    if line is None:
        refresh_slum(slum)
        raise safe_write.Refused(CHANGED_SINCE, redo=True)
    if line["reason"]:
        raise safe_write.Refused(line["reason"])
    receivers = line["shift"]["receivers"]
    item = {"uuid": line["challan_uuid"], "shift": line["shift"],
            "wanted": {"remove": [line["giver_uuid"]], "add": receivers, "comment_add": words(line)}}
    api = api or safe_write.default_api()
    reviewed = safe_write.preview(user, slum, "challan", [item], api=api)
    record = reviewed["records"][0]
    warnings = [warning["text"] for warning in record["warnings"]]      # the form's own checks: none is accepted here
    if record["errors"]:
        catch_up(user, line, api)
        return outcome(NOT_APPLIED, "Not changed", "{} Nothing was sent. The web app's copy is being brought up to date; look at the "
                       "list again in a few minutes.".format(" ".join(record["errors"])))
    if warnings:
        return outcome(NOT_APPLIED, "Not changed", "{} Nothing was sent. Open the slum and change the challan there, where the "
                       "warning can be read and ticked.".format(" ".join(warnings)))
    if not reviewed["token"]:
        return outcome("unchanged", "Nothing to change", "The challan already names {}.".format(
            " and ".join(house["number"] for house in line["receivers"])))
    change_set = safe_write.confirm(user, reviewed["token"], [], CATEGORY, words(line), api=api)
    saved = change_set.records.get()
    if saved.status != "dry_run":
        refresh_slum(slum)
    if saved.status == "verified":
        bills_follow(slum)
    return outcome(saved.status, saved.get_status_display(), saved.error, reverse("sanitation_desk:change_detail", args=[change_set.pk]))


def bills_follow(slum):
    """The bills name the new house at once. The challan is saved already: a failure here waits for the nightly run."""
    try:
        shifted_bills.follow(slum)
    except Exception:  # noqa: BLE001
        logger.exception("Bills of slum %s not changed after a challan; the nightly run does it", slum.pk)


def outcome(state, label, message, url=""):
    return {"state": state, "state_label": label, "message": message, "url": url}


def catch_up(user, line, api):
    """AVNI holds something else than the copy: read the challan again now and queue the houses, so the list follows."""
    try:
        copy_sync.store("subject", [live.challan(line["challan_uuid"], api)], api)
        refresh_slum(Slum.objects.get(pk=Record.objects.filter(external_id=line["challan_uuid"]).values_list("slum_id", flat=True).first()))
        queue.enqueue(entries.SYNC_JOB, {"subject_ids": [line["giver_uuid"]] + line["shift"]["receivers"]}, user,
                      dedupe_key="sanitation-desk-households")
    except Exception:  # noqa: BLE001 - nothing was written to AVNI; the nightly sync brings the copy up to date
        logger.exception("Shifted houses: the copy of challan %s was not brought up to date", line["challan_uuid"])


def live_problems(shift, fetched, cache, api):
    """What AVNI's own records say against this shift, called with every plan: at the review and right before the write.

    `cache` holds the receiving houses' newest tracking entries, as challan_io has just read them.
    """
    if instant(live.modified(fetched)) != instant(shift["modified"]):
        return ["This challan was changed in AVNI after the list was made ({} at {}).".format(
            live.modified_by(fetched) or "someone", live.modified(fetched))]
    observations, phase, giver = fetched.get("observations") or {}, shift["phase"], shift["giver"]
    if observations.get(register.PHASE) != phase or days.iso(observations.get(register.DATE)) != shift["challan_day"] \
            or giver not in register.as_list(observations.get(register.HOUSEHOLDS)):
        return ["The challan in AVNI is not as the list has it."]
    problems = other_challans(shift, fetched, cache.get("challans") or ())
    concept = register.items_concept(phase)
    materials = register.as_list(observations.get(concept)) if concept else []
    others = register_rules.OtherChallans(cache.get("challans") or (), fetched.get("ID"), phase, materials)
    for uuid in shift["receivers"]:
        entry = ((cache.get("tracking") or {}).get(uuid) or {}).get("observations") or {}
        source = shift_sources(entry.get(register.SHIFTED)).get(PHASE_CODES[phase]) or {"day": None, "houses": []}
        said = [house for house in source["houses"] if house["uuid"] == giver and house["shifted_on"] in (None, days.to_day(shift["shifted_on"]))]
        if not said or days.iso(source["day"]) != shift["day"] or not register_rules.came_by_shifting(entry, phase) \
                or register.CANCELLED == entry.get(register.STATUS) or entry.get(register.WRITE_OFF) == "Yes" or register_rules.went_by_shifting(entry, phase):
            problems.append("The entry of a receiving house changed in AVNI: it no longer records this shift.")
        if register_rules.may_be_the_extra(entry, phase, materials, observations.get(register.DATE), uuid, others):
            problems.append("The entry of a receiving house in AVNI has extra deliveries of {} too, and the dates do not say which "
                            "challan is which.".format(phase))
    givers = cache.setdefault("giving", {})
    if giver not in givers:
        household = live.household(giver, api)
        givers[giver] = [] if household.get("Voided") else live.tracking_entries(household, api)
    if not any(records_shift(entry.get("observations") or {}, shift) for entry in givers[giver]):
        problems.append("The entry of the giving house changed in AVNI: it no longer records this shift.")
    if any(register_rules.extra_deliveries(entry.get("observations") or {}, phase) for entry in givers[giver]):
        problems.append("The entry of the giving house in AVNI has extra deliveries of {} too.".format(phase))
    return problems


def other_challans(shift, fetched, challans):
    """The giving house on another live challan the shifted material may have come on, as the list judges it from the copy."""
    phase, giver, day, shifted_on = shift["phase"], shift["giver"], days.to_day(shift["day"]), days.to_day(shift["shifted_on"])

    def may_be_it(challan):
        own = days.to_day((challan.get("observations") or {}).get(register.DATE))
        return own is None or own <= shifted_on and abs((own - day).days) <= register.WINDOW_DAYS
    concept = register.items_concept(phase)
    materials = register.as_list((fetched.get("observations") or {}).get(concept)) if concept else []
    served = register_rules.already_served([challan for challan in challans if may_be_it(challan)], fetched.get("ID"), phase, materials)
    return ["The giving house is {} too, in AVNI.".format(served[giver])] if giver in served else []


def records_shift(observations, shift):
    phase, on = shift["phase"], days.iso(observations.get(register.SHIFTED_ON))
    return (observations.get(register.IS_SHIFTED) == register.WITHIN_SLUM and observations.get(register.WRITE_OFF) != "Yes" and phase in register.as_list(observations.get(register.GIVEN))
            and set(register.as_list(observations.get(register.SHIFTED_TO[phase]))) == set(shift["receivers"])
            and on in (None, shift["shifted_on"]))


def instant(stamp):
    """AVNI's stamp as a moment: the copy keeps it in another spelling."""
    try:
        return parser.isoparse(stamp)
    except (TypeError, ValueError):
        return stamp or None


# -- after a sync -------------------------------------------------------------------

def after_sync(from_date=None):
    """The step after the nightly sync: the list, and the automatic changes when they are switched on."""
    ready = refresh()
    counts = {"can_be_changed": ready}
    if getattr(settings, "SHIFTED_CHALLANS_AUTOMATIC", False) is True and safe_write.writes_enabled():
        counts.update(apply_certain(service_user(), most=CHANGES_A_NIGHT))
    reporting.note(**counts)
    return ready


def service_user():
    name = getattr(settings, "SHIFTED_CHALLANS_USER", "") or ""
    return get_user_model().objects.filter(username=name, is_active=True).first() if name else None


def problem(text):
    """Said in the log, and on the step of the nightly run, which then is not a success in the mail."""
    logger.error("Shifted houses: %s", text)
    reporting.fail(text)


def apply_certain(user, slum_ids=None, api=None, tell=None, most=None):
    """Change every stored line without any doubt, one at a time, as `user`; at most `most` changes. {result: how many}."""
    if user is None or not permissions.can_save(user):
        problem("no challan was changed, SHIFTED_CHALLANS_USER does not name a user who may save from the desk")
        return {"no_user": 1}
    notice = rule_history.notice(register.FORM_UUID)
    if notice:
        problem("no challan was changed. " + notice)
        return {"rules_changed": 1}
    api, counts, changed, wrong, causes = api or safe_write.default_api(), defaultdict(int), 0, 0, []
    rows = ShiftedChallan.objects.filter(without_doubt=True, reason="").select_related("slum")
    if slum_ids is not None:
        rows = rows.filter(slum_id__in=slum_ids)
    rows = list(rows)
    for index, row in enumerate(rows):
        if changed == most:
            counts["left_for_the_next_night"] = len(rows) - index
            break
        if not permissions.slum_allowed(user, row.slum):
            counts["not_allowed"] += 1
            continue
        try:
            with reporting.record(slum=row.slum.name, key=row.challan_uuid):
                result = apply_reported(user, row, api)
        except (budget.Busy, AvniError, requests.exceptions.RequestException, OSError) as exc:
            counts["stopped"] += 1
            problem("stopped, AVNI did not answer ({})".format(type(exc).__name__))
            break
        counts[result["state"]] += 1
        changed += result["state"] in safe_write.WRITTEN
        went_wrong = result["state"] in NOT_SAVED + ("error",)
        wrong = wrong + 1 if went_wrong else 0
        if went_wrong:
            causes.append("unexpected error ({})".format(result["message"]) if result["state"] == "error" else result["state_label"])
        if tell:
            tell(row, result)
        if wrong == ERRORS_IN_A_ROW:
            counts["stopped"] += 1
            problem("stopped after {} errors in a row: {}".format(wrong, "; ".join(sorted(set(causes)))))
            break
    if causes and not counts.get("stopped"):        # the mail shows the step's own error, not those of its records
        problem("{} not saved or not confirmed: {}".format(len(causes), "; ".join(sorted(set(causes)))))
    if counts.get("not_allowed"):
        problem("{} not changed, the user in SHIFTED_CHALLANS_USER may not work in their slums".format(counts["not_allowed"]))
    return dict(counts)


def apply_reported(user, row, api):
    """One line for the automatic run: whatever goes wrong with it is counted there and does not stop the others. Only
    the kind of an unexpected error is told: its text may hold what an entry holds."""
    try:
        result = apply(user, row.slum, row.stamp, api=api)
    except safe_write.Refused as exc:
        result = outcome(NOT_APPLIED, "Not changed", str(exc))
    except (budget.Busy, AvniError, requests.exceptions.RequestException, OSError) as exc:
        reporting.fail("AVNI did not answer ({})".format(type(exc).__name__))
        raise
    except Exception as exc:  # noqa: BLE001 - one line's failure must not stop the others
        logger.error("Shifted houses: a line of slum %s stopped with an unexpected error (%s)", row.slum_id, type(exc).__name__)
        reporting.fail("unexpected error ({})".format(type(exc).__name__))
        return outcome("error", "Unexpected error", type(exc).__name__)
    if result["state"] in NOT_SAVED:
        reporting.fail(result["state_label"])
    elif result["state"] not in safe_write.SAVED:
        reporting.skip_record(slum=row.slum.name, reason=result["state_label"])
    return result
