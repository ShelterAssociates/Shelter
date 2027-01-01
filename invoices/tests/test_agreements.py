"""Houses with a second agreement, material that left the slum, and saved bills whose challan changed in AVNI. Every stop is
cleared by doing what its text says, and the bills are saved the way the page saves them (Page)."""

import json
from decimal import Decimal as D
from unittest import mock

from django.db import transaction
from django.urls import reverse

from invoices import api, bills, sources
from invoices.models import BOTH, TRIAL, Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine
from invoices.tests.avni_support import DAY
from invoices.tests.support import make_slum
from invoices.tests.test_checks import TODAY
from invoices.tests.test_extra_material_bills import KRUPA, LATER, NAVKAR, ExtraCase, delivery, shift_note
from invoices.tests.test_switch import set_switch
from mastersheet.models import ToiletConstruction
from survey.models import Answer, Record
from verification.models import Gap, Item
from verification.services import facts

SECOND, NEW = DAY(2026, 12, 10), DAY(2026, 12, 11)


class PageCase(ExtraCase):
    """The worksheet page: opens a saved bill, shows it (preview) and saves it, over HTTP."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts_user())
        Record.objects.filter(external_id="ch-1").update(is_voided=True)

    def bill(self, *challans, bill_date="2026-12-12", **fields):
        return super().bill(*challans, bill_date=bill_date, **fields)

    def post(self, name, data, **kwargs):
        return self.client.post(reverse("invoices:" + name, kwargs=kwargs), json.dumps(data), content_type="application/json")

    def opened(self, invoice):
        """What the page holds when the bill is opened: its stored challans and houses."""
        held = api.invoice_json(Invoice.objects.get(pk=invoice.pk))
        return dict({name: held[name] for name in ("id", "version", "vendor", "city", "bill_number", "bill_date", "bill_total", "transport",
                                                   "loading", "groups", "reasons", "sponsor_projects", "quantities")}, finish=True, moved=[])

    def shown(self, form):
        """The preview, with what the page keeps of it."""
        answer = self.post("preview_json", form)
        self.assertEqual(answer.status_code, 200, answer.content)
        found = answer.json()
        form["moved"] = [change["key"] for change in found["moved"]]
        for change in found["moved"]:
            for item in form["groups"]:
                if item.get("challan") == change["challan"] and item.get("houses") and change["houses"]:
                    item["houses"] = change["houses"]
        return found

    def saved_again(self, invoice, *more):
        """(answer, preview) of: open the bill, add challans, type the total shown, Save changes."""
        form = self.opened(invoice)
        form["groups"] += [{"challan": uuid} for uuid in more]
        found = self.shown(form)
        form["bill_total"] = found["figures"]["system_total"]
        return self.post("save_json", form), found

    def houses_of(self, found):
        return [(line["challan_number"], house["number"], D(str(house["quantity"]))) for line in found["lines"] for house in line["houses"]]

    def ready(self, vendor):
        """The list, without what is only an item AVNI has no count for (A33) and the other challans of the case."""
        return {number: group for number, group in super().ready(vendor).items() if group["waiting_codes"] != ["A33"] and number != "124"}

    def waits(self, vendor, number, code="A35"):
        """The text a waiting challan of the list shows."""
        group = self.ready(vendor)[number]
        self.assertEqual((group["state"], code in group["waiting_codes"]), ("waiting", True), group["waiting"])
        return " | ".join(group["waiting"])


class SavedBillTests(PageCase):
    def test_save_that_bill_again_works_on_the_page(self):
        """The bill has house 43; the challan now names 161; 43 has new material that waits for that bill to be saved again."""
        first = self.bill("ch-orig")
        self.shift()
        self.set(self.giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 12))
        self.set(self.giver, "Number of bricks given", number=70)
        self.challan("ch-43", "203", ["hh-43"], day=DAY(2026, 12, 12))
        self.paper("challan", "ch-43")
        self.paper("challan_house", "ch-43", "hh-43", number="43")
        self.assertIn("Save that bill again with the challan that now names house 161", self.waits(self.vendor, "203"))
        answer, found = self.saved_again(first)
        self.assertEqual([one["text"] for one in found["remarks"] if one["code"] == "A36"], [
            "AVNI changed challan 201 since this bill was saved: house 43 is no longer on it, house 161 is on it now and on this bill instead. "
            "Look at the houses and the total, then save"])
        self.assertEqual(self.houses_of(found), [("201", "161", D(130))])
        self.assertEqual(answer.status_code, 200, answer.content)
        self.assertEqual(self.on_bills(), [(self.vendor.name, "161", D(130))])
        self.assertEqual(self.ready(self.vendor)["203"]["state"], "ready")
        self.bill("ch-43", number="B/2")

    def test_the_giving_house_alone_says_that_its_first_material_went(self):
        """The receiving house's entry has no note of the shift yet: the giving house's own entry is enough."""
        self.set(self.receiver, "Shifted material (locked)")
        self.test_save_that_bill_again_works_on_the_page()

    def test_a_bill_never_changes_its_houses_before_the_page_showed_it(self):
        first = self.bill("ch-orig")
        self.shift()
        answer = self.post("save_json", self.opened(first))
        self.assertEqual((answer.status_code, [one["code"] for one in answer.json()["remarks"]]), (409, ["A36"]))
        self.assertEqual(self.on_bills(), [(self.vendor.name, "43", D(130))])

    def test_a_house_that_was_never_on_the_bill_is_still_refused(self):
        first = self.bill("ch-orig")
        form = self.opened(first)
        form["groups"][0]["houses"] = ["hh-43", "hh-161"]
        self.assertIn("A house picked is not on challan 201", self.post("save_json", form).json()["error"])

    def test_a_trial_bill_never_swaps_a_house_when_it_is_made_real(self):
        set_switch(TRIAL)
        trial = self.bill("ch-orig")
        self.shift()
        set_switch(BOTH)
        with self.assertRaises(bills.Refused) as refused:
            bills.make_real(trial, self.accounts_user(), today=TODAY)
        self.assertIn("House 43: Bricks-230 Phase-1 would be left out", " ".join(remark.text for remark in refused.exception.remarks))
        self.assertEqual(self.saved_again(trial)[0].status_code, 200)
        self.assertEqual(self.post("real_json", {}, pk=trial.pk).status_code, 200)
        self.assertEqual(self.on_bills(), [(self.vendor.name, "161", D(130))])

    def test_a_house_taken_off_with_nobody_in_its_place(self):
        self.served(self.original, "hh-43", "hh-161")
        first = self.bill("ch-orig")
        self.assertEqual(len(self.on_bills()), 2)
        self.served(self.original, "hh-161")
        answer, found = self.saved_again(first)
        self.assertIn("house 43 is no longer on it, and no other house takes the place", [one["text"] for one in found["remarks"] if one["code"] == "A36"][0])
        self.assertEqual((answer.status_code, self.on_bills()), (200, [(self.vendor.name, "161", D(130))]))

    def test_a_paid_bill_names_the_administrator(self):
        first = self.bill("ch-orig")
        self.shift()
        self.set(self.giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 12))
        self.challan("ch-43", "203", ["hh-43"], day=DAY(2026, 12, 12))
        self.paper("challan", "ch-43")
        self.paper("challan_house", "ch-43", "hh-43", number="43")
        bills.mark_paid(first, self.accounts_user())
        self.assertIn("(it is paid: an administrator has to take it out of paid first)", self.waits(self.vendor, "203"))
        self.assertIn("an administrator has to take it out of paid", self.shown(self.opened(first))["remarks"][0]["text"] + " ".join(
            one["text"] for one in self.shown(self.opened(first))["remarks"]))
        self.assertEqual(self.post("unpaid_json", {"reason": "The house was changed in AVNI"}, pk=first.pk).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.post("unpaid_json", {"reason": "The house was changed in AVNI"}, pk=first.pk).status_code, 200)
        self.client.force_login(self.accounts_user())
        self.assertEqual(self.saved_again(first)[0].status_code, 200)
        self.assertEqual(self.ready(self.vendor)["203"]["state"], "ready")

    def test_cancel_that_bill_works_on_the_page(self):
        first = self.bill("ch-orig")
        InvoiceLine.objects.filter(invoice=first).update(challan_uuid="", challan_date=None)
        self.shift()
        self.set(self.giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 12))
        self.set(self.giver, "Number of bricks given", number=70)
        self.challan("ch-43", "203", ["hh-43"], day=DAY(2026, 12, 12))
        self.paper("challan", "ch-43")
        self.paper("challan_house", "ch-43", "hh-43", number="43")
        self.assertIn("names no challan", self.waits(self.vendor, "203"))
        self.assertEqual(self.post("cancel_json", {"reason": "Entered again with its challan"}, pk=first.pk).status_code, 200)
        self.assertEqual({number: group["state"] for number, group in self.ready(self.vendor).items()}, {"201": "ready", "203": "ready"})


class OrdinaryHouseTests(PageCase):
    """Only the challan's own history shows that a bill's row is this house's delivery; equal counts do not."""

    def more(self, *numbers):
        for number in numbers:
            self.household("hh-" + number, number)
            self.tracking("hh-" + number, bricks=650, cement=None, kit="Other")
            self.paper("agreement", "hh-" + number, "hh-" + number, number=number)

    def on(self, uuid, number, *houses):
        self.challan(uuid, number, ["hh-" + house for house in houses], day=DAY(2026, 12, 5))
        self.paper("challan", uuid)
        for house in houses:
            self.paper("challan_house", uuid, "hh-" + house, number=house)

    def test_a_house_without_its_date_stops_nobody(self):
        self.more("10", "11", "12", "13", "14")
        Answer.objects.filter(record__external_id="tr-hh-11", question__name="Phase 1 delivery date (latest)").delete()
        self.on("ch-a", "301", "10", "11")
        self.on("ch-b", "302", "12", "13", "14")
        self.bill("ch-a", finish=False)
        self.assertEqual(self.ready(self.vendor)["302"]["state"], "ready")
        self.assertEqual(self.said(self.draft("ch-b"), "A35"), [])

    def test_a_date_cleared_after_the_bill_stops_nobody(self):
        self.more("10", "11", "12")
        self.on("ch-a", "301", "10", "11")
        self.on("ch-b", "302", "12")
        self.bill("ch-a")
        Answer.objects.filter(record__external_id="tr-hh-11", question__name="Phase 1 delivery date (latest)").delete()
        self.assertEqual(self.ready(self.vendor)["302"]["state"], "ready")

    def test_a_house_that_was_on_this_challan_and_is_billed_on_another(self):
        """House 10 was taken off challan 302; its bill is for challan 301. That says nothing about 302's house 11."""
        self.more("10", "11")
        self.on("ch-a", "301", "10")
        self.on("ch-b", "302", "10", "11")
        self.bill("ch-a")
        self.served(Record.objects.get(external_id="ch-b"), "hh-11")
        Item.objects.filter(record_uuid="ch-b", household_uuid="hh-10").update(status="withdrawn")
        dates = Answer.objects.filter(record__external_id="tr-hh-10", question__name="Phase 1 delivery date (latest)")
        Answer.objects.filter(record__external_id="tr-hh-10", question__name="Number of bricks given").update(value_number=325)
        InvoiceHouse.objects.update(quantity=975)
        self.assertEqual(self.ready(self.vendor)["302"]["state"], "ready", "the counts together say nothing without a shift")
        InvoiceHouse.objects.update(quantity=650)
        dates.delete()
        self.assertEqual(self.ready(self.vendor)["302"]["state"], "ready")
        InvoiceLine.objects.update(challan_uuid="", challan_date=None)
        self.assertEqual(self.ready(self.vendor)["302"]["state"], "ready", "a copied bill names its challan by number")

    def test_a_copied_bill_with_the_number_of_this_challan(self):
        """The old screen kept only the number; the nightly check never saw house 10 on the challan."""
        self.more("10", "11")
        self.on("ch-a", "301", "10")
        self.bill("ch-a")
        InvoiceLine.objects.update(challan_uuid="", challan_date=None)
        Invoice.objects.update(source="copied")
        Answer.objects.filter(record__external_id="tr-hh-10", question__name="Phase 1 delivery date (latest)").delete()
        self.served(Record.objects.get(external_id="ch-a"), "hh-11")
        self.paper("challan_house", "ch-a", "hh-11", number="11")
        Item.objects.filter(household_uuid="hh-10", kind="challan_house").delete()
        self.assertIn("(it was copied from the old screen: change it there)", self.waits(self.vendor, "301"))

    def test_the_same_challan_with_another_house_does_stop(self):
        self.more("10", "11")
        self.on("ch-a", "301", "10")
        first = self.bill("ch-a")
        Answer.objects.filter(record__external_id="tr-hh-10", question__name="Phase 1 delivery date (latest)").delete()
        self.served(Record.objects.get(external_id="ch-a"), "hh-11")
        self.paper("challan_house", "ch-a", "hh-11", number="11")
        self.assertIn("save it again with house 11", self.waits(self.vendor, "301"))
        self.assertEqual(self.saved_again(first)[0].status_code, 200)
        self.assertEqual(self.on_bills(), [(self.vendor.name, "11", D(650))])


