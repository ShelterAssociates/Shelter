"""Paper bill collected, payment date, notes, and the All bills list that shows and sets them."""

import datetime
import json
from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.urls import reverse

from invoices import bills, copying, dashboard, marks
from invoices.models import NEW_ONLY, CitySetting, DeletedTrialBill, Invoice, InvoiceEvent
from invoices.tests.support import DAY, make_user, make_vendor, sanitation_city
from invoices.tests.test_copying import CopyCase
from invoices.tests.test_dashboard import TODAY, DashboardCase
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems

PAID = DAY(2026, 12, 11)


class MarksCase(DashboardCase):
    def setUp(self):
        super().setUp()
        self.bill = self.enter()

    def fresh(self, bill=None):
        return Invoice.objects.get(pk=(bill or self.bill).pk)

    def kinds(self, bill=None):
        return list(InvoiceEvent.objects.filter(invoice=bill or self.bill).order_by("id").values_list("kind", flat=True))

    def refusal(self, call, *args, **kwargs):
        with self.assertRaises(bills.Refused) as refused:
            call(*args, **kwargs)
        return refused.exception.message

    def copied(self, number="OLD/1", **fields):
        values = dict(vendor=self.vendor, bill_number=number, bill_date=DAY(2026, 12, 1), status="paid", source="copied",
                      bill_total=D("100"), system_total=D("100"), round_off=D("0"), created_by=self.admin, modified_by=self.admin)
        return Invoice.objects.create(**dict(values, **fields))


class CollectedTests(MarksCase):
    def test_collected_and_back_leave_the_version_alone(self):
        before = self.fresh()
        bill, changed = bills.set_collected(self.bill, self.accounts, True)
        self.assertEqual((changed, bill.collected_by, bool(bill.collected_on)), (True, self.accounts, True))
        self.assertFalse(bills.set_collected(self.bill, self.accounts, True)[1])
        bill = bills.set_collected(self.bill, self.accounts, False)[0]
        self.assertEqual((bill.collected_on, bill.collected_by, bill.version, bill.modified_on),
                         (None, None, before.version, before.modified_on))
        self.assertEqual(self.kinds(), ["created", "collected", "uncollect"])

    def test_paid_copied_and_trial_bills_yes_drafts_and_cancelled_no(self):
        bills.mark_paid(self.bill, self.accounts)
        trial = self.copied("TR/1", status="entered", source="page", is_practice=True)
        for bill in (self.bill, self.copied(), trial):
            self.assertTrue(bills.set_collected(bill, self.accounts, True)[1])
        draft = bills.save(self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="D"), self.accounts, today=TODAY)[0]
        self.assertIn("Enter the bill first", self.refusal(bills.set_collected, draft, self.accounts, True))
        bills.discard_draft(draft, self.accounts)
        self.assertIn("cancelled", self.refusal(bills.set_collected, draft, self.accounts, True))

    def test_the_mark_stays_when_the_bill_is_saved_again(self):
        bills.set_collected(self.bill, self.accounts, True)
        total = str(bills.build(self.form(transport="10"), self.accounts, self.bill, TODAY)["figures"].system_total)
        bill = bills.save(self.form(transport="10", bill_total=total, version=self.bill.version), self.accounts, self.bill,
                          finish=True, today=TODAY)[0]
        self.assertTrue(self.fresh(bill).collected_on)

    def test_only_for_the_cities_of_the_user(self):
        other = make_user("other", "Account")
        other.groups.add(Group.objects.get_or_create(name="Pune")[0])
        for call in (lambda: bills.set_collected(self.bill, other, True), lambda: bills.add_note(self.bill, other, "Hello"),
                     lambda: bills.set_payment_date(self.bill, other, PAID, today=TODAY)):
            with self.assertRaises(bills.Refused) as refused:
                call()
            self.assertEqual(refused.exception.status, 403)
        self.assertEqual(self.kinds(), ["created"])


