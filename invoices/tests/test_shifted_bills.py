"""A bill follows a shift: house 43 was billed, its Phase 1 went to house 161, and the bill then names 161 for the same money."""

import datetime

from django.contrib.auth.models import Group
from django.test import override_settings
from django.urls import reverse

from invoices import bills, copying, shifted_bills
from invoices.models import BOTH, Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine, ShiftedBill
from invoices.tests.avni_support import DAY
from invoices.tests.support import make_user
from invoices.tests.test_extra_material_bills import KRUPA, D, ExtraCase, shift_note
from invoices.tests.test_switch import set_switch
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems, MaterialType
from mastersheet.models import Vendor as OldVendor
from survey.models import Answer


class BillCase(ExtraCase):
    def setUp(self):
        super().setUp()
        self.saved = self.bill("ch-orig")
        self.before = self.money()

    def follow(self):
        return shifted_bills.follow(self.slum)

    def houses(self):
        return sorted(set(InvoiceHouse.objects.filter(line__invoice=self.saved).values_list("household_number", "shifted_from")))

    def money(self):
        bill = Invoice.objects.get(pk=self.saved.pk)
        return bill.bill_total, bill.system_total, bill.status, sorted(InvoiceHouse.objects.filter(line__invoice=bill).values_list("quantity", "share", "charges_share"))

    def flag(self, **fields):
        return ShiftedBill.objects.get(**fields)

    def paid(self):
        Invoice.objects.filter(pk=self.saved.pk).update(status="paid")
        self.before = self.money()


class NewBillTests(BillCase):
    def test_the_house_changes_and_the_money_does_not(self):
        self.shift()
        self.follow()
        self.assertEqual(self.houses(), [("161", "43")])
        self.assertEqual(self.money(), self.before)
        row = InvoiceHouse.objects.filter(line__invoice=self.saved).first()
        self.assertEqual((row.household_key, row.household_uuid), ("161", "hh-161"))
        record = self.flag()
        self.assertEqual((record.state, record.giver_number, record.receiver_number, record.shifted_on, record.told),
                         ("changed", "43", "161", DAY(2026, 12, 8), ""))
        event = InvoiceEvent.objects.filter(invoice=self.saved).last()
        self.assertEqual((event.kind, event.user), ("shifted", None))
        self.assertIn("Phase 1 of house 43 was shifted to house 161 on 08-Dec-2026", event.comment)

    def test_it_is_not_billed_again_and_the_bill_opens_without_a_question(self):
        self.shift()
        self.follow()
        self.assertEqual(self.got(self.draft("ch-orig")), [])
        again = self.draft("ch-orig", invoice=Invoice.objects.get(pk=self.saved.pk), bill_number="B/1")
        self.assertEqual((self.got(again), again["moved"]), ([("201", "161", D(130))], []))

    def test_a_second_run_changes_nothing(self):
        self.shift()
        self.follow()
        events = InvoiceEvent.objects.count()
        self.assertEqual(self.follow(), [])
        self.assertEqual((InvoiceEvent.objects.count(), ShiftedBill.objects.count()), (events, 1))

    def test_it_waits_while_the_challan_still_names_the_first_house(self):
        self.gave(self.giver, "hh-161")
        self.follow()
        self.assertEqual((self.houses(), self.flag().state), ([("43", "")], "challan"))
        self.assertIn("challan 201 still names house 43", self.flag().reason)
        self.served(self.original, "hh-161")
        self.follow()
        self.assertEqual((self.houses(), self.flag().state), ([("161", "43")], "changed"))

    def test_the_sponsor_is_the_one_of_the_house_that_has_the_material(self):
        InvoiceHouse.objects.filter(line__invoice=self.saved).update(sponsor=None, sponsor_project=None, avni_sponsor_name="")
        self.shift()
        self.follow()
        row = InvoiceHouse.objects.filter(line__invoice=self.saved).first()
        self.assertEqual((row.sponsor, row.sponsor_project, row.avni_sponsor_name), (self.hdfc, self.project, "HDFCLife"))

    def test_a_quantity_typed_for_the_house_goes_with_it(self):
        Invoice.objects.filter(pk=self.saved.pk).update(typed_quantities={"hh-43:7": {"quantity": "2", "reason": "More"}})
        self.shift()
        self.follow()
        self.assertEqual(list(Invoice.objects.get(pk=self.saved.pk).typed_quantities), ["hh-161:7"])

    def test_material_that_moved_on_once_more(self):
        self.shift()
        self.household("hh-162", "162")
        last = self.tracking("hh-162", bricks=130, cement=None, kit="Other")
        self.answer(last, "Shifted material (locked)", text=shift_note(("hh-161", "161")))
        self.gave(self.receiver, "hh-162")
        self.served(self.original, "hh-162")
        self.follow()
        self.assertEqual(self.houses(), [("162", "161")])

    def test_trial_and_cancelled_bills_are_left_alone(self):
        self.shift()
        for change in ({"is_practice": True}, {"is_practice": False, "status": "cancelled"}):
            Invoice.objects.filter(pk=self.saved.pk).update(**change)
            self.assertEqual(self.follow(), [])
        self.assertEqual(self.houses(), [("43", "")])

    def test_shifts_from_before_the_first_day_are_left_alone(self):
        self.shift()
        for first in ("2026-12-09", None):
            with override_settings(SHIFTED_BILLS_FROM=first):
                self.assertEqual(self.follow(), [])
        self.assertEqual(self.houses(), [("43", "")])

    def test_the_first_houses_own_new_material_stays(self):
        self.shift()
        InvoiceLine.objects.filter(invoice=self.saved).update(challan_uuid="ch-later", challan_date=DAY(2026, 12, 12))
        self.assertEqual(self.follow(), [])
        self.assertEqual(self.houses(), [("43", "")])

    def test_extra_material_of_the_first_house_stays(self):
        for row in InvoiceHouse.objects.filter(line__invoice=self.saved):
            row.verified_at_save = {"extra": {"key": "2026-12-09", "day": "2026-12-09"}}
            row.save()
        self.shift()
        self.assertEqual(self.follow(), [])