class StopTextTests(PageCase):
    """The other texts that send accounts to a bill, each followed on the page."""

    def test_the_count_of_a_billed_extra_changed(self):
        self.usual()
        first = self.bill("ch-extra", vendor=self.navkar)
        self.extra(delivery(count=55))
        draft = self.draft("ch-extra", vendor=self.navkar)
        self.assertIn("AVNI now says 55", " ".join(self.said(draft, "A35")) + self.waits(self.navkar, "202"))
        self.assertEqual(self.saved_again(first)[0].status_code, 200)
        self.assertEqual(self.on_bills(), [(self.navkar.name, "161", D(55))])
        self.assertNotIn("202", self.ready(self.navkar))

    def test_an_extra_that_avni_no_longer_shows(self):
        self.usual()
        first = self.bill("ch-extra", vendor=self.navkar)
        self.extra(delivery(day=DAY(2026, 12, 12)))
        self.extra_challan(uuid="ch-again", number="207", day=DAY(2026, 12, 12))
        Record.objects.filter(external_id="ch-extra").update(is_voided=True)
        self.assertIn("save that bill again with this challan", self.waits(self.navkar, "207"))
        form = self.opened(first)
        form["groups"] = [{"challan": "ch-again"}]
        form["bill_total"] = self.shown(form)["figures"]["system_total"]
        self.assertEqual(self.post("save_json", form).status_code, 200)
        self.assertEqual((self.on_bills(), "207" in self.ready(self.navkar)), ([(self.navkar.name, "161", D(40))], False))

    def test_a_bill_has_another_vendors_part(self):
        """161 got 130 of Krupa from 43 and 100 of Navkar from 143; a bill of Krupa that names no giver has all 230."""
        self.household("hh-143", "143")
        other = self.tracking("hh-143", bricks=100, cement=None, kit="Other", p1_vendors=(NAVKAR,))
        self.paper("agreement", "hh-143", "hh-143", number="143")
        self.shift()
        self.set(self.receiver, "Number of bricks given", number=230)
        first = self.bill("ch-orig")
        InvoiceHouse.objects.update(verified_at_save={"problems": [], "eligible": None}, shifted_from="")
        self.gave(other, "hh-161")
        Answer.objects.filter(record=self.receiver, question__name="Phase 1 vendors").delete()
        for name in (KRUPA, NAVKAR):
            self.answer(self.receiver, "Phase 1 vendors", coded=name)
        self.set(self.receiver, "Shifted material (locked)", text=shift_note(("hh-43", "43"), ("hh-143", "143")))
        self.challan("ch-two", "204", ["hh-161"])
        self.paper("challan", "ch-two")
        self.paper("challan_house", "ch-two", "hh-161", number="161")
        self.assertIn("Open that bill and save it again, or cancel it", self.waits(self.navkar, "204"))
        self.assertEqual(self.saved_again(first)[0].status_code, 200)
        self.bill("ch-two", vendor=self.navkar, number="B/2")
        self.assertEqual(self.on_bills(), [(self.navkar.name, "161", D(100)), (self.vendor.name, "161", D(130))])

    def test_the_shift_was_taken_back_and_the_first_house_got_something_else(self):
        self.shift()
        first = self.bill("ch-orig")
        self.kept(self.giver)
        self.set(self.receiver, "Shifted material (locked)")
        self.set(self.giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 10))
        self.challan("ch-43", "203", ["hh-43"], day=DAY(2026, 12, 10))
        self.paper("challan", "ch-43")
        self.paper("challan_house", "ch-43", "hh-43", number="43")
        self.assertIn("Cancel that bill or save it again with its challan as it is now", self.waits(self.vendor, "203"))
        self.assertEqual(self.saved_again(first)[0].status_code, 200)
        self.assertEqual(self.ready(self.vendor)["203"]["waiting"], [])