class PaymentDateTests(MarksCase):
    def give(self, bill=None, day=PAID, **options):
        return bills.set_payment_date(bill or self.bill, self.accounts, day, today=TODAY, **options)

    def test_the_date_marks_an_entered_bill_paid_with_one_event(self):
        bill, changed = self.give()
        self.assertEqual((changed, bill.status, bill.payment_date, bill.paid_by), (True, "paid", PAID, self.accounts))
        self.assertEqual(self.kinds(), ["created", "paid"])
        self.assertEqual(InvoiceEvent.objects.get(kind="paid").after["payment_date"], "2026-12-11")
        self.assertIn("locked", self.refusal(bills.save, self.form(version=bill.version), self.accounts, bill, today=TODAY))

    def test_correct_remove_and_out_of_paid(self):
        self.give()
        self.assertFalse(self.give()[1])
        self.give(day=DAY(2026, 12, 12), comment="Bank statement")
        event = InvoiceEvent.objects.get(kind="payment")
        self.assertEqual((event.before, event.after, event.comment),
                         ({"payment_date": "2026-12-11"}, {"payment_date": "2026-12-12"}, "Bank statement"))
        self.assertEqual(marks.event_text(event), "11-12-2026 → 12-12-2026. Bank statement")
        bill = self.give(day=None)[0]
        self.assertEqual((bill.status, bill.payment_date), ("paid", None))
        self.assertFalse(self.give(day=None)[1])
        self.give()
        bill = bills.take_out_of_paid(bill, self.admin, "Paid against the wrong bill")
        self.assertEqual((bill.status, bill.payment_date), ("entered", None))
        self.assertEqual(self.kinds(), ["created", "paid", "payment", "payment", "payment", "unpaid"])

    def test_a_difference_of_more_than_a_rupee_refuses_it(self):
        system = self.fresh().system_total
        for total, allowed in ((system + D("1.01"), False), (system - D("1.01"), False), (system + 1, True), (None, False)):
            Invoice.objects.filter(pk=self.bill.pk).update(bill_total=total, status="entered", payment_date=None)
            if allowed:
                self.assertTrue(self.give()[1])
            else:
                self.refusal(self.give)
                self.refusal(bills.mark_paid, self.bill, self.accounts, PAID, TODAY)
                self.assertEqual((self.fresh().payment_date, self.fresh().status), (None, "entered"))

    def test_mark_paid_without_a_date_still_works_with_a_difference(self):
        Invoice.objects.filter(pk=self.bill.pk).update(bill_total=D("1"))
        self.assertEqual(bills.mark_paid(self.bill, self.accounts).payment_date, None)

    def test_days_that_cannot_be(self):
        self.assertIn("before the bill date 10-12-2026", self.refusal(self.give, day=DAY(2026, 12, 9)))
        self.assertIn("future", self.refusal(self.give, day=DAY(2026, 12, 13)))
        for day in (DAY(2026, 12, 10), DAY(2026, 12, 12)):
            self.assertTrue(self.give(day=day)[1])
        for text in ("", None, "11-12-2026", "x", "2026-02-30"):
            self.refusal(bills.payment_day, text)

    def test_an_open_change_request_holds_it(self):
        house = self.bill.lines.first().houses.first()
        from invoices import requests
        requests.ask_change(self.accounts, self.bill, {"house": house.household_uuid, "what": "sponsor", "asked_value": "Other", "note": "x"})
        self.assertIn("still open", self.refusal(self.give))

    def test_trial_draft_and_cancelled_bills_never_get_one(self):
        for fields in ({"is_practice": True, "status": "entered"}, {"status": "draft"}, {"status": "cancelled"}):
            bill = self.copied("X{}".format(len(fields)) + fields["status"], source="page", **fields)
            self.refusal(self.give, bill)
            self.assertIsNone(self.fresh(bill).payment_date)

    def test_copied_bills(self):
        self.assertTrue(self.give(self.copied())[1])
        entered = self.copied("OLD/2", status="entered")
        self.assertIn("old screen", self.refusal(self.give, entered))
        CitySetting.objects.update_or_create(city=self.city, defaults={"stage": NEW_ONLY})
        self.assertEqual(self.give(entered)[0].status, "paid")

    def test_money_is_counted_once_in_the_month_of_the_payment_date(self):
        Invoice.objects.filter(pk=self.bill.pk).update(bill_date=DAY(2026, 10, 5))
        bill = bills.set_payment_date(self.bill, self.accounts, DAY(2026, 11, 20), today=TODAY)[0]
        self.assertEqual(dashboard.paid_day(bill), DAY(2026, 11, 20))
        months = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)["months"]
        self.assertEqual([(row["label"], row["paid"]) for row in months if row["paid"]], [("Nov", bill.bill_total)])


