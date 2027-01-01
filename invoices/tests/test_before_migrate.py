"""The new code before `migrate` ran: the toilet table has no `written_off_uuid` yet. Pages open and a bill can be saved."""

from django.db import connection
from django.urls import reverse

from invoices import bills, requests
from invoices.models import Invoice
from invoices.tests.support import DAY
from invoices.tests.test_checks import TODAY
from invoices.tests.test_extra_material_bills import ExtraCase
from mastersheet.tests.test_sheet import AJAX
from mastersheet.writeoff import has_column
from verification.services import readiness, refresh


class BeforeMigrateTests(ExtraCase):
    def setUp(self):
        super().setUp()
        self.usual()
        self.toilet_row("161", status="7", phase_one_material_date=DAY(2026, 12, 5))
        with connection.cursor() as cursor:         # undone with the test's transaction
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute("ALTER TABLE mastersheet_toiletconstruction DROP COLUMN written_off_uuid CASCADE")
        self.assertFalse(has_column(connection))
        self.client.force_login(self.accounts_user())

    def test_every_page_opens(self):
        saved = self.bill("ch-orig")
        pages = [reverse("invoices:" + name) for name in (
            "dashboard", "new", "bills", "to_bill", "not_given", "downloads", "requests", "vendors_json", "not_given_json")]
        pages += [reverse("invoices:worksheet", args=[self.vendor.id]), reverse("invoices:invoice", args=[saved.pk]),
                  reverse("invoices:history_json", args=[saved.pk])]
        for address in pages + [reverse("invoices:ready_json"), reverse("invoices:toilet_json")]:
            response = self.client.get(address, {"city": self.city.id, "vendor": self.vendor.id, "slum": self.slum.id, "phase": "p1"}, **AJAX)
            self.assertEqual(response.status_code, 200, (address, response.content[:300]))

    def test_a_bill_is_saved_changed_and_asked_about(self):
        saved = self.bill("ch-orig")
        self.bill("ch-extra", vendor=self.navkar, number="B/2")
        self.assertEqual([str(row[2]) for row in self.on_bills()], ["40.000", "130.000"])
        requests.ask_change(self.accounts_user(), saved, {"house": "hh-161", "what": "quantity", "material": self.bricks.id,
                                                          "asked_value": "120", "note": ""})
        bills.build(self.form(groups=[{"challan": "ch-orig"}], version=saved.version), self.accounts_user(), saved, today=TODAY)
        self.assertEqual(Invoice.objects.count(), 2)

    def test_the_verification_refresh_and_the_donor_check_run(self):
        refresh.run()
        self.assertIn("161", readiness.check(self.slum, ["161"]))