class SecondAgreementTests(PageCase):
    """House 43: 130 bricks of Krupa on 05-Dec, written off on 09-Dec; a new agreement of 10-Dec and 90 bricks on 11-Dec."""

    def setUp(self):
        super().setUp()
        Answer.objects.filter(record=self.receiver).delete()
        self.receiver.delete()

    def ended(self, entry=None, written_off=True, day=DAY(2026, 12, 9)):
        entry = entry or self.giver
        Answer.objects.filter(record=entry, question__name="Construction status").delete()
        self.answer(entry, facts.CANCELLED_DATE, day=day)
        if written_off:
            self.answer(entry, facts.WRITE_OFF, coded="Yes")
            self.answer(entry, "Date material written off", day=day)
        self.answer(entry, "Construction status", coded="Agreement cancelled")
        self.answer(entry, facts.SHIFTED, coded="No")
        self.synced(entry)

    def again(self, vendor, bricks=90, day=NEW, agreement=SECOND, uuid="ch-new", number="300", **fields):
        entry = self.tracking("hh-43", bricks=bricks, cement=None, kit="Other", p1_day=day, uuid="tr-" + uuid, when=day, p1_vendors=(vendor,), **fields)
        Answer.objects.filter(record=entry, question__name="Date of agreement").delete()
        if agreement:
            self.answer(entry, "Date of agreement", day=agreement)
        self.synced(entry)
        self.challan(uuid, number, ["hh-43"], day=day)
        self.paper("challan", uuid)
        self.paper("challan_house", uuid, "hh-43", number="43")
        return entry

    def in_old_form(self, entry):
        Record.objects.filter(pk=entry.pk).update(encounter_type="Daily Reporting")
        self.answer(entry, "Vendor name for NMMC for bricks", coded=KRUPA, alias=True)

    def test_the_first_in_daily_reporting_and_the_new_one_in_tracking(self):
        """The first is written off on its toilet row only, as the old write-offs are, and that row is never changed."""
        self.toilet_row("43", status="7", phase_one_material_date=DAY(2026, 12, 5))
        self.answer(self.giver, "Number of cement bags given", number=10)        # a blank count of the old form stops the house
        rows = list(ToiletConstruction.objects.filter(household_number="43").values("status", "written_off_uuid", "phase_one_material_date"))
        self.in_old_form(self.giver)
        for cancelled in (False, True):
            for vendor, card in ((KRUPA, self.vendor), (NAVKAR, self.navkar)):
                for order in ((("ch-orig", self.vendor), ("ch-new", card)), (("ch-new", card), ("ch-orig", self.vendor))):
                    with self.subTest(cancelled=cancelled, vendor=vendor, first=order[0][0]), transaction.atomic():
                        if cancelled:
                            self.answer(self.giver, facts.CANCELLED_DATE, day=DAY(2026, 12, 9))
                        self.again(vendor)
                        for place, (challan, its) in enumerate(order):
                            self.assertEqual(self.ready(its)["201" if challan == "ch-orig" else "300"]["state"], "ready")
                            self.bill(challan, vendor=its, number="B/{}".format(place))
                        self.assertEqual(sorted(row[2] for row in self.on_bills()), [D(90), D(130)])
                        self.assertEqual({**self.ready(self.vendor), **self.ready(self.navkar)}, {})
                        transaction.set_rollback(True)
        self.assertEqual(list(ToiletConstruction.objects.filter(household_number="43").values("status", "written_off_uuid", "phase_one_material_date")), rows)

    def test_the_first_bill_was_copied_from_the_old_screen(self):
        self.answer(self.giver, "Number of cement bags given", number=10)        # a blank count of the old form stops the house
        first = self.bill("ch-orig", bill_date="2026-12-06")
        Invoice.objects.filter(pk=first.pk).update(source="copied")
        InvoiceLine.objects.filter(invoice=first).update(source="copied", challan_uuid="", challan_number="", challan_date=None)
        InvoiceHouse.objects.filter(line__invoice=first).update(household_uuid="", verified_at_save={"problems": []})
        self.toilet_row("43", status="7", phase_one_material_date=DAY(2026, 12, 5))
        self.in_old_form(self.giver)
        self.again(NAVKAR)
        self.assertEqual({number: group["state"] for number, group in {**self.ready(self.vendor), **self.ready(self.navkar)}.items()}, {"300": "ready"})

    def test_one_agreement_copied_from_daily_reporting_to_tracking_is_one(self):
        self.toilet_row("43", status="7", phase_one_material_date=DAY(2026, 12, 5))
        self.answer(self.giver, facts.CANCELLED_DATE, day=DAY(2026, 12, 9))
        self.in_old_form(self.giver)
        for agreement in (None, DAY(2026, 12, 1)):
            with self.subTest(agreement=agreement), transaction.atomic():
                self.again(KRUPA, bricks=130, day=DAY(2026, 12, 5), agreement=agreement)
                self.assertNotIn("periods", sources.houses(self.slum.id)["hh-43"])
                transaction.set_rollback(True)

    def test_a_new_agreement_in_daily_reporting_must_be_in_tracking(self):
        self.ended(written_off=False)
        entry = self.again(KRUPA)
        self.in_old_form(entry)
        for number in ("201", "300"):
            self.assertIn("Enter the new agreement and its material in the Tracking form in AVNI, as a new entry", self.waits(self.vendor, number, "A5"))
        self.answer(self.giver, facts.WRITE_OFF, coded="Yes")
        ToiletConstruction.objects.filter(household_number="43").delete()
        self.toilet_row("43", status="7", phase_one_material_date=DAY(2026, 12, 5))
        self.assertEqual(self.ready(self.vendor)["201"]["state"], "ready")
        self.assertIn("Enter the new agreement and its material in the Tracking form", self.waits(self.vendor, "300", "A5"))
        Record.objects.filter(pk=entry.pk).update(encounter_type="Toilet Material & Construction Tracking")
        self.assertEqual({number: group["state"] for number, group in self.ready(self.vendor).items()}, {"201": "ready", "300": "ready"})

    def test_each_agreement_is_paid_once_in_any_order(self):
        both = {KRUPA: self.vendor, NAVKAR: self.navkar}
        self.ended()
        for vendor in (KRUPA, NAVKAR):
            entry = self.again(vendor)
            for order in (("ch-orig", "ch-new"), ("ch-new", "ch-orig"), ("both",)):
                with self.subTest(vendor=vendor, order=order):
                    self.assertEqual(self.ready(self.vendor)["201"]["state"], "ready")
                    self.assertEqual(self.ready(both[vendor])["300"]["state"], "ready")
                    if order == ("both",):
                        if vendor == NAVKAR:
                            continue
                        self.bill("ch-orig", "ch-new")
                    else:
                        for place, uuid in enumerate(order):
                            self.bill(uuid, vendor=self.vendor if uuid == "ch-orig" else both[vendor], number="B/{}".format(place))
                    self.assertEqual(self.on_bills(), sorted([(self.vendor.name, "43", D(130)), (both[vendor].name, "43", D(90))]))
                    self.assertEqual((self.ready(self.vendor), self.ready(self.navkar)), ({}, {}), "nothing left to bill")
                    for invoice in Invoice.objects.exclude(status="cancelled"):
                        self.assertEqual(self.saved_again(invoice)[0].status_code, 200)
                        bills.cancel(Invoice.objects.get(pk=invoice.pk), self.accounts_user(), "Entered by mistake")
            for record in [entry] + list(Record.objects.filter(external_id="ch-new")):
                Answer.objects.filter(record=record).delete()
                record.delete()
            Item.objects.filter(record_uuid="ch-new").delete()

    def test_the_first_bill_was_made_before_the_second_agreement(self):
        """Its row has no agreement on it: it is told from the challan, or from the bill's date."""
        self.bill("ch-orig", bill_date="2026-12-06")
        self.ended()
        self.again(NAVKAR)
        self.assertEqual(self.ready(self.navkar)["300"]["state"], "ready")
        InvoiceLine.objects.update(challan_uuid="", challan_date=None)
        self.assertEqual((self.ready(self.vendor), self.ready(self.navkar)["300"]["state"]), ({}, "ready"))
        self.bill("ch-new", vendor=self.navkar, number="B/2")
        self.assertEqual(self.on_bills(), [(self.navkar.name, "43", D(90)), (self.vendor.name, "43", D(130))])

    def test_a_bill_without_challan_after_the_second_agreement_asks(self):
        first = self.bill("ch-orig", bill_date="2026-12-12")
        InvoiceLine.objects.update(challan_uuid="", challan_date=None)
        self.ended()
        self.again(NAVKAR)
        self.assertIn("names no challan", self.waits(self.navkar, "300"))
        self.post("cancel_json", {"reason": "Entered again with its challan"}, pk=first.pk)
        self.assertEqual((self.ready(self.navkar)["300"]["state"], self.ready(self.vendor)["201"]["state"]), ("ready", "ready"))

    def test_an_earlier_agreement_that_was_only_cancelled_still_stops(self):
        self.ended(written_off=False)
        self.again(NAVKAR)
        self.assertIn("House 43", self.waits(self.vendor, "201", "A5"))
        self.assertEqual(self.ready(self.navkar)["300"]["state"], "ready")
        self.answer(self.giver, facts.WRITE_OFF, coded="Yes")
        self.assertEqual(self.ready(self.vendor)["201"]["state"], "ready")

    def test_an_old_write_off_that_only_the_toilet_row_has(self):
        self.ended(written_off=False)
        self.again(NAVKAR)
        ToiletConstruction.objects.filter(household_number="43").delete()
        self.toilet_row("43", status="7", phase_one_material_date=DAY(2026, 12, 5))
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "43", D(130))])
        self.assertEqual(self.ready(self.vendor)["201"]["waiting"], [])
        self.bill("ch-orig")
        self.bill("ch-new", vendor=self.navkar, number="B/2")
        row = ToiletConstruction.objects.get(household_number="43")
        self.assertEqual((row.status, row.written_off_uuid), ("7", None))

    def test_two_write_offs(self):
        self.ended()
        second = self.again(KRUPA)
        self.ended(second, day=DAY(2026, 12, 12))
        self.again(KRUPA, bricks=77, day=DAY(2026, 12, 14), agreement=DAY(2026, 12, 13), uuid="ch-third", number="301")
        with mock.patch("invoices.tests.test_extra_material_bills.TODAY", DAY(2026, 12, 20)):
            for number, uuid in enumerate(("ch-third", "ch-orig", "ch-new")):
                self.bill(uuid, number="B/{}".format(number), bill_date="2026-12-20")
        self.assertEqual(self.on_bills(), [(self.vendor.name, "43", D(count)) for count in (77, 90, 130)])
        self.assertEqual(self.ready(self.vendor), {})

    def test_the_agreement_cannot_be_told_until_its_dates_are_there(self):
        self.ended()
        entry = self.again(NAVKAR, day=DAY(2026, 12, 11), agreement=None)
        self.served(self.original, "hh-43")
        self.challan("ch-between", "302", ["hh-43"], day=DAY(2026, 12, 8))
        self.paper("challan", "ch-between")
        self.paper("challan_house", "ch-between", "hh-43", number="43")
        self.assertIn("Enter the date of agreement in each of its Tracking entries", self.waits(self.navkar, "302"))
        self.answer(entry, "Date of agreement", day=SECOND)
        self.assertEqual(self.said(self.draft("ch-between"), "A35"), [])

    def test_phase_two_of_the_second_agreement(self):
        """The first agreement had Phase 1 only, so a Phase 2 challan can only be for the second."""
        self.ended()
        entry = self.again(KRUPA, p2_vendors=(NAVKAR,), p2_day=DAY(2026, 12, 12))
        self.challan("ch-p2", "303", ["hh-43"], phase="Phase 2", day=DAY(2026, 12, 12))
        self.assertEqual(entry.external_id, sources.houses(self.slum.id)["hh-43"]["record_uuid"])
        group = [group for group in self.draft("ch-p2", vendor=self.navkar)["groups"]][0]
        self.assertEqual([(house["key"], house["facts"]["record_uuid"]) for house in group["houses"].values()], [("hh-43", entry.external_id)])

    def test_an_extra_delivery_of_the_first_agreement(self):
        self.answer(self.giver, "Phase 1 extra deliveries", text=json.dumps({"v": 1, "list": [delivery(day=DAY(2026, 12, 7))]}))
        self.extra_challan(day=DAY(2026, 12, 7), houses=("hh-43",))
        self.ended()
        self.again(NAVKAR)
        self.assertEqual(self.got(self.draft("ch-extra", vendor=self.navkar)), [("202", "43", D(40))])
        self.bill("ch-new", "ch-extra", vendor=self.navkar)
        self.bill("ch-orig", number="B/2")
        self.assertEqual(self.on_bills(), [(self.navkar.name, "43", D(40)), (self.navkar.name, "43", D(90)), (self.vendor.name, "43", D(130))])
        self.assertEqual((self.ready(self.vendor), self.ready(self.navkar)), ({}, {}))

    def test_an_extra_delivery_close_to_the_second_agreement(self):
        """The challan's day is the extra's own day, and also within two days of the second agreement's material."""
        self.answer(self.giver, "Phase 1 extra deliveries", text=json.dumps({"v": 1, "list": [delivery(day=LATER)]}))
        self.extra_challan(day=LATER, houses=("hh-43",))
        self.ended()
        self.again(KRUPA)
        self.assertEqual(self.got(self.draft("ch-extra", vendor=self.navkar)), [("202", "43", D(40))])
        self.assertEqual(self.ready(self.navkar)["202"]["state"], "ready")

    def test_the_material_of_the_second_agreement_goes_to_another_house(self):
        self.ended()
        entry = self.again(NAVKAR)
        Record.objects.filter(external_id="tr-hh-161").delete()
        self.receiver = self.tracking("hh-161", bricks=90, cement=None, kit="Other", p1_vendors=(NAVKAR,), p1_day=NEW, uuid="tr-161")
        self.answer(self.receiver, "Shifted material (locked)", text=shift_note(("hh-43", "43"), day=NEW, shifted_on=DAY(2026, 12, 12)))
        self.gave(entry, "hh-161", day=DAY(2026, 12, 12))
        self.served(Record.objects.get(external_id="ch-new"), "hh-161")
        self.paper("challan_house", "ch-new", "hh-161", number="161")
        self.assertEqual(self.got(self.draft("ch-new", vendor=self.navkar)), [("300", "161", D(90))])
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "43", D(130))])
        self.bill("ch-new", vendor=self.navkar)
        self.bill("ch-orig", number="B/2")
        self.assertEqual(self.on_bills(), [(self.navkar.name, "161", D(90)), (self.vendor.name, "43", D(130))])

    def test_the_lines_say_which_agreement(self):
        self.ended()
        self.again(KRUPA)
        self.bill("ch-orig", "ch-new")
        rows = {row.quantity: row for row in InvoiceHouse.objects.filter(is_active=True)}
        self.assertEqual((rows[D(130)].repeat_reason, rows[D(90)].repeat_reason), ("", "Agreement of 10-Dec-2026"))
        self.assertEqual(rows[D(130)].verified_at_save["period"], {"entry": "tr-hh-43", "agreement": "2026-11-20"})
        found = self.shown(self.opened(rows[D(90)].line.invoice))
        self.assertEqual(sorted(house["extra"]["text"] for line in found["lines"] for house in line["houses"]),
                         ["agreement of 10-Dec-2026", "agreement of 20-Nov-2026"])


