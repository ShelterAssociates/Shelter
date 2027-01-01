"""Random stories of shifted and extra material against a model of the truth: who brought what, once.

Every story gives, shifts, corrects and bills in a random order with the real sync, bills and checks. At the end the
challans are put right, every text of a waiting challan is followed, and then each vendor must be paid exactly what it
brought: never more at any moment, and nothing unpaid. MONEY_STORIES=0-600 runs more of them; the seed is in the failure."""

import collections
import datetime
import json
import os
import random
import re
from unittest import mock

from django.db import transaction

from invoices import bills, compose
from invoices.models import BOTH, TRIAL, AvniCount, AvniVendorName, Invoice, InvoiceHouse, InvoiceLine, VendorRate
from invoices.tests.avni_support import DAY
from invoices.tests.support import NOW, add_rate, make_material, make_slum, make_vendor
from invoices.tests.test_checks import CheckCase
from invoices.tests.test_extra_material_bills import KRUPA, NAVKAR, ExtraCase
from invoices.tests.test_switch import set_switch
from mastersheet.models import ToiletConstruction
from survey.models import Answer, Record
from verification.models import Item
from verification.services import facts

OMKAR, LAST = "Omkar", DAY(2026, 12, 31)
QUESTIONS = {"bricks": "Number of bricks given", "cement": "Number of cement bags given", "tiles": "Number of tile boxes given"}
ITEMS = {"p1": ("bricks", "cement"), "p2": ("tiles",)}
NAMES = {"p1": "Phase 1", "p2": "Phase 2"}
KINDS = ("plain", "one", "one", "one", "split", "chain", "undone", "again", "outside", "two", "two", "two_chain", "two_split", "removed")
MORE = ("agreed_again", "agreed_again", "agreed_again", "agreed_twice", "agreed_shift", "agreed_shift", "pair")
BILL = re.compile(r"bill (F/\d+) \(")


def days(count):
    return datetime.timedelta(days=count)


class Delivery:
    """What one vendor brought to one house on one day, on one challan. pieces: where it is now."""

    def __init__(self, number, vendor, counts, day, house, extra=False, on=None):
        self.number, self.vendor, self.counts, self.day, self.house, self.extra = number, vendor, dict(counts), day, house, extra
        self.on, self.uuid = on or day, "fz-{}".format(number)
        self.accepted = {item: {count} for item, count in counts.items()}      # a count corrected after the bill: either is right
        self.pieces = [(house, dict(counts))]
        self.paper_day, self.paper_houses, self.on_paper = day, [house], True
        self.old_vendor, self.shown, self.came = None, True, True


class House:
    def __init__(self, number):
        self.number, self.uuid = number, "hh-" + number
        self.cancelled, self.gave, self.sources, self.extras, self.again = False, None, [], [], None
        self.no_entry, self.wrong_by = False, 0
        self.agreed, self.undated, self.before = DAY(2026, 11, 20), False, []       # before: the agreements that were written off