class DateMeansPaidTests(MarksCase):
    """No way leaves a payment date on a bill that is not paid."""

    def check(self, bill, status, day=None):
        bill = self.fresh(bill)
        self.assertEqual((bill.status, bill.payment_date), (status, day))
        self.assertFalse(Invoice.objects.exclude(payment_date=None).exclude(status="paid").exists())
        return bill

    def test_single_correction_and_out_of_paid(self):
        bills.set_payment_date(self.bill, self.accounts, PAID, today=TODAY)
        self.check(self.bill, "paid", PAID)
        bills.set_payment_date(self.bill, self.accounts, TODAY, "Bank statement", today=TODAY)
        bill = self.check(self.bill, "paid", TODAY)
        bills.take_out_of_paid(bill, self.admin, "Paid against the wrong bill")
        bill = self.check(self.bill, "entered")
        self.assertIn("payment date 12-12-2026 removed", marks.event_text(bill.events.get(kind="unpaid")))

    def test_bulk(self):
        other = self.copied("B/2", status="entered", source="page")
        self.assertEqual(marks.mark_many(self.accounts, [self.bill.pk, other.pk], marks.PAYMENT, "2026-12-11")[0], 2)
        for bill in (self.bill, other):
            self.check(bill, "paid", PAID)

    def test_a_cancelled_paid_bill_loses_its_date_and_the_history_keeps_it(self):
        bill = bills.set_payment_date(self.bill, self.accounts, PAID, today=TODAY)[0]
        bills.cancel(bill, self.admin, "Entered against the wrong vendor")
        bill = self.check(self.bill, "cancelled")
        self.assertEqual(marks.event_text(bill.events.get(kind="cancelled")),
                         "payment date 11-12-2026 removed. Entered against the wrong vendor")
        self.assertEqual(marks.badges(bill), [])

    def test_a_refused_date_leaves_the_bill_not_paid(self):
        Invoice.objects.filter(pk=self.bill.pk).update(bill_total=D("1"))
        self.refusal(bills.set_payment_date, self.bill, self.accounts, PAID, today=TODAY)
        self.check(self.bill, "entered")


class BadgeTests(MarksCase):
    def tones(self, bill):
        return [badge["tone"] for badge in marks.badges(self.fresh(bill))]

    def test_every_state(self):
        self.assertEqual(marks.badges(self.bill), [{"tone": "unpaid", "text": "Not paid"}, {"tone": "missing", "text": "Paper bill not collected"}])
        bills.set_payment_date(self.bill, self.accounts, PAID, today=TODAY)
        self.assertEqual(marks.badges(self.fresh()), [{"tone": "paid", "text": "Paid 11-12-2026"}, {"tone": "missing", "text": "Paper bill not collected"}])
        bills.set_collected(self.bill, self.accounts, True)
        self.assertEqual(self.tones(self.bill), ["paid", "quiet"])
        self.assertIn("Paper bill collected ", marks.badges(self.fresh())[1]["text"])
        self.assertEqual(marks.badges(self.copied())[0]["text"], "Paid")
        self.assertEqual(self.tones(self.copied("TR/1", status="entered", source="page", is_practice=True)), ["unpaid", "missing"])
        for status in ("draft", "cancelled"):
            self.assertEqual(self.tones(self.copied(status, status=status, source="page")), [])

    def test_the_pages_show_them(self):
        bills.set_payment_date(self.bill, self.accounts, PAID, today=TODAY)
        old = self.copied()
        self.client.force_login(self.accounts)
        pages = [self.client.get(reverse("invoices:bills"), {"city": self.city.id, "status": ""}),
                 self.client.get(reverse("invoices:vendor", args=[self.vendor.id]), {"tab": "bills"}),
                 self.client.get(reverse("invoices:invoice", args=[self.bill.pk]))]
        for page in pages:
            self.assertContains(page, '<span class="inv-badge inv-badge--paid">Paid 11-12-2026</span>')
            self.assertContains(page, 'inv-badge--missing">Paper bill not collected</span>')
        for page in pages[:2]:
            self.assertContains(page, '<tr class="is-paid">', count=2)
        self.assertContains(self.client.get(reverse("invoices:invoice", args=[old.pk])), '<span class="inv-badge inv-badge--paid">Paid</span>')

    def test_a_mark_answers_with_the_new_badges(self):
        self.client.force_login(self.accounts)
        answer = self.client.post(reverse("invoices:marks_json", args=[self.bill.pk]), json.dumps({"action": "collected"}), content_type="application/json")
        self.assertEqual([badge["tone"] for badge in answer.json()["invoice"]["marks"]["badges"]], ["unpaid", "quiet"])