class LeftTheSlumTests(PageCase):
    """House 43's 130 bricks went outside the slum. The next slum has a challan 201 of its own: one paper challan often serves
    several slums, so only a house that looks like the same delivery is asked about."""

    def setUp(self):
        super().setUp()
        self.other = make_slum(self.city, name="Other slum", code="OT1")

    def leaves(self):
        self.gave(self.giver, where="Yes, Outside the Slum")
        self.set(self.giver, facts.CANCELLED_DATE, day=DAY(2026, 12, 8))

    def there(self, *counts, number="201", vendor=KRUPA, day=DAY(2026, 12, 5), slum=None, first=9, challan="ch-9"):
        """Ordinary houses 9, 10, ... of the other slum on one challan, with these counts."""
        slum, uuids = slum or self.other, []
        for place, bricks in enumerate(counts, first):
            uuid = "hh-{}".format(place)
            uuids.append(uuid)
            self.household(uuid, str(place), slum=slum)
            entry = self.tracking(uuid, bricks=bricks, cement=None, kit="Other", p1_vendors=(vendor,), p1_day=day)
            Record.objects.filter(pk=entry.pk).update(slum=slum)
            self.paper("agreement", uuid, uuid, number=str(place))
            self.paper("challan_house", challan, uuid, number=str(place))
            Item.objects.filter(household_uuid=uuid).update(slum=slum)
        self.challan(challan, number, uuids, slum=slum, day=day)
        self.paper("challan", challan)
        Item.objects.filter(record_uuid=challan).update(slum=slum)

    def neighbour(self, bricks=77):
        """House 44, an ordinary house on house 43's own challan."""
        self.household("hh-44", "44")
        self.tracking("hh-44", bricks=bricks, cement=None, kit="Other")
        self.paper("agreement", "hh-44", "hh-44", number="44")
        self.paper("challan_house", "ch-orig", "hh-44", number="44")
        self.served(self.original, "hh-43", "hh-44")

    def states(self):
        from invoices import compose

        return {group["challan"]["uuid"]: (group["state"], group["house_numbers"], len(group["questions"]))
                for group in compose.ready(self.city, self.vendor, TODAY)
                if group["waiting_codes"] != ["A33"] and group["challan"]["uuid"] in ("ch-orig", "ch-9")}

    def questions(self, draft):
        return [remark for remark in draft["remarks"] if remark.code.startswith("A37:")]

    def billed(self):
        return sorted((row.household_number, row.quantity) for row in InvoiceHouse.objects.filter(is_active=True))

    def answered(self, draft, answer):
        return {remark.code: answer for remark in self.questions(draft)}

    def test_one_paper_challan_for_two_slums_stops_nobody(self):
        for first, second in (("ch-orig", "ch-9"), ("ch-9", "ch-orig")):
            for late in (False, True):
                with self.subTest(first=first, shifted_after_the_first_bill=late), transaction.atomic():
                    self.there(100, 110)
                    self.neighbour()
                    if not late:
                        self.leaves()
                    self.assertEqual(self.states(), {"ch-orig": ("ready", ["43", "44"], 0), "ch-9": ("ready", ["9", "10"], 0)})
                    self.bill(first, number="B/1")
                    if late:
                        self.leaves()
                    self.assertEqual(set(self.states()), {second})
                    draft = self.draft(second)
                    self.assertEqual((self.questions(draft), self.said(draft, "A1")), ([], []))
                    self.bill(second, number="B/2")
                    self.assertEqual(self.billed(), [("10", D(110)), ("43", D(130)), ("44", D(77)), ("9", D(100))])
                    transaction.set_rollback(True)

    def test_only_the_look_alike_pair_waits(self):
        self.there(130, 110)
        self.neighbour()
        self.leaves()
        self.assertEqual(self.states(), {"ch-orig": ("ready", ["43", "44"], 1), "ch-9": ("ready", ["9", "10"], 1)})
        self.bill("ch-orig", number="B/1")
        self.bill("ch-9", number="B/2")
        self.assertEqual(self.billed(), [("10", D(110)), ("44", D(77))])
        self.assertEqual(self.states(), {"ch-orig": ("ready", ["43"], 1), "ch-9": ("ready", ["9"], 1)})
        with self.assertRaises(bills.Refused):
            self.bill("ch-orig", number="B/3")

    def test_the_same_material_is_billed_once_at_the_house_billed_first(self):
        for first, second, number in (("ch-orig", "ch-9", "43"), ("ch-9", "ch-orig", "9")):
            with self.subTest(first=first), transaction.atomic():
                self.there(130, 110)
                self.neighbour()
                self.leaves()
                saved = self.bill(first, number="B/1", reasons=self.answered(self.draft(first), "The same material"))
                self.assertIn((number, D(130)), self.billed())
                draft = self.draft(second)
                self.assertEqual(self.questions(draft), [])
                self.assertIn("answered on bill B/1", " ".join(self.said(draft, "A1")))
                self.bill(second, number="B/2", reasons={code: "Two deliveries" for code in saved.reasons})     # not from this bill
                self.assertEqual([row for row in self.billed() if row[1] == D(130)], [(number, D(130))])
                self.assertEqual(self.states(), {})
                bills.cancel(saved, self.accounts_user(), "Entered by mistake")
                self.assertEqual(set(self.states()), {first, second})        # the answer went with its bill
                transaction.set_rollback(True)

    def test_two_deliveries_are_both_billed(self):
        self.there(130)
        self.leaves()
        saved = self.bill("ch-9", number="B/1", reasons=self.answered(self.draft("ch-9"), "Two deliveries"))
        self.assertEqual(list(saved.reasons.values()), ["Two deliveries: house 43 (Test Slum) and house 9 (Other slum), Phase 1, challan 201"
                                                        .replace("Test Slum", str(self.slum))])
        self.assertEqual(InvoiceEvent.objects.get(invoice=saved).after["reasons"], saved.reasons)
        self.bill("ch-orig", number="B/2")
        self.assertEqual(self.billed(), [("43", D(130)), ("9", D(130))])
        with self.assertRaises(bills.Refused):      # it opens no other repeat
            self.bill("ch-9", number="B/3", reasons=saved.reasons)

    def test_the_first_was_billed_before_anybody_knew(self):
        self.there(130)
        saved = self.bill("ch-9", number="B/1")
        self.leaves()
        draft = self.draft("ch-orig")
        self.assertIn("B/1", self.questions(draft)[0].text)
        with self.assertRaises(bills.Refused):
            self.bill("ch-orig", number="B/2")
        answer, page = self.saved_again(saved)
        self.assertEqual((answer.status_code, self.billed()), (200, [("9", D(130))]))       # a saved bill never drops it by itself
        form = dict(self.opened(saved), reasons=self.answered(draft, "The same material"))
        self.assertEqual(self.post("save_json", form).status_code, 200)
        self.assertEqual((self.states(), self.billed()), ({}, [("9", D(130))]))

    def test_both_were_billed_before_anybody_knew(self):
        self.there(130)
        self.bill("ch-9", number="B/1")
        saved = self.bill("ch-orig", number="B/2")
        self.leaves()
        answer = self.post("save_json", self.opened(saved))
        self.assertEqual((answer.status_code, [remark["code"][:4] for remark in answer.json()["remarks"]]), (409, ["A12", "A37:", "A19"]))   # not dropped silently
        self.assertEqual(self.billed(), [("43", D(130)), ("9", D(130))])
        form = dict(self.opened(saved), reasons={answer.json()["remarks"][1]["code"]: "Two deliveries"})
        self.assertEqual(self.post("save_json", form).status_code, 200)
        self.assertEqual(self.billed(), [("43", D(130)), ("9", D(130))])

    def test_the_billed_house_is_taken_off_its_challan_later(self):
        """The register no longer names it, its bill still does: the other house is not billed for the same material."""
        for first, second, number, paper, left in (("ch-9", "ch-orig", "9", "ch-9", ("hh-10",)), ("ch-orig", "ch-9", "43", "ch-orig", ("hh-44",))):
            for answer in ("The same material", ""):
                with self.subTest(first=first, answer=answer), transaction.atomic():
                    self.there(130, 110)
                    self.neighbour()
                    if answer:
                        self.leaves()
                    saved = self.bill(first, number="B/1", reasons=self.answered(self.draft(first), answer) if answer else {})
                    self.leaves() if not answer else None
                    self.served(Record.objects.get(external_id=paper), *left)
                    draft = self.draft(second)
                    self.assertEqual(len(self.questions(draft)), 0 if answer else 1)
                    if answer:
                        self.assertIn("answered on bill B/1", " ".join(self.said(draft, "A1")))
                    self.bill(second, number="B/2")
                    self.assertEqual([row for row in self.billed() if row[1] == D(130)], [(number, D(130))])
                    bills.cancel(saved, self.accounts_user(), "Entered by mistake")
                    self.assertEqual(set(self.states()), {first, second})        # nobody has the material now: the other house is ready
                    self.bill(second, number="B/3")
                    self.assertEqual(len([row for row in self.billed() if row[1] == D(130)]), 1)
                    transaction.set_rollback(True)

    def test_both_challans_on_one_bill(self):
        self.there(130)
        self.leaves()
        draft = self.draft("ch-orig", "ch-9")
        self.assertEqual((self.got(draft), len(self.questions(draft))), ([], 1))
        for answer, houses in (("The same material", ["43"]), ("Two deliveries", ["43", "9"]), ("Maybe", [])):
            draft = self.draft("ch-orig", "ch-9", reasons=self.answered(draft, answer))
            self.assertEqual([house for challan, house, count in self.got(draft)], houses)

    def test_an_answer_with_no_house_of_its_own_stays_on_the_bill(self):
        self.there(130)
        self.bill("ch-9", number="B/1")
        self.leaves()
        self.challan("ch-44", "255", ["hh-44"])
        self.neighbour()
        self.served(self.original, "hh-43")
        self.paper("challan", "ch-44")
        self.paper("challan_house", "ch-44", "hh-44", number="44")
        saved = self.bill("ch-orig", "ch-44", number="B/2", reasons=self.answered(self.draft("ch-orig"), "The same material"))
        self.assertEqual((self.states(), self.saved_again(saved)[0].status_code, self.states()), ({}, 200, {}))
        self.assertEqual(self.billed(), [("44", D(77)), ("9", D(130))])

    def test_two_look_alikes_and_one_answer(self):
        self.there(130, 130)
        self.leaves()
        draft = self.draft("ch-9")
        self.assertEqual(len(self.questions(draft)), 2)
        code = next(remark.code for remark in self.questions(draft) if "hh-9" in remark.code)
        self.bill("ch-9", number="B/1", reasons={code: "The same material"})
        self.assertEqual((self.billed(), self.states()), ([("10", D(130)), ("9", D(130))], {}))

    def test_the_answer_holds_when_a_count_is_corrected_later(self):
        self.there(130)
        self.leaves()
        self.bill("ch-9", number="B/1", reasons=self.answered(self.draft("ch-9"), "The same material"))
        self.set(self.giver, "Number of bricks given", number=120)
        self.assertEqual(self.states(), {})

    def test_the_challan_of_the_first_bill_is_gone(self):
        self.there(130)
        self.bill("ch-9", number="B/1")
        self.leaves()
        Record.objects.filter(external_id="ch-9").update(is_voided=True)
        self.assertEqual(self.states(), {"ch-orig": ("ready", ["43"], 1)})

    def test_another_number_day_vendor_or_count_is_another_delivery(self):
        both = {"ch-orig": ("ready", ["43"], 0), "ch-9": ("ready", ["9"], 0)}
        self.leaves()
        for change in (dict(number="209"), dict(day=DAY(2026, 12, 9)), dict(bricks=129)):
            with self.subTest(**change), transaction.atomic():
                self.there(change.pop("bricks", 130), **change)
                self.assertEqual(self.states(), both)
                transaction.set_rollback(True)
        self.there(130, number="0201", vendor=NAVKAR)
        self.assertEqual(self.states(), {"ch-orig": both["ch-orig"]})
        self.answer(Record.objects.get(external_id="tr-hh-9"), "Phase 1 vendors", coded=KRUPA)
        self.assertEqual(self.states(), {"ch-orig": ("ready", ["43"], 1), "ch-9": ("ready", ["9"], 1)})

    def test_an_ordinary_city_costs_one_query(self):
        from invoices import compose, elsewhere

        self.there(130)
        picture = compose.Picture(self.city, TODAY)
        with self.assertNumQueries(1):
            for _ in range(3):
                self.assertEqual(elsewhere.remarks(picture, self.vendor, None, None), ([], {}))

    def test_new_material_of_the_house_after_the_first_left_the_slum(self):
        self.leaves()
        self.bill("ch-orig")
        self.set(self.giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 12))
        self.set(self.giver, "Number of bricks given", number=70)
        self.challan("ch-43", "203", ["hh-43"], day=DAY(2026, 12, 12))
        self.paper("challan", "ch-43")
        self.paper("challan_house", "ch-43", "hh-43", number="43")
        self.assertIn("put the first delivery back in the Tracking entry that says so, and enter the new one in a new Tracking entry",
                      self.waits(self.vendor, "203"))
        self.set(self.giver, "Phase 1 delivery date (latest)", day=DAY(2026, 12, 5))
        self.set(self.giver, "Number of bricks given", number=130)
        entry = self.tracking("hh-43", bricks=70, cement=None, kit="Other", p1_day=DAY(2026, 12, 12), when=DAY(2026, 12, 12), uuid="tr-new")
        self.assertEqual(self.ready(self.vendor)["203"]["state"], "ready", entry)
        self.bill("ch-43", number="B/2")
        self.assertEqual(self.on_bills(), [(self.vendor.name, "43", D(70)), (self.vendor.name, "43", D(130))])