class APersonDecidesTests(BillCase):
    def waits(self, text):
        self.follow()
        self.assertEqual((self.houses(), self.flag().state), ([("43", "")], "check"))
        self.assertIn(text, self.flag().reason)

    def test_a_phase_split_over_two_houses(self):
        self.household("hh-162", "162")
        self.gave(self.giver, "hh-161", "hh-162")
        self.served(self.original, "hh-161", "hh-162")
        self.waits("went to houses 161 and 162")

    def test_the_second_house_is_on_a_bill_already(self):
        line = InvoiceLine.objects.filter(invoice=self.saved).first()
        other = Invoice.objects.create(vendor=self.vendor, bill_number="B/9", bill_date=DAY(2026, 12, 7), status="entered",
                                       created_by=self.accounts_user(), modified_by=self.accounts_user())
        InvoiceHouse.objects.create(line=InvoiceLine.objects.create(invoice=other, material=line.material, slum=self.slum, phase="p1",
                                    source="challan", rate=1, gst_percent=0), slum=self.slum, household_number="161",
                                    material=line.material, phase="p1", quantity=1, qty_source="avni")
        self.shift()
        self.waits("House 161 is already on bill B/9")

    def test_a_date_that_does_not_fit(self):
        InvoiceLine.objects.filter(invoice=self.saved).update(challan_uuid="other", challan_date=DAY(2026, 11, 10))
        self.shift()
        self.waits("cannot be told")


class PaidBillTests(BillCase):
    def setUp(self):
        super().setUp()
        self.paid()
        self.shift()
        self.follow()

    def test_it_changes_by_itself_and_stays_paid(self):
        self.assertEqual((self.houses(), self.money()), ([("161", "43")], self.before))
        self.assertEqual(self.before[2], "paid")
        self.assertEqual((self.flag().state, self.flag().changed_by, InvoiceEvent.objects.last().kind), ("changed", None, "shifted"))

    def test_a_doubtful_one_still_waits_for_a_person(self):
        InvoiceHouse.objects.filter(line__invoice=self.saved).update(household_number="43", household_key="43", household_uuid="hh-43", shifted_from="")
        InvoiceLine.objects.filter(invoice=self.saved).update(challan_uuid="other", challan_date=DAY(2026, 11, 10))
        self.follow()
        self.assertEqual((self.houses(), self.flag().state), ([("43", "")], "check"))

    def test_the_first_house_can_be_put_back_and_it_stays_paid(self):
        self.kept(self.giver)
        Answer.objects.filter(record=self.receiver, question__name="Shifted material (locked)").delete()
        self.served(self.original, "hh-43")
        self.follow()
        with self.assertRaises(bills.Refused):
            shifted_bills.put_back(self.flag(), make_user("elsewhere", "Account"))
        shifted_bills.put_back(self.flag(), self.accounts_user())
        self.assertEqual((self.houses(), self.money()), ([("43", "")], self.before))


class TakenBackTests(BillCase):
    def setUp(self):
        super().setUp()
        self.shift()
        self.follow()
        self.kept(self.giver)
        Answer.objects.filter(record=self.receiver, question__name="Shifted material (locked)").delete()
        self.served(self.original, "hh-43")
        self.follow()

    def test_it_is_said_and_not_reversed_by_itself(self):
        self.assertEqual((self.houses(), self.flag().state), ([("161", "43")], "taken_back"))

    def test_accounts_put_the_first_house_back(self):
        shifted_bills.put_back(self.flag(), self.accounts_user())
        self.assertEqual((self.houses(), self.money(), self.flag().state), ([("43", "")], self.before, "put_back"))
        self.follow()
        self.assertEqual(self.flag().state, "put_back")

    def test_the_same_shift_again(self):
        shifted_bills.put_back(self.flag(), self.accounts_user())
        self.answer(self.receiver, "Shifted material (locked)", text=shift_note(("hh-43", "43")))
        self.shift()
        self.follow()
        self.assertEqual((self.houses(), self.flag().state), ([("161", "43")], "changed"))