class NoteTests(MarksCase):
    def test_notes_on_every_status_newest_first(self):
        bills.add_note(self.bill, self.accounts, "  First\r\nline  ")
        bills.mark_paid(self.bill, self.accounts)
        bills.add_note(self.bill, self.accounts, "रिक्त जागा")
        bills.cancel(self.bill, self.admin, "Entered against the wrong vendor")
        bills.add_note(self.bill, self.admin, "After cancelling")
        self.assertEqual([note["text"] for note in marks.panel(self.fresh())["notes"]],
                         ["After cancelling", "रिक्त जागा", "First\nline"])

    def test_length_and_hidden_characters(self):
        for text in ("", "  \n", None, "\u200b\u200d", "x" * 1001, "\x00"):
            self.refusal(bills.add_note, self.bill, self.accounts, text)
        self.assertEqual(bills.add_note(self.bill, self.accounts, "a\x00b\ud800\u202ec").comment, "abc")
        self.assertEqual(len(bills.add_note(self.bill, self.accounts, "x" * 1000).comment), 1000)

    def test_a_trial_bill_with_marks_can_be_deleted(self):
        trial = self.copied("TR/1", status="entered", source="page", is_practice=True)
        bills.add_note(trial, self.accounts, "Compare with the old bill")
        bills.set_collected(trial, self.accounts, True)
        bills.delete_trial(trial, self.accounts)
        self.assertEqual(DeletedTrialBill.objects.count(), 1)
        self.assertIn("deleted meanwhile", self.refusal(bills.add_note, trial, self.accounts, "late"))


class MarksPageTests(MarksCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts)

    def post(self, bill=None, **data):
        return self.client.post(reverse("invoices:marks_json", args=[(bill or self.bill).pk]), json.dumps(data), content_type="application/json")

    def test_one_bill(self):
        self.assertTrue(self.post(action="collected").json()["invoice"]["marks"]["collected"])
        self.assertEqual(self.post(action="note", text="<b>x</b>").json()["invoice"]["marks"]["notes"][0]["text"], "<b>x</b>")
        answer = self.post(action="payment", day=str(self.bill.bill_date)).json()["invoice"]
        self.assertEqual((answer["status"], answer["marks"]["payment_date"]), ("paid", "2026-12-10"))
        self.assertEqual(self.post(action="unpaid", reason="Wrong bill was marked").status_code, 403)
        self.assertEqual(self.post(action="no_payment").json()["invoice"]["marks"]["payment_date"], "")
        for data in ({}, {"action": "x"}, {"action": "payment"}, {"action": "payment", "day": ["a"]}, {"action": "note", "text": 5 * [""] and ""}):
            self.assertEqual(self.post(**data).status_code, 400, data)
        history = self.client.get(reverse("invoices:history_json", args=[self.bill.pk])).json()["events"]
        self.assertEqual(history[1]["comment"], "payment date 10-12-2026")

    def test_only_accounts_of_the_city_and_only_post(self):
        address = reverse("invoices:marks_json", args=[self.bill.pk])
        self.assertEqual(self.client.get(address).status_code, 405)
        other = make_user("other", "Account")
        other.groups.add(Group.objects.get_or_create(name="Pune")[0])
        self.client.force_login(other)
        self.assertEqual(self.post(action="collected").status_code, 403)
        self.client.force_login(make_user("data", "Data"))
        self.assertEqual(self.post(action="collected").status_code, 403)
        self.client.logout()
        self.assertEqual(self.post(action="collected").status_code, 401)

    def test_both_bill_pages_carry_the_panel_and_escape_the_notes(self):
        copied = self.copied()
        for bill in (self.bill, copied):
            bills.add_note(bill, self.accounts, "</script><script>alert(1)</script>")
            page = self.client.get(reverse("invoices:invoice", args=[bill.pk]))
            self.assertContains(page, 'id="inv-marks"')
            self.assertContains(page, "invoices/marks.js")
            self.assertNotContains(page, "</script><script>alert(1)")
        self.assertContains(self.client.get(reverse("invoices:worksheet", args=[self.vendor.id])), 'id="mk-data"')


