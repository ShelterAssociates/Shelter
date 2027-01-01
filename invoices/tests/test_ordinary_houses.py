"""A house without a shift, extra material, a write-off or a second agreement is billed exactly as before those were added.

Random slums with everything that is ordinary: half-typed entries, dates cleared after the bill, equal counts, a house on two
challans, double entries, old forms, several open drafts, paid, cancelled and copied bills, challans that get other houses. After
every step the lists and drafts of both vendors must be the same as with the plain old rule (a house's material is held by a bill
row of the same house, material and phase, nothing else), and nothing may ask a question (A35).

ORDINARY_STORIES=0-300 runs more. ORDINARY_OUT=file writes what each step gave: the same file from the code before the branch
must be equal (see docs/invoices.md)."""

import json
import os
import random
from unittest import mock

from django.db import transaction

from invoices import bills, compose
from invoices.models import BOTH, Invoice, InvoiceHouse, InvoiceLine, house_key
from invoices.tests.avni_support import DAY
from invoices.tests.support import add_rate
from invoices.tests.test_checks import CheckCase
from invoices.tests.test_switch import set_switch
from mastersheet.models import ToiletConstruction
from survey.models import Answer, Record
from verification.services import facts

KRUPA, NAVKAR, LAST = "Shree Sai Krupa Enterprises", "Navkar hardware", DAY(2026, 12, 31)
COUNTS = (650, 650, 650, 230, 230, 100, 0, None)
KITS = ("Type A - 3 walls and 1 door wall", "Type B - 2 walls and 1 door wall", "Other", "Other", None)
DATES = {"p1": "Phase 1 delivery date (latest)", "p2": "Phase 2 delivery date (latest)"}


class Slum:
    def __init__(self, case, seed):
        self.case, self.random, self.seed, self.bill_count, self.log, self.papers = case, random.Random(seed), seed, 0, [], {}
        self.houses = {"or-{}".format(number): str(number) for number in range(10, 10 + self.random.randint(5, 9))}
        for uuid, number in self.houses.items():
            case.household(uuid, number)
            self.entry(uuid)
        for number in range(self.random.randint(3, 6)):
            self.paper("orc-{}".format(number), self.random.choice(("Phase 1", "Phase 1", "Phase 2")))

    def day(self):
        return DAY(2026, 12, self.random.randint(1, 14))

    def entry(self, uuid, again=""):
        case, pick = self.case, self.random.choice
        if pick(range(8)) == 0:
            return case.daily(uuid, {"bricks": pick((KRUPA, NAVKAR)), "pan": NAVKAR}, when=self.day(), p1_day=self.day()) if not again else None
        when = self.day()
        entry = case.tracking(uuid, when=when, kit=pick(KITS), bricks=pick(COUNTS), cement=pick((4, 4, 3, None)), uuid="tr-" + uuid + again,
                              p1_vendors=pick(((KRUPA,), (KRUPA,), (NAVKAR,), (KRUPA, NAVKAR), ("Nobody knows",), ())), p2_vendors=pick(((NAVKAR,), (KRUPA,), ())),
                              p1_day=pick((when, when, when, self.day(), None)), p2_day=pick((when, self.day(), None)),
                              sponsor=pick(("HDFCLife",) * 6 + ("",)))
        if pick(range(6)) == 0:
            case.answer(entry, facts.SHIFTED, coded="No")
        if pick(range(12)) == 0 and not again:       # cancelled, and then another entry: that is a second agreement
            case.answer(entry, facts.CANCELLED_DATE, day=self.day())
        return entry

    def paper(self, uuid, phase):
        houses, days = self.random.sample(sorted(self.houses), self.random.randint(1, 4)), []
        for house in houses:
            days += [moment.date() for moment in Answer.objects.filter(
                record__subject_external_id=house, question__name=phase + " delivery date (latest)").values_list("value_date", flat=True)]
        self.papers[uuid] = self.case.challan(uuid, "C" + uuid[4:], houses, phase=phase, day=self.random.choice(days or [self.day()]))

    # .. what happens ..

    def step(self):
        what = self.random.choice(("bill", "bill", "bill", "clear", "clear", "count", "date", "houses", "again", "toilet row", "after"))
        getattr(self, "do_" + what.replace(" ", "_"))()
        self.log.append(what)

    def do_bill(self):
        case, vendor = self.case, self.random.choice((self.case.vendor, self.case.navkar))
        uuids = [uuid for uuid in sorted(self.papers) if self.random.random() < .6]
        if not uuids:
            return
        self.bill_count += 1
        form = case.form(vendor=vendor, groups=[{"challan": uuid} for uuid in uuids], bill_number="O/{}".format(self.bill_count), bill_date="2026-12-31")
        try:
            form["bill_total"] = str(bills.build(form, case.who, None, today=LAST)["figures"].system_total)
            with transaction.atomic():
                bills.save(form, case.who, None, finish=self.random.random() < .5, today=LAST)
        except bills.Refused:
            pass

    def do_after(self):
        """A bill is paid, cancelled, or one of the old screen."""
        saved = Invoice.objects.filter(bill_number__startswith="O/", source="page").exclude(status="cancelled").order_by("id").last()
        if saved is None:
            return
        how = self.random.choice(("paid", "cancelled", "copied"))
        if how == "copied":
            Invoice.objects.filter(pk=saved.pk).update(source="copied", status="entered")
            InvoiceLine.objects.filter(invoice=saved).update(source="copied", challan_uuid="", challan_date=None)
        elif how == "cancelled" and saved.status == "entered":
            bills.cancel(saved, self.case.who, "Entered by mistake")
        elif saved.status == "entered":
            bills.mark_paid(saved, self.case.who)

    def answers(self):
        return Answer.objects.filter(record__subject_external_id=self.random.choice(sorted(self.houses)), record__kind="program_encounter")

    def do_clear(self):
        self.answers().filter(question__name=DATES[self.random.choice(("p1", "p1", "p2"))]).delete()

    def do_count(self):
        self.answers().filter(question__name="Number of bricks given").update(value_number=self.random.choice((650, 230, 90)))

    def do_date(self):
        found = self.answers().filter(question__name=DATES["p1"]).first()
        if found:
            found.value_date += self.random.choice((-1, 1)) * (LAST - DAY(2026, 12, 29))
            found.save()

    def do_houses(self):
        """A challan gets one more house, or a house that keeps its material is taken off."""
        uuid = self.random.choice(sorted(self.papers))
        named = Answer.objects.filter(record=self.papers[uuid], question__name="Households served")
        dated = Answer.objects.filter(question__name__in=DATES.values(), record__subject_external_id__in=named.values_list("value_text", flat=True))
        gone = dated.values_list("record__subject_external_id", flat=True).order_by("id").first()
        if self.random.random() < .5 and named.count() > 1 and gone:
            named.filter(value_text=gone).delete()
            self.case.paper("challan_house", uuid, gone, status="withdrawn")
        else:
            self.case.answer(self.papers[uuid], "Households served", text=self.random.choice(sorted(self.houses)))

    def do_again(self):
        """A second entry of the same agreement, saved by mistake."""
        house = self.random.choice(sorted(self.houses))
        if not Answer.objects.filter(record__subject_external_id=house, question__name=facts.CANCELLED_DATE).exists():
            self.entry(house, "-again-{}".format(len(self.log)))

    def do_toilet_row(self):
        number = self.random.choice(sorted(self.houses.values()))
        if not ToiletConstruction.objects.filter(household_number=number).exists():
            self.case.toilet_row(number, phase_one_material_date=self.day(), status=self.random.choice(("1", "4", "6")))

    # .. what the pages show ..

    def seen(self):
        case, found = self.case, []
        for vendor in (case.vendor, case.navkar):
            for group in compose.ready(case.city, vendor, LAST):
                found.append(["ready", vendor.name, group["challan"]["number"], group["state"], group["houses_to_bill"], group["house_numbers"],
                              sorted(group["waiting"]), lines_of(group["lines"])])
            invoices = [None] + list(Invoice.objects.filter(vendor=vendor, source="page", status__in=("draft", "entered")).order_by("id"))
            for invoice in invoices:
                chosen = sorted(self.papers) if invoice is None else sorted({line.challan_uuid for line in invoice.lines.all()})
                if not chosen:
                    continue
                form = case.form(vendor=vendor, groups=[{"challan": uuid} for uuid in chosen], bill_number="new", bill_date="2026-12-31")
                draft = bills.build(form, case.who, invoice, today=LAST)
                found.append(["draft", vendor.name, invoice.bill_number if invoice else "", lines_of(draft["lines"]), str(draft["figures"].system_total),
                              sorted([remark.code, remark.kind, remark.text] for remark in draft["remarks"] if remark.code != "A36")])
        return found


