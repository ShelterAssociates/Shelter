"""A paid or cancelled bill is shown as it was saved; an entered one says when today's total is another one."""

import json
from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.urls import reverse

from survey.models import Record
from invoices import bills, marks
from invoices.models import Invoice, InvoiceHouse, InvoiceLine, Material, Vendor
from invoices.tests.support import DAY, add_kit, add_rate, make_user
from invoices.tests.test_dashboard import TODAY
from invoices.tests.test_marks import PAID, MarksCase
from verification.models import Item

MONEY = ("subtotal", "gst_total", "transport", "loading", "system_total", "bill_total", "round_off")


class SavedCase(MarksCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts)

    def post(self, name, data, **kwargs):
        return self.client.post(reverse("invoices:" + name, kwargs=kwargs), json.dumps(data), content_type="application/json")

    def preview(self, bill=None, **fields):
        bill = self.fresh(bill)
        groups, picks = bills.stored_groups(bill)
        data = self.form(id=bill.pk, vendor=bill.vendor, groups=groups, bill_number=bill.bill_number, bill_date=bill.bill_date.isoformat(),
                         bill_total=str(bill.bill_total), transport=str(bill.transport), loading=str(bill.loading),
                         sponsor_projects=picks, reasons=bill.reasons, quantities=bill.typed_quantities, version=bill.version)
        answer = self.post("preview_json", dict(data, **fields))
        self.assertEqual(answer.status_code, 200, answer.content)
        return answer.json()

    def ready(self, bill=None):
        bill = bill or self.bill
        answer = self.client.get(reverse("invoices:ready_json"), {"city": self.city.id, "vendor": bill.vendor_id, "id": bill.pk})
        self.assertEqual(answer.status_code, 200)
        return answer.json()["groups"]

    def correct_rate(self, rate="5"):
        """The case of bill 4315: a rate of the bill's own day, corrected after the bill was saved."""
        line = self.bill.lines.first()
        return add_rate(self.vendor, line.material, rate, "18", self.bill.bill_date, self.accounts)

    def kit_bill(self):
        """A bill of kit quantities only (Phase 2), entered with its own total."""
        return self.enter(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="NV/1")

    def later_changes(self, bill):
        line = bill.lines.first()
        yield "rate", lambda: add_rate(bill.vendor, line.material, "5", "18", bill.bill_date, self.accounts)
        yield "kit", lambda: [add_kit(self.city, kit, line.phase, line.material, "77", DAY(2026, 12, 2), self.accounts) for kit in "AB"]
        yield "material off", lambda: Material.objects.update(is_active=False)
        yield "GST mode", lambda: Vendor.objects.update(gst_mode="none")
        yield "paper sent back", lambda: Item.objects.update(status="rejected")
        yield "house voided", lambda: Record.objects.filter(external_id="hh-1").update(is_voided=True)
        yield "challan voided", lambda: Record.objects.filter(external_id__in=("ch-1", "ch-2")).update(is_voided=True)

    def pay(self, bill=None):
        return bills.set_payment_date(bill or self.bill, self.accounts, PAID, today=TODAY)[0]

    def rows(self, bill=None):
        bill = bill or self.bill
        return (list(Invoice.objects.filter(pk=bill.pk).values(*MONEY)), list(InvoiceLine.objects.filter(invoice=bill).order_by("id").values()),
                list(InvoiceHouse.objects.filter(line__invoice=bill).order_by("id").values()))