class ManyBillsTests(MarksCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts)

    def mark(self, chosen, action="collected", **data):
        answer = self.client.post(reverse("invoices:bill_marks"), dict(
            {"city": self.city.id, "bill": [getattr(bill, "pk", bill) for bill in chosen], "action": action}, **data))
        said = [str(message) for message in get_messages(answer.wsgi_request)]
        self.client.get(reverse("invoices:bills"), {"city": self.city.id, "status": ""})     # shows and clears them
        return answer, said

    def test_one_refused_bill_does_not_stop_the_others(self):
        good, gap = self.copied("OLD/1"), self.copied("OLD/2", bill_total=D("110"))
        answer, said = self.mark([gap, good, self.bill], "payment", day="2026-12-10")
        self.assertEqual([self.fresh(bill).payment_date for bill in (gap, good, self.bill)], [None, DAY(2026, 12, 10), DAY(2026, 12, 10)])
        self.assertEqual(said[0], "Payment date set: 2 bills.")
        self.assertIn("OLD/2 (Shree Sai Krupa Enterprises): the vendor bill total differs from the system total by ₹10.00", said[1])

    def test_many_never_change_a_date_that_is_there(self):
        bill = self.copied(payment_date=DAY(2026, 12, 5))
        said = self.mark([bill], "payment", day="2026-12-10")[1]
        self.assertIn("already has the payment date 05-12-2026", said[0])
        self.assertEqual(self.mark([bill], "payment", day="2026-12-05")[1], ["Payment date set: 0 bills. 1 already so."])
        self.assertEqual(self.fresh(bill).payment_date, DAY(2026, 12, 5))

    def test_collected_and_not_collected(self):
        self.mark([self.bill, self.copied()])
        self.assertEqual(Invoice.objects.exclude(collected_on=None).count(), 2)
        self.mark([self.bill], "uncollect")
        self.assertIsNone(self.fresh().collected_on)

    def test_back_to_the_same_list_and_nowhere_else(self):
        answer = self.mark([self.bill], vendor=self.vendor.id, source="new", cycle="fy-2026-27", page="2", next="https://evil.example/")[0]
        self.assertEqual(answer["Location"], "/invoices/bills/?source=new&vendor={}&cycle=fy-2026-27&city={}&page=2".format(
            self.vendor.id, self.city.id))
        self.assertEqual(self.mark([self.bill], city="//evil")[0]["Location"], "/invoices/bills/?status=")

    def test_what_cannot_be_read_changes_nothing(self):
        for chosen, action, data in (([], "collected", {}), ([self.bill], "x", {}), ([self.bill], "payment", {}), ([self.bill], "payment", {"day": "x"}),
                                     (range(1, 202), "collected", {}), (["x", "99999999999", "-1"], "collected", {})):
            self.assertEqual(len(self.mark(chosen, action, **data)[1]), 1)
        self.assertEqual(self.kinds(), ["created"])

    def test_bills_of_another_city_are_refused(self):
        from avni.tests.support import make_city
        pune = sanitation_city(make_city("Pune"))
        bill = self.copied("P/1", vendor=make_vendor(pune, "Pune vendor"))
        said = self.mark([bill, self.bill])[1]
        self.assertEqual(said, ["Paper bill collected: 1 bill.", "Not done for a ticked bill: not a bill of your cities."])
        self.assertIsNone(self.fresh(bill).collected_on)

    def test_signed_out_get_and_wrong_group(self):
        self.assertEqual(self.client.get(reverse("invoices:bill_marks")).status_code, 405)
        self.client.force_login(make_user("data", "Data"))
        self.assertEqual(self.mark([self.bill])[0].status_code, 403)