def lines_of(lines):
    return [[line["material"].name, (line["challan"] or {}).get("number"), [[house["number"], str(house["quantity"]), house["shifted_from"]]
                                                                           for house in line["houses"]]] for line in lines]


def old_rule(self, group, entry, material, vendor, invoice=None, practice=None, slum_ids=None):
    """What held a house's material before: a bill row of the same house, material and phase."""
    from invoices import holding

    key = (group["slum_id"], house_key(entry["facts"]["number"]), material.id, group["phase"])
    held = self.billed(slum_ids or {group["slum_id"]}, invoice, practice)
    return holding.Hold(holding.HELD, "House {} is already billed for {} on bill {} ({})".format(
        entry["facts"]["number"], material.name, *held[key]), "") if key in held else None


class OrdinaryHouseTests(CheckCase):
    def setUp(self):
        super().setUp()
        self.who = self.accounts_user()
        set_switch(BOTH)
        for material in (self.bricks, self.cement):
            add_rate(self.navkar, material, "9", "0", DAY(2026, 11, 1), self.admin)
        patches = [mock.patch("invoices.sources.paper_state", return_value="verified")]
        if hasattr(compose.Picture, "hold_of"):
            patches.append(mock.patch("mastersheet.sheet.not_given.for_slums", return_value=[]))        # A34 is a list of its own
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        Record.objects.filter(subject_type="Material Delivery Register").update(is_voided=True)

    def test_they_are_billed_as_before(self):
        seeds = [seed for part in os.environ.get("ORDINARY_STORIES", "0-12,502-503").split(",") for seed in range(*map(int, part.split("-")))]
        out, new, different = [], hasattr(compose.Picture, "hold_of"), []
        for seed in seeds:
            point = transaction.savepoint()
            slum = Slum(self, seed)
            for turn in range(slum.random.randint(4, 9)):
                slum.step()
                now = slum.seen()
                out.append([seed, turn, now])
                if new:
                    with mock.patch("invoices.compose.Picture.hold_of", old_rule):
                        before = slum.seen()
                    if now != before or any("A35" == remark[0] for row in now if row[0] == "draft" for remark in row[5]):
                        different.append((seed, slum.log, [pair for pair in zip(now, before) if pair[0] != pair[1]][:2]))
            transaction.savepoint_rollback(point)
        if os.environ.get("ORDINARY_OUT"):
            with open(os.environ["ORDINARY_OUT"], "w") as written:
                written.write("\n".join(json.dumps(row, sort_keys=True) for row in out))
        self.assertEqual(different, [], different[:1])
        self.assertTrue(any(row[0] == "draft" and row[3] for step in out for row in step[2]), "nothing was billed at all")