class LockedBillTests(SavedCase):
    def test_a_paid_bill_looks_as_it_did_before_it_was_paid(self):
        before, panel = self.preview(), [group for group in self.ready() if group["challan"]["uuid"] == "ch-1"]
        self.pay()
        after = self.preview()
        self.assertEqual((after["figures"], after["rupees"]), (before["figures"], before["rupees"]))
        for old, new in zip(before["lines"], after["lines"]):
            for line in (old, new):
                for name in ("editable", "key", "group"):
                    line.pop(name)
                for house in line["houses"]:
                    for name in ("missing_papers", "compulsory", "key", "sponsor_projects"):
                        house.pop(name)
            self.assertEqual(new, old)
        self.assertEqual(len(after["lines"]), len(before["lines"]))
        now = self.ready()
        self.assertEqual(len(now), 1)
        for name in ("key", "challan", "slum", "phase_name", "house_numbers", "houses_to_bill", "sponsors", "state"):
            self.assertEqual(now[0][name], panel[0][name], name)

    def check_nothing_changes(self, bill):
        before, panel, rows = self.preview(bill), self.ready(bill), self.rows(bill)
        for name, change in self.later_changes(bill):
            change()
            self.assertEqual(self.preview(bill), before, name)
            self.assertEqual(self.ready(bill), panel, name)
        self.assertEqual(self.rows(bill), rows)
        self.assertEqual([remark for remark in before["remarks"] if remark["kind"] != "remark"], [])
        self.assertEqual((before["hints"], before["transport_hint"], before["moved"], before["drift"]), ([], "", [], ""))
        saved = self.fresh(bill)
        self.assertEqual({name: before["figures"][name] for name in MONEY}, {name: str(getattr(saved, name)) for name in MONEY})

    def test_nothing_later_changes_a_paid_bill(self):
        self.check_nothing_changes(self.pay())

    def test_nothing_later_changes_a_paid_bill_of_kit_quantities(self):
        bill = self.kit_bill()
        self.assertEqual({house.qty_source for line in bill.lines.all() for house in line.houses.all()}, {"kit"})
        self.check_nothing_changes(self.pay(bill))

    def test_the_same_changes_do_move_an_entered_bill(self):
        """Without this the tests above could pass on changes that matter to no bill."""
        from django.db import transaction

        moved = set()
        for bill in (self.bill, self.kit_bill()):
            groups = bills.stored_groups(bill)[0]
            data = self.form(id=bill.pk, vendor=bill.vendor, groups=groups, bill_total=str(bill.bill_total), bill_number=bill.bill_number)
            before = self.post("preview_json", data).json()
            for name, change in self.later_changes(bill):
                with transaction.atomic():
                    change()
                    answer = self.post("preview_json", data)
                    if answer.status_code != 200 or any(answer.json()[key] != before[key] for key in ("lines", "figures", "remarks")):
                        moved.add(name)
                    transaction.set_rollback(True)
        # a saved bill keeps its materials, also an entered one
        self.assertEqual(moved, {name for name, change in self.later_changes(self.bill)} - {"material off"})

    def test_nothing_later_changes_a_cancelled_bill(self):
        self.check_nothing_changes(bills.cancel(self.bill, self.accounts, "Entered against the wrong vendor"))

    def test_nothing_later_changes_a_cancelled_trial_bill(self):
        Invoice.objects.filter(pk=self.bill.pk).update(is_practice=True)
        self.check_nothing_changes(bills.cancel(self.fresh(), self.accounts, "Entered against the wrong vendor"))

    def test_what_the_page_sends_is_not_used_for_a_locked_bill(self):
        self.pay()
        before = self.preview()
        self.assertEqual(self.preview(transport="999", bill_total="1", groups=[{"challan": "ch-2"}]), before)

    def test_a_written_reason_and_a_typed_quantity_stay_readable(self):
        total = str(self.bill.system_total + 50)
        Invoice.objects.filter(pk=self.bill.pk).update(bill_total=D(total), round_off=D("50"), reasons={"A19": "Agreed with the vendor"})
        InvoiceHouse.objects.filter(pk=self.bill.lines.first().houses.first().pk).update(
            qty_source="typed", kit_quantity=D("2"), change_reason="Half was given")
        bills.mark_paid(self.bill, self.accounts)
        data = self.preview()
        texts = [(remark["kind"], remark["text"]) for remark in data["remarks"]]
        self.assertIn(("remark", "Vendor bill total differs from the system total: Agreed with the vendor"), texts)
        self.assertTrue(any("changed from kit 2 to" in text and "Half was given" in text for kind, text in texts))
        self.assertEqual((data["figures"]["round_off"], data["hints"]), ("50.00", []))

    def test_a_thrown_away_draft_opens(self):
        draft = bills.save(self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="D"), self.accounts, today=TODAY)[0]
        bills.discard_draft(draft, self.accounts)
        self.assertEqual((self.preview(draft)["lines"], self.ready(draft)), ([], []))

    def test_only_for_the_city(self):
        self.pay()
        other = make_user("other", "Account")
        other.groups.add(Group.objects.get_or_create(name="Pune")[0])
        self.client.force_login(other)
        self.assertEqual(self.post("preview_json", self.form(id=self.bill.pk)).status_code, 403)
        self.assertEqual(self.client.get(reverse("invoices:ready_json"), {
            "city": self.city.id, "vendor": self.vendor.pk, "id": self.bill.pk}).status_code, 400)

    def test_no_query_per_house(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.pay()
        self.preview()
        line = self.bill.lines.first()
        with CaptureQueriesContext(connection) as few:
            self.preview()
        house = line.houses.first()
        for number in range(30):
            house.pk, house.household_number, house.is_active = None, str(900 + number), False
            house.save()
        with CaptureQueriesContext(connection) as many:
            self.assertEqual(len(self.preview()["lines"][0]["houses"]), 32)
        self.assertEqual(len(many), len(few))

    def test_the_page_names_no_gst_mode_of_today(self):
        page = reverse("invoices:invoice", args=[self.bill.pk])
        self.assertContains(self.client.get(page), "GST added on top")
        self.pay()
        self.assertNotContains(self.client.get(page), "GST added on top")


class EnteredBillTests(SavedCase):
    def test_says_when_todays_rates_give_another_total(self):
        self.assertEqual(self.preview()["drift"], "")
        saved = self.bill.system_total
        self.correct_rate()
        data = self.preview()
        today = D(data["figures"]["system_total"])
        self.assertNotEqual(today, saved)
        self.assertTrue(data["drift"].startswith("Rates changed since this bill was saved: saved total ₹6,646.16, today's total ₹"))
        self.assertIn("A payment date follows the saved total", data["drift"])
        bill = self.pay()
        self.assertEqual((bill.status, bill.payment_date, bill.system_total), ("paid", PAID, saved))
        self.assertEqual((self.preview()["figures"]["system_total"], self.preview()["drift"]), (str(saved), ""))

    def test_saving_again_takes_todays_rates_and_the_words_go(self):
        self.correct_rate()
        today = self.preview()["figures"]["system_total"]
        data = self.form(id=self.bill.pk, version=self.bill.version, bill_total=today)
        bill = bills.save(data, self.accounts, self.bill, finish=True, today=TODAY)[0]
        self.assertEqual((str(bill.system_total), self.preview()["drift"]), (today, ""))

    def test_quantities_are_named_and_typing_transport_is_no_change(self):
        InvoiceLine.objects.filter(pk=self.bill.lines.first().pk).update(quantity=D("1"))
        Invoice.objects.filter(pk=self.bill.pk).update(system_total=D("100"))
        self.assertIn("Quantities changed since", self.preview()["drift"])

    def test_typing_transport_is_no_change(self):
        self.assertEqual(self.preview(transport="50")["drift"], "")

    def test_a_trial_bill_says_it_too_and_a_draft_does_not(self):
        Invoice.objects.filter(pk=self.bill.pk).update(is_practice=True)
        self.correct_rate()
        self.assertTrue(self.preview()["drift"])
        Invoice.objects.filter(pk=self.bill.pk).update(status="draft")
        self.assertEqual(self.preview()["drift"], "")

    def test_out_of_paid_is_worked_out_again(self):
        bill = self.pay()
        self.correct_rate()
        self.assertEqual(self.preview()["figures"]["system_total"], str(bill.system_total))
        bills.take_out_of_paid(bill, self.admin, "Paid against the wrong bill")
        data = self.preview()
        self.assertNotEqual(data["figures"]["system_total"], str(bill.system_total))
        self.assertTrue(data["drift"])


class MarksWriteNothingElseTests(SavedCase):
    def test_no_mark_rewrites_lines_or_totals(self):
        self.correct_rate()
        rows = self.rows()
        page = reverse("invoices:invoice", args=[self.bill.pk])
        steps = [("open", lambda: self.client.get(page)), ("preview", self.preview), ("ready", self.ready)]
        for data in ({"action": "collected"}, {"action": "note", "text": "Hello"}, {"action": "payment", "day": "2026-12-11"},
                     {"action": "payment", "day": "2026-12-12"}, {"action": "no_payment"}, {"action": "uncollect"}):
            steps += [(data, lambda data=data: self.assertEqual(self.post("marks_json", data, pk=self.bill.pk).status_code, 200)),
                      ("open", lambda: self.client.get(page)), ("preview", self.preview)]
        steps += [("unpaid", lambda: bills.take_out_of_paid(self.bill, self.admin, "Paid against the wrong bill")),
                  ("paid", lambda: bills.mark_paid(self.bill, self.accounts)),
                  ("many", lambda: marks.mark_many(self.accounts, [self.bill.pk], marks.COLLECTED))]
        for name, step in steps:
            step()
            self.assertEqual(self.rows(), rows, name)
        self.assertEqual(self.fresh().status, "paid")