class AllBillsTests(MarksCase):
    def setUp(self):
        super().setUp()
        self.old = self.copied(bill_date=DAY(2026, 6, 1))
        self.trial = self.copied("TR/1", status="entered", source="page", is_practice=True)
        self.client.force_login(self.accounts)

    def page(self, **query):
        return self.client.get(reverse("invoices:bills"), dict({"city": self.city.id}, **query))

    def numbers(self, **query):
        return sorted(bill.bill_number for bill in self.page(**query).context["page"])

    def test_filters(self):
        bills.set_collected(self.old, self.accounts, True)
        bills.set_payment_date(self.bill, self.accounts, PAID, today=TODAY)
        for query, numbers in (
                ({"source": "new"}, ["SK/412", "TR/1"]), ({"source": "page"}, ["SK/412"]), ({"source": "copied"}, ["OLD/1"]),
                ({"paper": "yes"}, ["OLD/1"]), ({"paper": "no"}, ["SK/412", "TR/1"]), ({"payment": "given"}, ["SK/412"]),
                ({"payment": "none"}, ["OLD/1", "TR/1"]), ({"payment": "undated"}, ["OLD/1"]), ({"status": "paid"}, ["OLD/1", "SK/412"]),
                ({"month": "2026-06"}, ["OLD/1"]), ({"fy": "2026-27"}, ["OLD/1", "SK/412", "TR/1"]), ({"fy": "2025-26"}, []),
                ({"cycle": "custom", "from": "2026-12-01"}, ["SK/412", "TR/1"]), ({"q": "415"}, ["SK/412"]), ({"q": "sk/4"}, ["SK/412"]),
                ({"vendor": self.navkar.id}, []), ({"vendor": self.vendor.id, "source": "new"}, ["SK/412", "TR/1"])):
            self.assertEqual(self.numbers(**query), numbers, query)

    def test_what_a_row_says(self):
        bills.add_note(self.bill, self.accounts, "Older note")
        bills.add_note(self.bill, self.accounts, "<i>Newest</i> note")
        Invoice.objects.filter(pk=self.old.pk).update(bill_total=D("90"))
        page = self.page(status="")
        self.assertContains(page, "&lt;i&gt;Newest&lt;/i&gt; note")
        self.assertContains(page, "2 notes")
        self.assertNotContains(page, "Older note")
        self.assertContains(page, "difference -₹10.00", count=1)

    def test_the_filters_agree_with_the_badges(self):
        paid = bills.set_payment_date(self.copied("P/1"), self.accounts, PAID, today=TODAY)[0]
        bills.set_collected(paid, self.accounts, True)
        bills.set_collected(self.trial, self.accounts, True)
        for status in ("draft", "cancelled"):
            self.copied(status, status=status, source="page")
        found = {bill.bill_number: [badge["tone"] for badge in marks.badges(bill)] for bill in dashboard.of_city(self.city)}
        for query, tone in (({"status": "paid"}, "paid"), ({"status": "entered"}, "unpaid"), ({"paper": "no"}, "missing"), ({"paper": "yes"}, "quiet")):
            numbers = sorted(number for number, tones in found.items() if tone in tones)
            self.assertTrue(numbers)
            self.assertEqual(self.numbers(**query), numbers, query)
        self.assertEqual(self.numbers(payment="given"), ["P/1"])

    def test_the_filters_come_back_and_a_link_beats_them(self):
        self.page(source="new", vendor=self.vendor.id, paper="no", month="2026-12")
        answer = self.page()
        self.assertEqual(answer["Location"], "/invoices/bills/?source=new&vendor={}&paper=no&cycle=custom&from=2026-12-01&to=2026-12-31&city={}".format(
            self.vendor.id, self.city.id))
        self.assertEqual(self.numbers(source="copied"), ["OLD/1"])
        self.page(status="")
        self.assertEqual(self.page().status_code, 200)

    def test_a_remembered_vendor_of_another_city_is_dropped(self):
        self.page(vendor=self.vendor.id, source="new")
        from avni.tests.support import make_city
        pune = sanitation_city(make_city("Pune"))
        self.accounts.groups.add(Group.objects.get_or_create(name="Pune")[0])
        answer = self.client.get(reverse("invoices:bills"), {"city": pune.id})
        self.assertEqual(answer["Location"], "/invoices/bills/?source=new&city={}".format(pune.id))

    def test_paging_keeps_the_filters(self):
        for number in range(55):
            self.copied("M/{}".format(number))
        page = self.page(source="copied", q="M/")
        self.assertContains(page, "source=copied&amp;q=M%2F&amp;page=2")
        self.assertEqual(len(self.page(source="copied", q="M/", page=2).context["page"]), 5)

    def test_no_query_per_row(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def queries():
            self.page(status="")
            with CaptureQueriesContext(connection) as found:
                self.page(status="")
            return len(found)

        bills.add_note(self.bill, self.accounts, "One")
        few = queries()
        for number in range(20):
            bill = self.copied("M/{}".format(number), collected_on=self.old.created_on, collected_by=self.accounts)
            bills.add_note(bill, self.accounts, "Note")
        self.assertEqual(queries(), few)

    def test_the_vendor_buttons_lead_to_the_new_forms_bills(self):
        link = "/invoices/bills/?city={}&amp;vendor={}&amp;source=new".format(self.city.id, self.vendor.id)
        self.assertContains(self.client.get(reverse("invoices:new"), {"city": self.city.id}), link)
        self.assertContains(self.client.get(reverse("invoices:vendor", args=[self.vendor.id]), {"tab": "bills"}), link)

    def test_the_fast_list_holds_the_same_bills(self):
        for bill in (self.old, self.trial):
            self.assertFalse(bill.lines.exists())
        self.assertEqual(set(dashboard.of_city(self.city)), set(dashboard.in_city(Invoice.objects.all(), self.city)))


class CopyKeepsMarksTests(CopyCase):
    def setUp(self):
        super().setUp()
        OldInvoice.objects.filter(invoice_number="K1").update(paid=True)
        self.copy()
        self.old_bill = OldInvoice.objects.get(invoice_number="K1")
        self.bill = Invoice.objects.get(old_id=self.old_bill.pk)
        total = float(self.bill.system_total)
        OldInvoice.objects.filter(pk=self.old_bill.pk).update(total=total, final_total=total, roundoff=0)
        self.copy()
        self.old_bill.refresh_from_db()
        self.bill.refresh_from_db()
        bills.set_collected(self.bill, self.admin, True)
        bills.add_note(self.bill, self.admin, "Ask for the original")
        self.day = self.bill.bill_date + datetime.timedelta(days=3)
        bills.set_payment_date(self.bill, self.admin, self.day)

    def again(self, **fields):
        OldInvoice.objects.filter(pk=self.old_bill.pk).update(**fields)
        report = self.copy()
        self.assertEqual(([row["number"] for row in report.updated], report.conflicts, report.failed), (["K1"], [], []))
        self.bill.refresh_from_db()
        return report

    def test_marks_survive_a_copy_and_are_no_conflict(self):
        self.assertFalse(copying.touched(self.bill))
        self.assertEqual(len(self.copy().unchanged), 10)
        self.again(challan_number="C-77")
        self.assertEqual((self.bill.payment_date, self.bill.collected_by, bool(self.bill.collected_on)), (self.day, self.admin, True))
        self.assertEqual(marks.panel(self.bill)["notes"][0]["text"], "Ask for the original")

    def test_a_date_goes_when_the_old_bill_is_no_longer_paid(self):
        report = self.again(paid=False)
        self.assertEqual((self.bill.status, self.bill.payment_date, bool(self.bill.collected_on)), ("entered", None, True))
        event = self.bill.events.filter(kind="payment").last()
        self.assertEqual((event.after["payment_date"], event.comment), ("", "Removed by the copy: the bill is no longer paid in the old screen"))
        self.assertIn("K1", copying.summary_lines(report)[-1])

    def test_a_date_goes_when_the_old_totals_differ_now(self):
        self.again(final_total=self.old_bill.final_total + 50)
        self.assertEqual((self.bill.status, self.bill.payment_date), ("paid", None))

    def test_a_date_goes_when_the_bill_date_moves_past_it(self):
        self.again(invoice_date=self.day + datetime.timedelta(days=1))
        self.assertIsNone(self.bill.payment_date)

    def test_no_recopy_leaves_a_date_on_a_bill_that_is_not_paid(self):
        for fields in ({"paid": False}, {"paid": True}, {"paid": False}):
            self.again(**fields)
            self.assertFalse(Invoice.objects.exclude(payment_date=None).exclude(status="paid").exists())

    def test_a_dry_run_changes_nothing(self):
        InvoiceItems.objects.filter(invoice=self.old_bill).update(rate=9.0)
        self.copy(apply=False)
        self.bill.refresh_from_db()
        self.assertEqual(self.bill.payment_date, self.day)