class OldFormShiftTests(PageCase):
    """The toilet row still holds the old form's shift; the later Tracking entry has new material."""

    def setUp(self):
        super().setUp()
        ToiletConstruction.objects.update_or_create(slum=self.slum, household_number="43", defaults={
            "p1_material_shifted_to": "88", "phase_one_material_date": DAY(2026, 12, 5)})

    def test_it_is_in_the_list_and_no_clears_it(self):
        text = self.waits(self.vendor, "201", "A7")
        self.assertIn("answer No to \"{}\" in its Tracking entry".format(facts.SHIFTED), text)
        self.answer(self.giver, facts.SHIFTED, coded="No")
        self.assertEqual(self.ready(self.vendor)["201"]["state"], "ready")
        self.assertEqual(self.got(self.draft("ch-orig")), [("201", "43", D(130))])


class JoinedCountTests(PageCase):
    """Two givers, 130 and 100 of one vendor; the bill has 230 for house 161; then one shift is taken back."""

    def test_the_other_house_is_not_paid_again(self):
        self.household("hh-143", "143")
        other = self.tracking("hh-143", bricks=100, cement=None, kit="Other")
        self.paper("agreement", "hh-143", "hh-143", number="143")
        self.shift()
        self.gave(other, "hh-161")
        self.set(self.receiver, "Number of bricks given", number=230)
        self.set(self.receiver, "Shifted material (locked)", text=shift_note(("hh-43", "43"), ("hh-143", "143")))
        second = self.challan("ch-two", "204", ["hh-161"])
        self.paper("challan", "ch-two")
        self.paper("challan_house", "ch-two", "hh-161", number="161")
        first = self.bill("ch-orig")
        self.assertEqual(self.on_bills(), [(self.vendor.name, "161", D(230))])
        InvoiceHouse.objects.update(verified_at_save={"problems": [], "eligible": None}, shifted_from="")
        self.kept(other)
        self.served(second, "hh-143")
        self.paper("challan_house", "ch-two", "hh-143", number="143")
        Item.objects.filter(record_uuid="ch-two", household_uuid="hh-161").update(status="withdrawn")
        self.set(self.receiver, "Number of bricks given", number=130)
        self.set(self.receiver, "Shifted material (locked)", text=shift_note(("hh-43", "43")))
        self.assertIn("which is what both houses have together", self.waits(self.vendor, "204"))
        self.assertEqual(self.saved_again(first)[0].status_code, 200)
        self.bill("ch-two", number="B/2")
        self.assertEqual(self.on_bills(), [(self.vendor.name, "143", D(100)), (self.vendor.name, "161", D(130))])