class OldScreenBillTests(ExtraCase):
    def setUp(self):
        super().setUp()
        set_switch(BOTH)
        self.user = self.admin
        self.old_vendor = OldVendor.objects.create(name="Krupa old", city=self.city)
        type(self.vendor).objects.filter(pk=self.vendor.pk).update(old_vendor=self.old_vendor)
        self.old = OldInvoice.objects.create(vendor=self.old_vendor, invoice_number="OLD/5", invoice_date=DAY(2026, 12, 6),
                                             total=300, final_total=300, created_by=self.user, modified_by=self.user)
        kind = MaterialType.objects.create(name="Bricks 2", display_flag=True, display_order=1)
        self.item = InvoiceItems.objects.create(invoice=self.old, material_type=kind, slum=self.slum, phase="1", household_numbers=[43, 99],
                                                quantity=1, unit="3", rate=150, tax=0, total=300, created_by=self.user, modified_by=self.user)
        door = MaterialType.objects.create(name="Door Phase-3", display_flag=True, display_order=2)
        self.door = InvoiceItems.objects.create(invoice=self.old, material_type=door, slum=self.slum, phase="3", household_numbers=[43],
                                                quantity=1, unit="3", rate=0, tax=0, total=0, created_by=self.user, modified_by=self.user)
        self.copy()
        self.shift()

    def copy(self):
        return copying.copy_all(self.user, apply=True, today=DAY(2026, 12, 18))

    def rows(self, phase="p1"):
        return sorted(InvoiceHouse.objects.filter(line__invoice__source="copied", phase=phase).values_list("household_number", "shifted_from"))

    def test_both_the_old_bill_and_its_copy_name_the_new_house(self):
        shifted_bills.follow(self.slum)
        self.item.refresh_from_db()
        self.door.refresh_from_db()
        self.assertEqual((self.item.household_numbers, self.door.household_numbers), ([161, 99], [43]))
        self.assertEqual((self.rows(), self.rows("p3")), ([("161", "43"), ("99", "")], [("43", "")]))
        self.assertEqual(ShiftedBill.objects.get().state, "changed")
        self.assertEqual(self.got(self.draft("ch-orig")), [])

    def test_the_next_copy_leaves_it(self):
        shifted_bills.follow(self.slum)
        self.assertEqual(len(self.copy().unchanged), 1)

    def test_a_later_change_in_the_old_screen_keeps_where_it_came_from(self):
        shifted_bills.follow(self.slum)
        OldInvoice.objects.filter(pk=self.old.pk).update(transport_charges=10, final_total=310)
        report = self.copy()
        self.assertEqual((len(report.updated), len(report.conflicts)), (1, 0))
        self.assertEqual(self.rows(), [("161", "43"), ("99", "")])

    def test_a_paid_one_changes_on_both_and_stays_paid(self):
        OldInvoice.objects.filter(pk=self.old.pk).update(paid=True)
        self.copy()
        shifted_bills.follow(self.slum)
        self.item.refresh_from_db()
        self.assertEqual((Invoice.objects.get(old_id=self.old.pk).status, OldInvoice.objects.get(pk=self.old.pk).paid), ("paid", True))
        self.assertEqual((self.item.household_numbers, self.rows()[0]), ([161, 99], ("161", "43")))


class PagesTests(BillCase):
    def setUp(self):
        super().setUp()
        self.person = self.accounts_user()
        self.client.force_login(self.person)

    def test_the_bill_the_list_and_the_filter_show_it(self):
        self.shift()
        self.follow()
        page = self.client.get(reverse("invoices:invoice", args=[self.saved.pk]))
        self.assertContains(page, "Phase 1 of house 43 was shifted to house 161 on 08-Dec-2026")
        bills_page = self.client.get(reverse("invoices:bills"), {"city": self.city.pk, "shifted": "yes"})
        self.assertContains(bills_page, "House changed")
        self.assertEqual([bill.pk for bill in bills_page.context["page"]], [self.saved.pk])
        none = self.client.get(reverse("invoices:bills"), {"city": self.city.pk, "shifted": "waits"})
        self.assertEqual(len(none.context["page"]), 0)

    def test_put_back_from_the_page(self):
        self.shift()
        self.follow()
        self.kept(self.giver)
        Answer.objects.filter(record=self.receiver, question__name="Shifted material (locked)").delete()
        self.served(self.original, "hh-43")
        self.follow()
        self.assertContains(self.client.get(reverse("invoices:invoice", args=[self.saved.pk])), "Put house 43 back")
        self.assertContains(self.client.get(reverse("invoices:dashboard"), {"city": self.city.pk}), "1 bill waits for a house change")
        address = reverse("invoices:bill_shift", args=[self.saved.pk, self.flag().pk])
        self.assertEqual(self.client.get(address).status_code, 405)
        self.client.post(address)
        self.assertEqual(self.houses(), [("43", "")])
