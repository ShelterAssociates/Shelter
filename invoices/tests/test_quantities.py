from decimal import Decimal as D

from django.urls import reverse

from invoices import bills, requests
from invoices.models import BillEntrySwitch, InvoiceHouse, QuantityReason, TRIAL, BOTH
from invoices.tests.test_dashboard import TODAY, DashboardCase

REASON = "Paper bill shows a different quantity"


class TypedQuantityTests(DashboardCase):
    def navkar_form(self, quantities=None, **fields):
        return self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}], quantities=quantities or {}, **fields)

    def key(self, material):
        return "hh-1:{}".format(material.pk)

    def line(self, draft, material):
        return next(line for line in draft["lines"] if line["material"] == material)

    def test_a_kit_quantity_changes_with_a_reason(self):
        draft = bills.build(self.navkar_form({self.key(self.pan): {"quantity": "3", "reason": REASON}}), self.accounts, today=TODAY)
        house = self.line(draft, self.pan)["houses"][0]
        self.assertEqual((house["quantity"], house["qty_source"], house["kit_quantity"], house["change_reason"]),
                         (D("3"), "typed", D("1.000"), REASON))
        self.assertEqual(self.line(draft, self.pan)["figures"].quantity, D("3"))
        a26 = [remark for remark in draft["remarks"] if remark.code == "A26"]
        self.assertEqual(len(a26), 1)
        self.assertIn("changed from kit 1 to 3", a26[0].text)

    def test_no_reason_is_refused(self):
        for reason in ("", "abc"):
            with self.assertRaises(bills.Refused) as refused:
                bills.build(self.navkar_form({self.key(self.pan): {"quantity": "3", "reason": reason}}), self.accounts, today=TODAY)
            self.assertIn("reason", refused.exception.message)

    def test_bad_quantities_are_refused(self):
        for quantity in ("-1", "1.2345", "abc", "1e3"):
            with self.assertRaises(bills.Refused):
                bills.build(self.navkar_form({self.key(self.pan): {"quantity": quantity, "reason": REASON}}), self.accounts, today=TODAY)

    def test_an_avni_count_cannot_be_typed(self):
        with self.assertRaises(bills.Refused) as refused:
            bills.build(self.form(quantities={"hh-1:{}".format(self.bricks.pk): {"quantity": "100", "reason": REASON}}),
                        self.accounts, today=TODAY)
        self.assertIn("AVNI counts", refused.exception.message)

    def test_zero_leaves_the_house_out_of_that_item(self):
        draft = bills.build(self.navkar_form({self.key(self.pan): {"quantity": "0", "reason": "Item not given to this house"}}),
                            self.accounts, today=TODAY)
        self.assertNotIn(self.pan, [line["material"] for line in draft["lines"]])
        self.assertIn(self.trap, [line["material"] for line in draft["lines"]])
        self.assertTrue(any("left out of this bill" in remark.text for remark in draft["remarks"] if remark.code == "A26"))

    def test_houses_of_other_challans_are_ignored(self):
        draft = bills.build(self.navkar_form({"hh-9:{}".format(self.pan.pk): {"quantity": "5", "reason": REASON}}), self.accounts, today=TODAY)
        self.assertEqual(draft["typed"], {})

    def test_saved_reopened_and_kept_on_the_house(self):
        typed = {self.key(self.pan): {"quantity": "3", "reason": REASON}}
        invoice = self.enter(**{"vendor": self.navkar, "groups": [{"challan": "ch-2"}], "quantities": typed})
        self.assertEqual(invoice.typed_quantities, typed)
        house = InvoiceHouse.objects.get(line__invoice=invoice, material=self.pan)
        self.assertEqual((house.quantity, house.qty_source, house.kit_quantity, house.change_reason), (D("3"), "typed", D("1"), REASON))
        self.client.force_login(self.accounts)
        page = self.client.get(reverse("invoices:invoice", args=[invoice.pk]))
        self.assertContains(page, "Edit quantities")
        self.assertContains(page, REASON)
        houses = [house for line in invoice.events.last().after["lines"] for house in line["houses"]]
        self.assertIn(["415", "3.000", REASON], houses)

    def test_make_real_keeps_changed_quantities(self):
        BillEntrySwitch.objects.update_or_create(pk=1, defaults={"mode": TRIAL})
        typed = {self.key(self.pan): {"quantity": "3", "reason": REASON}}
        trial = self.enter(**{"vendor": self.navkar, "groups": [{"challan": "ch-2"}], "quantities": typed})
        BillEntrySwitch.objects.update_or_create(pk=1, defaults={"mode": BOTH})
        made, remarks = bills.make_real(trial, self.accounts, today=TODAY)
        self.assertEqual(InvoiceHouse.objects.get(line__invoice=made, material=self.pan).quantity, D("3"))

    def test_a_paid_bill_keeps_its_quantities(self):
        invoice = self.enter(**{"vendor": self.navkar, "groups": [{"challan": "ch-2"}]})
        bills.mark_paid(invoice, self.accounts)
        with self.assertRaises(bills.Refused):
            bills.save(self.navkar_form({self.key(self.pan): {"quantity": "3", "reason": REASON}}, version=invoice.version),
                       self.accounts, invoice, finish=True, today=TODAY)

    def test_a_kit_quantity_request_points_to_edit_quantities(self):
        invoice = self.enter(**{"vendor": self.navkar, "groups": [{"challan": "ch-2"}]})
        with self.assertRaises(bills.Refused) as refused:
            requests.ask_change(self.accounts, invoice, {"what": "quantity", "house": "hh-1", "material": self.pan.pk,
                                                         "asked_value": "3"})
        self.assertIn("Edit quantities", refused.exception.message)

    def test_reasons_offered_default_until_seeded(self):
        self.assertIn("House needed more material", QuantityReason.offered())
        from django.core.management import call_command
        call_command("seed_quantity_reasons", stdout=open("/dev/null", "w"))
        QuantityReason.objects.filter(text="House needed less material").update(is_active=False)
        self.assertNotIn("House needed less material", QuantityReason.offered())
        self.assertEqual(QuantityReason.offered()[0], "Paper bill shows a different quantity")

    def test_downloads_show_the_changed_quantity(self):
        from invoices import downloads
        typed = {self.key(self.pan): {"quantity": "3", "reason": REASON}}
        self.enter(**{"vendor": self.navkar, "groups": [{"challan": "ch-2"}], "quantities": typed})
        sheets = dict((name, (header, rows)) for name, header, rows in downloads.audit(self.city, TODAY.replace(month=4, day=1), TODAY, TODAY))
        header, rows = sheets["Quantities changed"]
        self.assertEqual(rows[0][3:], ["415", self.pan.name, D("1.000"), D("3.000"), REASON])
        name, header, rows = downloads.cost_per_house(self.city, TODAY.replace(month=4, day=1), TODAY, TODAY)[0]
        pan = next(row for row in rows if row[4] == self.pan.name)
        self.assertEqual([pan[header.index(title)] for title in ("Qty from", "Kit qty", "Qty changed because")],
                         ["Typed on the bill", D("1.000"), REASON])