class Story:
    def __init__(self, case, seed, kinds):
        self.case, self.random, self.seed = case, random.Random(seed), seed
        self.phase = "p2" if self.random.random() < .3 else "p1"
        self.houses, self.deliveries, self.log, self.used, self.bill_count = collections.OrderedDict(), [], [], set(), 0
        self.kind, self.pair, self.once_on = self.random.choice(kinds), (), collections.defaultdict(set)

    def chance(self, share):
        return self.random.random() < share

    # .. what happens ..

    def house(self, number):
        house = self.houses[number] = House(number)
        self.case.household(house.uuid, number)
        self.case.paper("agreement", house.uuid, house.uuid, number=number)
        return house

    def count(self, low, high):
        while True:
            count = self.random.randint(low, high)
            if count not in self.used:
                self.used.add(count)
                return count

    def bring(self, house, vendor, day, extra=False, on=None, low=20, high=300):
        items = ITEMS[self.phase]
        counts = {items[0]: self.count(low, high)}
        if len(items) > 1 and self.chance(.3):
            counts[items[1]] = self.count(301, 400)
        delivery = Delivery(len(self.deliveries), vendor, counts, day, house.number, extra, on)
        self.deliveries.append(delivery)
        self.log.append("{}: {}{} of {} on {}".format(house.number, "extra " if extra else "", counts, vendor, day))
        return delivery

    def held_by(self, house):
        return [(delivery, piece) for delivery in self.deliveries if not delivery.extra and delivery is not house.again
                and not any(delivery in ended["came"] for ended in house.before)
                for number, piece in delivery.pieces if number == house.number]

    def shift(self, giver, receivers, day, cancel):
        held = self.held_by(giver)
        giver.gave, giver.cancelled = {"to": receivers, "day": day, "held": [(delivery, dict(piece)) for delivery, piece in held]}, cancel
        paper = self.random.choice(("right", "right", "right", "giver", "both"))
        for delivery, piece in held:
            delivery.pieces.remove((giver.number, piece))
            shares = [piece] if len(receivers) == 1 else [{item: count // 3 for item, count in piece.items()}]
            if len(receivers) > 1:
                shares.append({item: count - shares[0][item] for item, count in piece.items()})
            delivery.pieces += [(house.number, share) for house, share in zip(receivers, shares)]
            if paper != "giver":
                delivery.paper_houses = ([giver.number] if paper == "both" else []) + [number for number, piece in delivery.pieces]
        for house in receivers:
            house.sources.append((giver, day))
        self.log.append("{} -> {} on {}, cancelled {}, challan {}".format(giver.number, [h.number for h in receivers], day, cancel, paper))

    # .. the AVNI copy ..

    def render(self):
        case = self.case
        ToiletConstruction.objects.filter(household_number__in=list(self.houses)).delete()
        entries = Record.objects.filter(external_id__startswith="tr-fz-")
        Answer.objects.filter(record__in=entries).delete()
        entries.delete()
        for house in self.houses.values():
            for place, ended in enumerate(house.before):
                self.entry(house, "tr-fz-{}-{}".format(house.number, place), [(one, one.counts) for one in ended["came"]], ended["agreed"], ended=ended)
            if not house.no_entry:
                self.entry(house, "tr-fz-{}-{}".format(house.number, len(house.before)), house.gave["held"] if house.gave else self.held_by(house),
                           house.agreed if house.before else DAY(2026, 12, 6))
            if house.again:
                self.entry(house, "tr-fz-again-" + house.number, [(house.again, house.again.counts)], house.again.day, again=True)
        papers = Record.objects.filter(external_id__startswith="fz-")
        Answer.objects.filter(record__in=papers).delete()
        papers.delete()
        self.other_slum()
        for delivery in self.deliveries:
            if delivery.on_paper and delivery.paper_houses and self.pair in ((), ("here",), ("here", "there")):
                case.challan(delivery.uuid, "C{}".format(delivery.number + 1), ["hh-" + number for number in delivery.paper_houses],
                             phase=NAMES[self.phase], day=delivery.paper_day)
                self.checked_at_night(delivery)

    def checked_at_night(self, delivery):
        """What data verification keeps: the houses this challan named before and names no more."""
        now, once = set(delivery.paper_houses), self.once_on[delivery.uuid]
        lines = Item.objects.filter(kind="challan_house", record_uuid=delivery.uuid)
        lines.filter(household_uuid__in=["hh-" + number for number in now]).delete()
        for number in once - now:
            if not lines.filter(household_uuid="hh-" + number).exists():
                self.case.paper("challan_house", delivery.uuid, "hh-" + number, status="withdrawn", number=number)
        once |= now

    def other_slum(self):
        """House 9 of another slum, which got house 43's material, has its own entry and a challan with the same number."""
        case, first = self.case, self.deliveries[0]
        if self.pair:
            entry = case.record("program_encounter", "tr-fz-there", subject="hh-9", encounter_type="Toilet Material & Construction Tracking",
                                when=first.day, slum=case.other)
            for question, value in ([("Type of material support provided", {"coded": "Other"}), ("Select Sponsor Details", {"coded": "HDFCLife"}),
                                     ("Date of agreement", {"day": DAY(2026, 11, 20)}), (NAMES[self.phase] + " vendors", {"coded": first.vendor}),
                                     (NAMES[self.phase] + " delivery date (latest)", {"day": first.day})]
                                    + [(QUESTIONS[item], {"number": count}) for item, count in first.counts.items()]):
                case.answer(entry, question, **value)
        if "there" in self.pair:
            case.challan("fz-there", "C1", ["hh-9"], phase=NAMES[self.phase], day=first.paper_day, slum=case.other)

    def entry(self, house, uuid, held, when, again=False, ended=None):
        case, phase = self.case, NAMES[self.phase]
        entry = case.record("program_encounter", uuid, subject=house.uuid, encounter_type="Toilet Material & Construction Tracking", when=when)
        case.answer(entry, "Type of material support provided", coded="Other")
        case.answer(entry, "Select Sponsor Details", coded="HDFCLife")
        if not house.undated or ended:
            case.answer(entry, "Date of agreement", day=ended["agreed"] if ended else house.agreed)
        totals = collections.Counter()
        for delivery, piece in held:
            totals.update(piece)
        for item, count in totals.items():
            case.answer(entry, QUESTIONS[item], number=count + (0 if again or ended else house.wrong_by))
        for vendor in sorted({delivery.vendor for delivery, piece in held}):
            case.answer(entry, phase + " vendors", coded=vendor)
        day = max((delivery.day for delivery, piece in held), default=None)
        if day:
            case.answer(entry, phase + " delivery date (latest)", day=day)
        if ended:
            self.extras_on(entry, ended["extras"])
            case.answer(entry, "Date on which agreement is cancelled", day=ended["on"])
            for question, value in ((facts.WRITE_OFF, "Yes"), (facts.SHIFTED, "No"), ("Construction status", "Agreement cancelled")):
                case.answer(entry, question, coded=value)
        elif not again:
            self.moves(house, entry, day)
        case.synced(entry)

    def moves(self, house, entry, day):
        case, phase = self.case, NAMES[self.phase]
        if house.sources:
            case.answer(entry, "Shifted material (locked)", text=json.dumps({"v": 1, "ph": {phase: {
                "d": day.isoformat() if day else None, "src": [{"u": giver.uuid, "n": giver.number, "sd": on.isoformat()} for giver, on in house.sources]}}}))
        self.extras_on(entry, house.extras)
        if house.gave:
            case.answer(entry, "Is the material is shifted ?", coded="Yes, Within the Slum" if house.gave["to"] else "Yes, Outside the Slum")
            case.answer(entry, "Date material shifted", day=house.gave["day"])
            for receiver in house.gave["to"]:
                case.answer(entry, phase + " material shifted to", text=receiver.uuid)
        if house.cancelled:
            case.answer(entry, "Date on which agreement is cancelled", day=house.gave["day"])

    def extras_on(self, entry, extras):
        listed = [{"on": extra.on.isoformat(), "d": extra.day.isoformat(), "items": [item.capitalize() for item in extra.counts],
                   "qty": {QUESTIONS[item]: count for item, count in extra.counts.items()}, "vendors": [extra.vendor]} for extra in extras if extra.shown]
        if listed:
            self.case.answer(entry, NAMES[self.phase] + " extra deliveries", text=json.dumps({"v": 1, "list": listed}))

    # .. bills ..

    def ready(self, vendor):
        return [group for group in compose.ready(self.case.city, self.case.vendors[vendor], LAST) if group["challan"]["uuid"].startswith("fz-")]

    def bill_all(self, final=False):
        for vendor in self.case.vendors:
            ready = [group["challan"]["uuid"] for group in self.ready(vendor) if group["state"] == "ready"]
            self.random.shuffle(ready)
            for chosen in ([ready] if self.chance(.5) else [[uuid] for uuid in ready]) if ready else []:
                self.bill(vendor, chosen, final)

    def bill(self, vendor, uuids, final=False, invoice=None):
        """[why not] of one bill, entered in the way accounts do; sometimes a trial first, cancelled, paid, copied or old."""
        case = self.case
        self.bill_count += 1
        form = case.form(vendor=case.vendors[vendor], groups=[{"challan": uuid} for uuid in uuids],
                         bill_number=invoice.bill_number if invoice else "F/{}".format(self.bill_count), bill_date=LAST.isoformat())
        if invoice is not None:         # as the page: the stored challans with their stored houses, and the ones added now
            stored = bills.stored_groups(Invoice.objects.get(pk=invoice.pk))[0]
            form["version"] = invoice.version
            form["groups"] = stored + [{"challan": uuid} for uuid in uuids if uuid not in [group.get("challan") for group in stored]]
        trial = not final and invoice is None and self.chance(.1)
        try:
            if trial:
                set_switch(TRIAL)
            form["reasons"] = dict(invoice.reasons) if invoice else {}
            shown = bills.build(form, case.who, invoice, today=LAST)
            asked = [remark.code for remark in shown["remarks"] if remark.where.get("choices")]
            if asked and (final or self.chance(.5)):        # house 9 got house 43's material; else accounts leaves the question open
                form["reasons"].update(dict.fromkeys(asked, "The same material"))
                shown = bills.build(form, case.who, invoice, today=LAST)
            form.update(bill_total=str(shown["figures"].system_total), moved=[change["key"] for change in shown["moved"]])
            for change in shown["moved"]:
                for group in form["groups"]:
                    if group.get("challan") == change["challan"] and group.get("houses") and change["houses"]:
                        group["houses"] = change["houses"]
            saved = bills.save(form, case.who, invoice, finish=True, today=LAST)[0]
            if trial:
                set_switch(BOTH)
                bills.make_real(saved, case.who, today=LAST)
        except bills.Refused as refused:
            return [remark.text for remark in refused.remarks] or [refused.message]
        finally:
            set_switch(BOTH)
        rows = InvoiceHouse.objects.filter(line__invoice=saved)
        self.log.append("bill {} {} {}: {}".format(saved.bill_number, vendor, uuids, [(row.household_number, int(row.quantity)) for row in rows]))
        if not final and invoice is None:
            self.afterwards(saved, rows)
        return []

    def afterwards(self, saved, rows):
        chance, plain = self.random.random(), not rows.exclude(repeat_reason="").exists()
        if chance < .1:
            bills.cancel(saved, self.case.who, "Entered by mistake")
        elif chance < .25:
            bills.mark_paid(saved, self.case.who)
        elif chance < .4 and plain:         # entered on the old screen, or here before a bill kept whose material it was
            rows.update(verified_at_save={"problems": [], "eligible": None}, shifted_from="")
            if chance < .33:
                Invoice.objects.filter(pk=saved.pk).update(source="copied")
                InvoiceLine.objects.filter(invoice=saved).update(source="copied", challan_uuid="", challan_date=None)
        else:
            return
        self.log.append("   then {}".format("cancelled" if chance < .1 else "paid" if chance < .25 else "copied" if chance < .33 else "without its giver"))

    # .. the stops ..

    def follow(self):
        """Does what each waiting challan asks for, until nothing waits. [text] of what stays."""
        for turn in range(12):
            waiting = [(vendor, group, text) for vendor in self.case.vendors for group in self.ready(vendor)
                       if group["waiting_codes"] != ["A33"] for text in group["waiting"]]       # A33: no count, nothing to pay
            if not waiting:
                waiting = [(vendor, group, text) for vendor in self.case.vendors for group in self.ready(vendor) for text in group.get("questions", ())]
            if not waiting:
                return []
            vendor, group, text = waiting[0]
            self.log.append("   follow: " + text)
            self.case.followed[re.sub(r"\d[\w-]*|\(.*?\)", "", text)[:90]] += 1
            if not self.act(vendor, group["challan"]["uuid"], text):
                return [text]
            self.render()
            self.bill_all(True)
        return [text]

    def act(self, vendor, challan, text):
        found = BILL.search(text)
        invoice = Invoice.objects.filter(bill_number=found.group(1)).exclude(status="cancelled").first() if found else None
        if "that AVNI no longer shows" in text:
            gone = next((one for one in self.deliveries if not one.shown), None)
            if gone is None:
                return False        # nothing was removed
            if gone.came:
                gone.shown = True
            else:
                self.drop(invoice)
        elif "names no challan" in text or "cancel that bill" in text and "save" not in text:
            self.drop(invoice)
        elif invoice is not None and re.search(r"(?i)save (that bill|it) again", text):
            self.save_again(invoice, challan)
        elif "Correct the count of the house that is wrong" in text:
            for house in self.houses.values():
                house.wrong_by = 0
        elif "Enter it in AVNI (what it got" in text:
            for house in self.houses.values():
                house.no_entry = False
        elif "Enter the date of agreement" in text:
            for house in self.houses.values():
                house.undated = False
        elif "Is it the same material?" in text:
            if invoice is None:
                return not self.bill(vendor, [challan], True)
            self.save_again(invoice, "")        # answered on the bill that has the other house
        elif "correct the dates in AVNI" in text or "in the toilet data, challan" in text or "must name house" in text:
            self.papers_right()
        else:
            return False
        return True

    def save_again(self, invoice, challan):
        uuids = sorted({line.challan_uuid for line in invoice.lines.all()} | ({challan} if invoice.vendor_id in self.brought(challan) else set()))
        if invoice.source == "copied" or "" in uuids:
            return self.drop(invoice)       # it is changed on the old screen, and copied again
        if invoice.status == "paid":
            invoice = bills.take_out_of_paid(invoice, self.case.admin, "The house was changed in AVNI")
        name = next(name for name, vendor in self.case.vendors.items() if vendor.id == invoice.vendor_id)
        if self.bill(name, uuids, True, invoice):
            self.drop(invoice)

    def brought(self, challan):
        if challan == "fz-there":
            challan = self.deliveries[0].uuid
        return {self.case.vendors[one.vendor].id for one in self.deliveries if one.uuid == challan}

    def drop(self, invoice):
        self.log.append("   {} is taken back".format(invoice.bill_number))
        if invoice.source == "copied":
            InvoiceHouse.objects.filter(line__invoice=invoice).update(is_active=False)
            Invoice.objects.filter(pk=invoice.pk).update(status="cancelled")
        elif invoice.status == "paid":
            bills.cancel(bills.take_out_of_paid(invoice, self.case.admin, "The house was changed in AVNI"), self.case.who, "Entered again")
        else:
            bills.cancel(invoice, self.case.who, "Entered again")

    def papers_right(self):
        for delivery in self.deliveries:
            delivery.on_paper, delivery.paper_day = delivery.came, delivery.day
            delivery.paper_houses = [delivery.house] if delivery.extra else [number for number, piece in delivery.pieces]

    # .. the truth ..

    def paid(self):
        """{(vendor, item): [count]} on real bills."""
        found = collections.defaultdict(list)
        names = {vendor.id: name for name, vendor in self.case.vendors.items()}
        items = {self.case.materials[item].id: item for item in self.case.materials}
        for row in InvoiceHouse.objects.filter(is_active=True, line__invoice__is_practice=False, line__invoice__bill_number__startswith="F/"
                                               ).select_related("line__invoice"):
            vendor, item, count = names[row.line.invoice.vendor_id], items[row.material_id], int(row.quantity)
            for delivery in self.deliveries:        # billed, and then AVNI's vendor was corrected: that is this delivery
                if row.repeat_reason.startswith("Extra") and delivery.old_vendor == vendor and delivery.counts.get(item) == count:
                    vendor = delivery.vendor
            found[(vendor, item)].append(count)
        return found

    def wrong(self, done=False):
        """[what is overpaid], and when all is done also what is not paid."""
        paid, found = self.paid(), []
        for vendor, item in sorted(set(paid) | {(one.vendor, item) for one in self.deliveries for item in one.counts}):
            mine = [one for one in self.deliveries if one.vendor == vendor and item in one.counts]
            got = sum(paid[(vendor, item)])
            if got > sum(max(one.accepted[item]) for one in mine if one.came or not done):
                found.append("OVERPAID {} {}: {} for {}".format(vendor, item, paid[(vendor, item)], [one.accepted[item] for one in mine]))
            if done and got < sum(min(one.accepted[item]) for one in mine if one.came):
                found.append("UNPAID {} {}: {} for {}".format(vendor, item, paid[(vendor, item)], [one.accepted[item] for one in mine]))
        return found

    # .. one story ..

    def add_extra(self, house, base, after=(0, 1, 2, 3, 6, 9)):
        day = base + days(self.random.choice(after))
        extra = self.bring(house, self.random.choice((KRUPA, NAVKAR) if self.chance(.8) else tuple(self.case.vendors)), day, True,
                           on=max([day + days(self.random.choice((0, 0, 0, 1)))] + [one.on for one in house.extras[-1:]]), low=5, high=119)
        extra.paper_day, extra.on_paper = day + days(self.random.choice((0, 0, 0, 1, 2, 5))), self.chance(.85)
        house.extras.append(extra)

    def correct(self, extra):
        how = self.random.choice(("count", "day", "vendor"))
        if how == "count":
            item = self.random.choice(sorted(extra.counts))
            extra.counts[item] = self.count(120, 200)
            extra.accepted[item].add(extra.counts[item])
        elif how == "day":
            extra.day = extra.paper_day = extra.day + days(self.random.choice((1, 2, 4)))
        else:
            extra.old_vendor, extra.vendor = extra.vendor, next(vendor for vendor in self.case.vendors if vendor != extra.vendor)
        self.log.append("extra C{}: {} corrected to {} {} {}".format(extra.number + 1, how, extra.counts, extra.day, extra.vendor))

    def maybe_bill(self, share=.5):
        self.render()
        if self.chance(share):
            self.bill_all()

    def tell(self):
        """Everything up to the last bill; [what is wrong] at the end."""
        kind, day = self.kind, DAY(2026, 12, 3) + days(self.random.randint(0, 3))
        givers, receivers = [self.house("43")], [self.house("161")]
        if kind.startswith("agreed") or kind == "pair":
            return self.tell_more(givers[0], receivers[0], day)
        if kind.startswith("two"):
            givers.append(self.house("143"))
        if kind in ("split", "two_split"):
            receivers.append(self.house("162"))
        for place, giver in enumerate(givers):
            self.bring(giver, KRUPA if place == 0 or self.chance(.4) else NAVKAR, day if place == 0 or self.chance(.5) else day + days(self.random.randint(1, 5)))
        self.deliveries[0].on_paper = self.chance(.8)
        self.maybe_bill(.4)
        if kind == "outside":
            givers[0].gave = {"to": [], "day": day + days(6), "held": self.held_by(givers[0])}
            givers[0].cancelled = self.chance(.7)
        elif kind != "plain":
            for place, giver in enumerate(givers):
                self.shift(giver, receivers[:1] if place else receivers, day + days(6), self.chance(.5))
            if kind.startswith("two") and self.chance(.3):
                self.break_an_entry(givers[1], receivers[0])
            self.maybe_bill()
            for number in range(self.random.choice((0, 1, 1, 2, 3)) or kind == "removed"):
                self.add_extra(self.random.choice(receivers), day + days(6) if self.chance(.8) else day)
            self.maybe_bill()
        extras = [one for one in self.deliveries if one.extra]
        if extras and kind != "removed" and self.chance(.25):
            self.correct(self.random.choice(extras))
            self.maybe_bill()
        self.ending(kind, givers, receivers, extras, day)
        self.maybe_bill()
        if kind != "removed" and self.chance(.3):        # else the bill that reminds of the removed one would lose it
            self.open_again()
        return self.finish()

    def tell_more(self, house, receiver, day):
        """A house written off and agreed again, or material that is on a challan in two slums."""
        self.bring(house, KRUPA, day)
        if self.kind == "pair":
            self.pair = self.random.choice((("here",), ("there",), ("here", "there")))
            if self.pair != ("here",) or self.chance(.5):
                house.gave, house.cancelled = {"to": [], "day": day + days(6), "held": self.held_by(house)}, self.chance(.7)
            self.maybe_bill()
            house.gave = house.gave or {"to": [], "day": day + days(6), "held": self.held_by(house)}
            self.pair = ("here", "there")
        self.maybe_bill()
        for time in range(0 if self.kind == "pair" else 2 if self.kind == "agreed_twice" else 1):
            for number in range(self.random.choice((0, 0, 1, 2))):
                self.add_extra(house, day, (0, 1, 2, 3))
            self.maybe_bill(.4)
            ended = {"agreed": house.agreed, "on": day + days(5), "came": [one for one, piece in self.held_by(house)], "extras": house.extras}
            house.before, house.extras, house.agreed = house.before + [ended], [], day + days(self.random.choice((5, 6)))
            self.log.append("written off on {}, agreed again on {}".format(ended["on"], house.agreed))
            self.maybe_bill(.3)
            day = house.agreed + days(self.random.choice((0, 1, 3)))
            self.bring(house, KRUPA if self.chance(.6) else self.random.choice((NAVKAR, OMKAR)), day)
            house.undated = self.chance(.15)
            self.maybe_bill()
        if self.kind == "agreed_shift":
            self.shift(house, [receiver], day + days(3), self.chance(.5))
            self.maybe_bill()
            for number in range(self.random.choice((0, 1))):
                self.add_extra(receiver, day + days(3))
            self.maybe_bill()
        elif self.kind != "pair" and self.chance(.4):
            self.add_extra(house, day)
            self.maybe_bill()
        if self.chance(.3):
            self.open_again()
        return self.finish()

    def finish(self):
        if self.wrong():
            return self.wrong()
        if self.chance(.3):
            self.follow()
        self.papers_right()
        self.render()
        self.bill_all(True)
        self.bill_all(True)
        left = self.follow()
        return ["STAYS: " + text for text in left] + self.wrong(done=True)

    def break_an_entry(self, giver, receiver):
        if self.chance(.5):
            giver.no_entry = True
        elif self.deliveries[0].vendor != self.deliveries[1].vendor:        # of one vendor the receiving house's own count is taken
            receiver.wrong_by = 7
        self.log.append("{} has no entry: {}, {} is wrong by {}".format(giver.number, giver.no_entry, receiver.number, receiver.wrong_by))

    def ending(self, kind, givers, receivers, extras, day):
        if kind.endswith("chain"):
            self.shift(receivers[0], [self.house("200")], day + days(11), self.chance(.5))
        elif kind == "undone":
            givers[0].gave, givers[0].cancelled, receivers[0].sources = None, False, []
            first = self.deliveries[0]
            first.pieces = [("43", dict(first.counts))]
            first.paper_houses = ["43"] if self.chance(.8) else first.paper_houses
            self.log.append("the shift is taken back")
        elif kind == "again":
            givers[0].again = self.bring(givers[0], KRUPA if self.chance(.7) else NAVKAR, day + days(self.random.choice((7, 8, 12))))
        elif kind == "removed":
            gone = self.random.choice(extras)
            gone.shown, gone.came = False, self.chance(.5)
            gone.on_paper = gone.came
            house = self.houses[gone.house]
            new = self.bring(house, gone.vendor, gone.day + days(3), True, on=house.extras[-1].on + days(1))
            new.counts, new.accepted = dict(gone.counts), {item: {count} for item, count in gone.counts.items()}
            house.extras.append(new)
            self.log.append("extra C{} is removed (it came: {}), C{} is the same again".format(gone.number + 1, gone.came, new.number + 1))
            if not InvoiceHouse.objects.filter(is_active=True, repeat_reason__startswith="Extra", household_number=gone.house,
                                               line__challan_uuid=gone.uuid).exists():
                gone.shown = gone.came          # nobody was billed for it, so no bill reminds of it: it stays in AVNI

    def open_again(self):
        for invoice in Invoice.objects.filter(status="entered", source="page", bill_number__startswith="F/"):
            uuids = sorted({line.challan_uuid for line in invoice.lines.all()} - {""})
            if uuids and self.chance(.5):
                self.bill(next(name for name, vendor in self.case.vendors.items() if vendor.id == invoice.vendor_id), uuids, True, invoice)


class MoneyStoryTests(CheckCase):
    synced = ExtraCase.synced

    def setUp(self):
        super().setUp()
        self.who, self.followed = self.accounts_user(), collections.Counter()
        third = make_vendor(self.city, OMKAR, "none")
        AvniVendorName.objects.create(avni_name=OMKAR, vendor=third, confirmed_by=self.admin, confirmed_on=NOW)
        self.vendors = {KRUPA: self.vendor, NAVKAR: self.navkar, OMKAR: third}
        tiles = make_material("Tiles", "p2")
        AvniCount.objects.create(question=QUESTIONS["tiles"], material=tiles, city=self.city)
        self.materials = {"bricks": self.bricks, "cement": self.cement, "tiles": tiles}
        self.pan.is_active = self.trap.is_active = False        # nothing here has a kit
        self.pan.save()
        self.trap.save()
        for vendor in self.vendors.values():
            for material in self.materials.values():
                if not VendorRate.objects.filter(vendor=vendor, material=material).exists():
                    add_rate(vendor, material, "9", "0", DAY(2026, 11, 1), self.admin)
        for target, value in (("invoices.sources.paper_state", "verified"), ("mastersheet.sheet.not_given.for_slums", [])):
            patch = mock.patch(target, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        Record.objects.filter(subject_type="Material Delivery Register").update(is_voided=True)
        self.other = make_slum(self.city, name="Other slum", code="OT1")
        self.household("hh-9", "9", slum=self.other)

    def test_every_vendor_is_paid_once_for_what_it_brought(self):
        self.tell(*map(int, os.environ.get("MONEY_STORIES", "0-45").split("-")), kinds=KINDS)

    def test_also_after_a_second_agreement_and_out_of_the_slum(self):
        self.tell(*map(int, os.environ.get("MONEY_STORIES", "2000-2030").split("-")), kinds=MORE)

    def tell(self, first, last, kinds):
        kinds, count, failed = tuple(os.environ["MONEY_KINDS"].split(",")) if os.environ.get("MONEY_KINDS") else kinds, collections.Counter(), []
        for seed in range(first, last):
            point = transaction.savepoint()
            story = Story(self, seed, kinds)
            wrong = story.tell()
            count[story.kind] += 1
            if wrong:
                failed.append("\n".join(["story {} ({}, {}): {}".format(seed, story.kind, story.phase, " | ".join(wrong))] + story.log))
            transaction.savepoint_rollback(point)
        if os.environ.get("MONEY_OUT"):
            with open(os.environ["MONEY_OUT"], "w") as out:
                out.write("\n\n".join(failed) + "\n\nSTORIES {} failed {} {}\n{}\n".format(
                    sum(count.values()), len(failed), dict(count), "\n".join("{} x {}".format(n, text) for text, n in self.followed.most_common())))
        self.assertEqual(failed, [], "\n\n".join(failed[:3]))


Place = collections.namedtuple("Place", "slum uuid number challan count truth")        # truth: the delivery the house's material is


class SharedChallanTests(MoneyStoryTests):
    """One paper challan for 2 to 4 slums, some material that went outside its slum, houses that really got it (true pairs) and
    ordinary houses with the same count by chance. Accounts answers with the truth, or not at all.

    At any moment no delivery is billed twice, and every house that is not billed is in the list, ready, or left out because
    somebody said that its material is billed already. Only an exact look-alike of a house whose material left can be asked
    about. In the end every delivery is billed once. SHARED_STORIES=0-300 runs more."""

    def test_nobody_is_paid_twice_or_forgotten(self):
        failed, count = [], collections.Counter()
        for seed in range(*map(int, os.environ.get("SHARED_STORIES", "0-20").split("-"))):
            point, self.random, self.log = transaction.savepoint(), random.Random(seed), []
            wrong = self.story(count)
            if wrong:
                failed.append("\n".join(["story {}: {}".format(seed, wrong)] + self.log))
            transaction.savepoint_rollback(point)
        if os.environ.get("MONEY_OUT"):
            with open(os.environ["MONEY_OUT"], "w") as out:
                out.write("\n\n".join(failed) + "\n\nSTORIES failed {} {}\n".format(len(failed), dict(count)))
        self.assertEqual(failed, [], "\n\n".join(failed[:3]))

    test_also_after_a_second_agreement_and_out_of_the_slum = test_every_vendor_is_paid_once_for_what_it_brought = None

    def put(self, slum, number, count, truth, vendor, day, challan):
        uuid = "hh-s{}-{}".format(slum.pk, number)
        self.household(uuid, str(number), slum=slum)
        entry = self.tracking(uuid, kit="Other", bricks=count, cement=None, p1_vendors=(vendor,), p1_day=day)
        Record.objects.filter(pk=entry.pk).update(slum=slum)
        self.places.append(Place(slum.pk, uuid, str(number), challan, count, truth))
        self.vendor_of[uuid], self.day_of[challan], self.entries[uuid] = vendor, day, entry
        self.log.append("slum {} house {}: {} of {} on {} ({}), delivery {}".format(slum.pk, number, count, vendor, day, challan, truth))

    def register(self, slum, challan, day):
        Record.objects.filter(external_id=challan).delete()
        self.challan(challan, self.number, [one.uuid for one in self.places if one.challan == challan], day=day, slum=slum)

    def story(self, count):
        pick, self.places, self.vendor_of, self.day_of, self.entries, self.left = self.random, [], {}, {}, {}, set()
        self.number, self.bill_number, day = str(pick.randint(201, 299)), 0, DAY(2026, 12, 8)
        slums = [self.slum, self.other] + [make_slum(self.city, name="Slum {}".format(n), code="OT{}".format(n)) for n in range(2, pick.choice((2, 3, 4)))]
        counts, truth, house = [pick.randint(20, 200) for _ in range(4)], 0, 300
        for place, slum in enumerate(slums):
            on = day + days(pick.choice((0, 0, 0, 1, 2, 3)))
            for _ in range(pick.randint(1, 3)):
                house, truth = house + 1, truth + 1
                self.put(slum, house, pick.choice(counts), truth, KRUPA if pick.random() < .85 else NAVKAR, on, "sh-{}".format(place))
            self.register(slum, "sh-{}".format(place), on)
        self.bill_some(count)
        pairs = 0
        for giver in pick.sample(self.places, min(len(self.places), pick.choice((1, 1, 2)))):
            self.gone(giver, day + days(5))
            if pick.random() < .55:         # the house that got it is entered now, in another slum, on a challan with the same number
                pairs, house = pairs + 1, house + 1
                slum = pick.choice([one for one in slums if one.pk != giver.slum])
                challan = "sh-t{}".format(pairs)
                self.put(slum, house, giver.count, giver.truth, self.vendor_of[giver.uuid], self.day_of[giver.challan], challan)
                self.register(slum, challan, self.day_of[challan])
            self.bill_some(count)
            if self.wrong():
                return self.wrong()
        count.update({"stories": 1, "true pairs": pairs, "slums": len(slums)})
        for _ in range(3):
            self.bill_some(count)
            if self.wrong():
                return self.wrong()
        for _ in range(12):
            self.bill_some(count, final=True)
            if not self.waiting():
                break
        return self.wrong(done=True)

    def gone(self, giver, on):
        entry = self.entries[giver.uuid]
        self.answer(entry, facts.SHIFTED, coded="Yes, Outside the Slum")
        self.answer(entry, "Date material shifted", day=on)
        if self.random.random() < .7:
            self.answer(entry, facts.CANCELLED_DATE, day=on)
        self.left.add(giver.uuid)
        self.log.append("the material of house {} went outside its slum".format(giver.number))

    def waiting(self):
        return [group for vendor in (self.vendor, self.navkar) for group in compose.ready(self.city, vendor, LAST)
                if group["challan"]["uuid"].startswith("sh-") and group["waiting_codes"] != ["A33"]]

    def billed(self):
        return collections.Counter(InvoiceHouse.objects.filter(is_active=True, line__invoice__bill_number__startswith="F/").values_list("household_uuid", flat=True))

    def look_alikes(self, one):
        """The houses that one of the two can be asked about, by the rule's own words."""
        return [other for other in self.places if other.slum != one.slum and other.count == one.count
                and self.vendor_of[other.uuid] == self.vendor_of[one.uuid] and {one.uuid, other.uuid} & self.left
                and abs((self.day_of[one.challan] - self.day_of[other.challan]).days) <= 2]

    def wrong(self, done=False):
        billed, paid, listed, asked = self.billed(), collections.Counter(), set(), set()
        for one in self.places:
            paid[one.truth] += billed[one.uuid]
        found = ["delivery {} is billed {} times".format(truth, times) for truth, times in paid.items() if times > 1 or done and times != 1]
        for group in self.waiting():
            numbers = set(group["house_numbers"])
            listed |= numbers
            asked |= {one.number for one in self.places if one.number in numbers and any("ouse {} (".format(one.number) in text for text in group.get("questions", ()))}
            if group["state"] != "ready":
                found.append("challan {} waits: {}".format(group["challan"]["uuid"], group["waiting"]))
        for one in self.places:
            if one.number in asked and not self.look_alikes(one):
                found.append("house {} is asked about without a look-alike".format(one.number))
            if not billed[one.uuid] and one.number not in listed and not paid[one.truth]:
                found.append("house {} is not billed and not in the list".format(one.number))
        return " | ".join(found)

    def bill_some(self, count, final=False):
        for vendor in (self.vendor, self.navkar):
            groups = [group["challan"]["uuid"] for group in self.waiting() if vendor.id in {v for e in group["houses"].values() for v in e["facts"]["vendors"]["p1"]}]
            self.random.shuffle(groups)
            for chosen in ([groups] if self.random.random() < .4 else [[uuid] for uuid in groups]) if groups else ():
                if final or self.random.random() < .5:
                    self.enter(vendor, [{"challan": uuid} for uuid in chosen], count, final)
        for invoice in Invoice.objects.filter(status="entered", bill_number__startswith="F/"):        # opened again; also to answer there
            if final or self.random.random() < .25:
                self.enter(invoice.vendor, bills.stored_groups(invoice)[0], count, final, invoice)
        for invoice in () if final else Invoice.objects.filter(status="entered", bill_number__startswith="F/"):
            if self.random.random() < .08:
                bills.cancel(invoice, self.who, "Entered by mistake")
                self.log.append("bill {} is cancelled".format(invoice.bill_number))

    def enter(self, vendor, groups, count, final, invoice=None):
        self.bill_number += 1
        form = self.form(vendor=vendor, groups=groups, bill_number=invoice.bill_number if invoice else "F/{}".format(self.bill_number),
                         bill_date=LAST.isoformat(), reasons=dict(invoice.reasons) if invoice else {})
        if invoice:
            form["version"] = invoice.version
        for _ in range(6):          # one answer can settle other questions
            shown = bills.build(form, self.who, invoice, today=LAST)
            codes = [remark for remark in shown["remarks"] if remark.where.get("choices") and not remark.where["answer"]]
            if not codes or not (final or self.random.random() < .5):
                break
            form["reasons"][codes[0].code] = self.truth(codes[0].code)
            count["answers"] += 1
        try:
            saved = bills.save(dict(form, bill_total=str(shown["figures"].system_total)), self.who, invoice, finish=True, today=LAST)[0]
        except bills.Refused as refused:
            count["refused: " + refused.remarks[0].code[:3] if refused.remarks else str(refused)] += 1
            return
        count["bills"] += 1
        self.log.append("bill {} {}: {} {}".format(saved.bill_number, vendor.name[:6], list(InvoiceHouse.objects.filter(
            line__invoice=saved).values_list("household_number", "quantity")), saved.reasons))

    def truth(self, code):
        one, other = [next(place for place in self.places if place.uuid == uuid) for uuid in code.split(":")[1].split("|")]
        return "The same material" if one.truth == other.truth else "Two deliveries"