class NoVisitTests(PageCase):
    """A31 also holds houses nobody can visit any more; "Accept without a visit" clears it."""

    monitoring_done = False

    def accepted(self, number, vendor=None, challan="201"):
        self.assertIn("no Phase 1 monitoring visit yet", self.waits(vendor or self.vendor, challan, "A31"))
        Gap.objects.create(slum=self.slum, city=self.city, kind="no_monitoring", household_uuid="hh-" + number, household_number=number, phase="p1",
                           closed_as="excepted")
        self.assertEqual(self.ready(vendor or self.vendor)[challan]["state"], "ready")

    def given(self, number, day="2026-12-05"):
        Item.objects.filter(kind="agreement", record_uuid="hh-" + number).update(info={"phases": {"p1": day}})

    def test_material_that_left_the_slum(self):
        self.given("43")
        self.gave(self.giver, where="Yes, Outside the Slum")
        self.set(self.giver, facts.CANCELLED_DATE, day=DAY(2026, 12, 8))
        self.accepted("43")

    def test_a_cancelled_middle_house_with_an_extra(self):
        self.given("161")
        self.household("hh-200", "200")
        self.usual()
        self.gave(self.receiver, "hh-200", day=DAY(2026, 12, 10))
        self.answer(self.receiver, facts.CANCELLED_DATE, day=DAY(2026, 12, 10))
        self.accepted("161", self.navkar, "202")
