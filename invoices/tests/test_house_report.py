"""The Accounts reports on the Downloads page: house wise, summary and pivot, over old bills and the new form's bills."""

import datetime
import io
from decimal import Decimal as D

import openpyxl
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from invoices import bills, copying, dashboard, downloads, house_report, marks, money
from invoices.models import CitySetting, Invoice, InvoiceEvent, InvoiceHouse, Vendor
from invoices.tests.seed_support import OldBills
from invoices.tests.support import DAY, make_city, make_slum, make_user, sanitation_city
from invoices.tests.test_finance_part4 import TODAY, LedgerBooks, cents, column
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems, ToiletConstruction
from mastersheet.views import ACCOUNTS_REPORT_COLUMNS, build_accounts_report_rows
from sponsor.models import Sponsor, SponsorProject, SponsorProjectDetails

EVERY = {"cycle": ""}


def asked(city, **params):
    return house_report.read(dict(EVERY, **params), city)


def sheets(kind, city, choice=None, **params):
    """{title: (header, rows)} of a download, as Excel shows it."""
    name, data = downloads.workbook(kind, city, TODAY, filters=asked(city, **params), choice=choice)
    book = openpyxl.load_workbook(io.BytesIO(data))
    found = {}
    for sheet in book.worksheets:
        rows = list(sheet.iter_rows(values_only=True))
        found[sheet.title] = (list(rows[0]), [list(row) for row in rows[1:]])
    return found


class OldReportTests(TestCase):
    """Old bills copied into the new tables give the rows of the old report."""

    def setUp(self):
        self.old = OldBills()
        self.admin = make_user("admin", superuser=True)
        self.project = SponsorProject.objects.create(id=77, name="HDFC 22-23", project_type="1", funds_sponsored=1, status="2",
                                                     created_by=self.admin, sponsor=self.old.hdfc)
        sbm = SponsorProject.objects.create(id=house_report.SBM_PROJECT, name="SBM", project_type="1", funds_sponsored=1, status="2",
                                            created_by=self.admin, sponsor=self.old.hdfc)
        SponsorProjectDetails.objects.create(sponsor=self.old.hdfc, sponsor_project=self.project, slum=self.old.slum,
                                             household_code=[1, "0002", 9])
        SponsorProjectDetails.objects.create(sponsor=self.old.hdfc, sponsor_project=sbm, slum=self.old.slum, household_code=[3, 4])
        ToiletConstruction.objects.create(slum=self.old.slum, household_number="1", phase_one_material_date=DAY(2026, 5, 1))
        ToiletConstruction.objects.create(slum=self.old.slum, household_number="2", phase_one_material_date=DAY(2026, 5, 1),
                                          agreement_cancelled=True)
        OldInvoice.objects.filter(invoice_number="K1").update(transport_charges=101, loading_unloading_charges=7,
                                                              sponsor_project=self.project, paid=True)
        OldInvoice.objects.filter(invoice_number="N1").update(transport_charges=50, roundoff=0.4)

    def copy(self):
        for bill in OldInvoice.objects.all():
            bill.recalculate_totals()
        copying.copy_all(self.admin, apply=True, today=DAY(2026, 12, 18))

    def both(self, **params):
        old = build_accounts_report_rows(str(self.old.city.id), "", DAY(2001, 1, 1), DAY(2030, 1, 1))[1]
        header, new = sheets("house_wise", self.old.city, **params)["House wise"]
        return old, [row for row in new]

    def test_the_old_columns_come_first_and_as_they_were(self):
        self.assertEqual(house_report.OLD_HEADER, ACCOUNTS_REPORT_COLUMNS)
        self.assertEqual(house_report.HEADER[:21], ACCOUNTS_REPORT_COLUMNS)

    def test_copied_bills_give_the_rows_of_the_old_report(self):
        self.copy()
        old, new = self.both()
        self.assertEqual(len(old), 22)
        place = {(str(row[7]), row[11]): row for row in new}
        for row in old:
            found = place[(str(row[7]), row[11])]
            self.assertEqual(found[0].date().isoformat(), row[0])
            self.assertEqual([str(value or "") for value in found[1:12]], [str(value or "") for value in row[1:12]])
            for index in range(12, 20):
                self.assertAlmostEqual(found[index], float(row[index]), 2, (ACCOUNTS_REPORT_COLUMNS[index], row))
            self.assertEqual(found[20], row[20])
        self.assertIn("HDFC 22-23", [row[3] for row in new])
        self.assertIn(house_report.NO_FUNDER, [row[3] for row in new])
        self.assertEqual(sum(1 for row in new if row[20] == "Toilet Record Found"), 1)

    def test_the_rows_of_every_bill_add_up_to_its_total(self):
        InvoiceItems.objects.filter(invoice__invoice_number="N5").update(household_numbers=["x-1", "y-2"])
        InvoiceItems.objects.filter(invoice__invoice_number="N3").update(household_numbers=[15, 15])
        self.copy()
        header, rows = sheets("house_wise", self.old.city)["House wise"]
        for bill in Invoice.objects.all():
            own = [row for row in rows if row[1] == bill.bill_number]
            self.assertEqual(cents(column(header, own, "Amount With Round-off")), bill.bill_total, bill)
            self.assertEqual(cents(column(header, own, "Round-off")) + cents(column(header, own, "Amount")), bill.bill_total)
        self.assertEqual(column(header, [row for row in rows if row[1] == "N5"], "House No"), [house_report.NOT_SPLIT])
        self.assertEqual(column(header, [row for row in rows if row[1] == "N3"], "Amount"), [80, 80])

    def test_unit_is_the_one_typed_in_the_old_screen(self):
        InvoiceItems.objects.filter(invoice__invoice_number="N1").update(unit="2")
        InvoiceItems.objects.filter(invoice__invoice_number="N2").update(unit="1")
        self.copy()
        for kind, title, number in (("house_wise", "House wise", "Invoice No"), ("purchase_register", "Lines", "Bill no.")):
            header, rows = sheets(kind, self.old.city)[title]
            units = {row[header.index(number)]: row[header.index("Unit")] for row in rows}
            self.assertEqual((units["N1"], units["N2"]), ("Bags", "Tempo/Piago"), kind)
        self.assertEqual(house_report.HEADER[21], "Unit")

    def test_the_register_has_the_house_numbers_of_every_line(self):
        self.copy()
        header, rows = sheets("purchase_register", self.old.city, q="K3")["Lines"]
        found = {row[header.index("Material")]: row[header.index("House numbers")] for row in rows}
        self.assertEqual(found["Bricks"], "5, 6")
        self.assertEqual(found, {line.material.name: ", ".join(line.houses.order_by("id").values_list("household_number", flat=True))
                                 for line in Invoice.objects.get(bill_number="K3").lines.all()})

    def test_a_vendor_of_another_city_with_a_bill_here_is_named(self):
        self.copy()
        vendor = Invoice.objects.get(bill_number="N1").vendor
        Vendor.objects.filter(pk=vendor.pk).update(city=self.old.thane)
        self.assertIn(("Vendor", vendor.name), house_report.words(asked(self.old.city, vendor=str(vendor.pk))))
        stranger = Vendor.objects.create(name="Stranger", city=self.old.city)
        self.assertIn(("Vendor", "not found"), house_report.words(asked(self.old.city, vendor=str(stranger.pk))))

    def test_the_overview_names_the_funder_as_the_summary_does(self):
        self.copy()
        figures = dashboard.figures(self.admin, self.old.city, DAY(2026, 12, 1), DAY(2026, 12, 18))
        header, rows = sheets("summary", self.old.city, cycle="fy-2026-27")["By sponsor"]
        self.assertEqual({row["sponsor"] for row in figures["by_sponsor"]} - {dashboard.NOT_SPLIT}, {row[0] for row in rows[:-1]})
        self.assertIn("HDFC 22-23", [row["sponsor"] for row in figures["by_sponsor"]])

    def test_a_material_or_donor_filter_keeps_the_shares_of_the_whole_bill(self):
        InvoiceItems.objects.filter(invoice__invoice_number="K0").update(
            invoice=OldInvoice.objects.get(invoice_number="K1"))
        OldInvoice.objects.filter(invoice_number="K0").delete()
        self.copy()
        header, every = sheets("house_wise", self.old.city)["House wise"]
        bricks = Invoice.objects.get(bill_number="K1").lines.first().material
        header, rows = sheets("house_wise", self.old.city, material=str(bricks.pk))["House wise"]
        self.assertEqual(rows, [row for row in every if row[11] == "Bricks-230 Phase-1"])
        self.assertEqual(sum(column(header, [row for row in every if row[1] == "K1"], "Transport Charges")), 101)
        header, rows = sheets("house_wise", self.old.city, donor="HDFC 22-23")["House wise"]
        self.assertEqual({str(row[7]) for row in rows}, {"1", "2", "9"})

    def test_paid_dates_slum_vendor_and_search_narrow_the_rows(self):
        self.copy()
        navkar = Invoice.objects.get(bill_number="N1").vendor

        def numbers(**params):
            header, rows = sheets("house_wise", self.old.city, **params)["House wise"]
            return sorted(set(column(header, rows, "Invoice No")))

        self.assertEqual(numbers(paid="paid"), ["K1"])
        self.assertNotIn("K1", numbers(paid="unpaid"))
        self.assertEqual(numbers(vendor=str(navkar.pk)), ["N1", "N2", "N3", "N4", "N5", "N6"])
        self.assertEqual(numbers(cycle="fy-2024-25"), ["N4"])
        self.assertEqual(numbers(cycle="custom", **{"from": "2026-10-20", "to": "2026-10-25"}), ["N3", "N5", "N6"])
        self.assertEqual(numbers(cycle="2026-10-21"), ["K3", "N6"])
        self.assertEqual(numbers(slum="999999"), [])
        self.assertEqual(numbers(q="k0"), ["K0"])
        self.assertEqual(numbers(q="1"), ["K1", "N1"])
        self.assertEqual(numbers(source="page"), [])

    def test_a_bill_over_two_cities_gives_each_city_its_own_rows(self):
        other = make_slum(self.old.thane, "Thane Nagar", "TN1")
        InvoiceItems.objects.filter(invoice__invoice_number="K3", material_type=self.old.cement).update(slum=other)
        OldInvoice.objects.filter(invoice_number="K3").update(transport_charges=10)
        self.copy()
        here = sheets("house_wise", self.old.city, q="K3")
        there = sheets("house_wise", self.old.thane, q="K3")
        header = here["House wise"][0]
        self.assertEqual([len(found["House wise"][1]) for found in (here, there)], [2, 2])
        both = here["House wise"][1] + there["House wise"][1]
        self.assertEqual(sum(column(header, both, "Transport Charges")), 10)
        self.assertEqual(cents(column(header, both, "Amount With Round-off")), Invoice.objects.get(bill_number="K3").bill_total)
        for city, name in ((self.old.city, str(self.old.thane)), (self.old.thane, str(self.old.city))):
            header, rows = sheets("purchase_register", city)["Bills"]
            other = dict(zip(column(header, rows, "Bill no."), column(header, rows, "Also in city")))
            self.assertEqual({number for number in other if other[number]}, {"K3"})
            self.assertEqual(other["K3"], name)
            header, rows = sheets("cost_per_house", city, q="K3")["Houses"]
            self.assertEqual(set(column(header, rows, "Also in city")), {name})
        header = here["House wise"][0]
        about = dict((row[0], row[1]) for row in here["About this file"][1])
        self.assertAlmostEqual(about["Of it on rows these filters leave out"],
                               float(cents(column(header, there["House wise"][1], "Amount With Round-off"))), 2)


class NewBillTests(LedgerBooks):
    def test_a_new_bill_adds_up_and_shows_its_marks(self):
        bill = self.krupa()
        Invoice.objects.filter(pk=bill.pk).update(status="paid", payment_date=DAY(2026, 12, 11), collected_by=self.accounts,
                                                  collected_on=timezone.make_aware(datetime.datetime(2026, 12, 11, 9, 0)))
        InvoiceEvent.objects.create(invoice=bill, kind="note", user=self.accounts, comment="=Cheque 55 given")
        header, rows = sheets("house_wise", self.city)["House wise"]
        self.assertEqual(len(rows), InvoiceHouse.objects.filter(line__invoice=bill).count())
        self.assertEqual(cents(column(header, rows, "Amount With Round-off")), bill.bill_total)
        parts = ("Gross Amount", "Tax Amount", "Transport Charges", "Unloading Charges", "Round-off")
        self.assertEqual(sum(cents(column(header, rows, name)) for name in parts), bill.bill_total)
        self.assertEqual(cents(column(header, rows, "Gross Amount")), bill.subtotal)
        self.assertEqual(cents(column(header, rows, "Transport Charges")), D("100.00"))
        self.assertEqual(cents(column(header, rows, "Unloading Charges")), D("50.25"))
        self.assertEqual(cents(column(header, rows, "Round-off")), D("-0.40"))
        row = dict(zip(header, rows[0]))
        self.assertEqual((row["Status"], row["From"], row["Trial"], row["Paper Bill Collected"]), ("Paid", "New form", None, "Yes"))
        self.assertEqual((row["Payment Date"], row["Collected On"]), (datetime.datetime(2026, 12, 11),) * 2)
        self.assertIn("=Cheque 55 given", row["Notes"])
        self.assertEqual((row["Challan No"], row["Payment"]), ("123", "Paid"))
        self.assertEqual(header.index("Payment Date") - header.index("Payment"), 1)
        InvoiceEvent.objects.create(invoice=bill, kind="payment", user=self.accounts, before={}, after={"payment_date": "2026-12-11"})
        self.assertIn("none → 11-12-2026", [row[5] for row in sheets("audit", self.city)["Changes"][1]])
        for kind, title in (("purchase_register", "Lines"), ("purchase_register", "Bills"), ("cost_per_house", "Houses")):
            header, rows = sheets(kind, self.city)[title]
            row = dict(zip(header, rows[0]))
            self.assertEqual((row["Paper bill collected"], row["Payment"], row["Payment date"]),
                             ("Yes", "Paid", datetime.datetime(2026, 12, 11)), title)
            self.assertIn("Cheque 55", row["Notes"])

    def test_payment_in_every_file_says_what_the_badge_of_the_bill_says(self):
        bill = self.krupa()
        for status, words in (("entered", "Not paid"), ("paid", "Paid")):
            Invoice.objects.filter(pk=bill.pk).update(status=status)
            bill.refresh_from_db()
            self.assertEqual(marks.payment_badge(bill)["text"], words)
            for kind, title in (("house_wise", "House wise"), ("purchase_register", "Lines"), ("purchase_register", "Bills"),
                                ("cost_per_house", "Houses")):
                header, rows = sheets(kind, self.city)[title]
                self.assertEqual(set(column(header, rows, "Payment")), {words}, (kind, title))
            header, rows = downloads.unpaid(self.city, None, None, TODAY)[0][1:]
            self.assertEqual(column(header, rows, "Payment"), ["Not paid"] if status == "entered" else [])

    def test_the_unpaid_file_follows_the_filters(self):
        self.krupa()
        self.navkar_bill()
        for params, numbers in (({}, ["NH/77", "SK/412"]), ({"vendor": str(self.navkar.pk)}, ["NH/77"]), ({"paid": "paid"}, []),
                                ({"cycle": "fy-2020-21"}, []), ({"slum": "999999"}, [])):
            header, rows = sheets("unpaid", self.city, **params)["Unpaid"]
            self.assertEqual(sorted(column(header, rows, "Bill no.")), numbers, params)

    def test_trial_bills_only_when_asked_drafts_and_cancelled_never(self):
        CitySetting.objects.filter(city=self.city).update(stage=1)
        trial = self.krupa(bill_number="TRIAL")
        CitySetting.objects.filter(city=self.city).update(stage=2)
        bills.cancel(self.krupa(bill_number="WRONG"), self.accounts, "Entered against the wrong vendor")
        bills.save(self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="DRAFT"), self.accounts, today=TODAY)
        real = self.krupa(bill_number="REAL")
        for source, numbers in (("", {"REAL"}), ("page", {"REAL"}), ("new", {"REAL", "TRIAL"}), ("trial", {"TRIAL"}), ("copied", set())):
            for kind, title, name in (("house_wise", "House wise", "Invoice No"), ("purchase_register", "Bills", "Bill no."),
                                      ("cost_per_house", "Houses", "Bill no.")):
                header, rows = sheets(kind, self.city, source=source)[title]
                self.assertEqual(set(column(header, rows, name)), numbers, (source, kind))
        header, rows = sheets("house_wise", self.city, source="trial")["House wise"]
        self.assertEqual(set(column(header, rows, "Trial")), {"Trial"})
        self.assertEqual(cents(column(header, rows, "Amount With Round-off")), trial.bill_total)
        self.assertTrue(real.pk)

    def test_an_extra_delivery_of_the_same_house_is_its_own_row(self):
        bill = self.krupa()
        line = bill.lines.get(material=self.bricks)
        house = line.houses.order_by("id").first()
        second = self.navkar_bill()
        InvoiceHouse.objects.filter(pk=second.lines.first().houses.first().pk).update(
            slum=house.slum, household_number=house.household_number, household_key=house.household_key,
            verified_at_save={"extra": {"key": "x-1", "day": "2026-12-09"}})
        header, rows = sheets("house_wise", self.city)["House wise"]
        own = [dict(zip(header, row)) for row in rows if str(row[7]) == house.household_number]
        self.assertEqual({row["Invoice No"] for row in own}, {"SK/412", "NH/77"})
        self.assertEqual([row["Invoice No"] for row in own if row["Extra Delivery"] == "Yes"], ["NH/77"])

    def test_the_donor_of_a_new_bill_is_the_one_it_was_billed_to(self):
        bill = self.krupa()
        sponsor = Sponsor.objects.create(organization_name="HDFC Life", address="Mumbai", user=self.admin)
        project = InvoiceHouse.objects.filter(line__invoice=bill).first().sponsor_project.name
        header, rows = sheets("house_wise", self.city, donor=project)["House wise"]
        self.assertEqual({(row[3], row[4]) for row in rows}, {(project, project)})
        InvoiceHouse.objects.filter(line__invoice=bill).update(sponsor=sponsor, sponsor_project=None)
        header, rows = sheets("house_wise", self.city, donor="HDFC Life")["House wise"]
        self.assertEqual(set(column(header, rows, "Donar Name")), {"HDFC Life"})
        self.assertIn("HDFC Life", house_report.choices(self.city)["donors"])
        self.assertEqual(sheets("purchase_register", self.city, donor="Nobody")["Bills"][1], [])


class SummaryTests(LedgerBooks):
    def setUp(self):
        super().setUp()
        self.bills = [self.krupa(), self.navkar_bill()]
        self.total = sum(bill.bill_total for bill in self.bills)

    def test_every_sheet_adds_up_to_the_same_total(self):
        found = sheets("summary", self.city)
        for title, field in downloads.SUMMARY_SHEETS:
            header, rows = found[title]
            self.assertEqual(rows[-1][0], "Total", title)
            self.assertEqual(cents([rows[-1][header.index("Amount With Round-off")]]), self.total, title)
            self.assertEqual(cents(column(header, rows[:-1], "Amount With Round-off")), self.total, title)
            self.assertEqual(rows[-1][header.index("Bills")], 2, title)
        self.assertNotIn("Quantity", found["By vendor"][0])
        self.assertIsNone(found["By material"][1][-1][found["By material"][0].index("Quantity")])
        for title in ("Vendor and month", "Sponsor and month"):
            header, rows = found[title]
            self.assertEqual(cents([rows[-1][-1]]), self.total, title)
            self.assertEqual(cents(column(header, rows[:-1], "Dec 2026")), self.total, title)
        header, rows = found["By house"]
        self.assertEqual(cents(column(header, rows, "Amount With Round-off")), self.total)
        self.assertEqual([str(house) for house in column(header, rows, "House")], ["415", "416"])
        about = dict((row[0], row[1]) for row in found["About this file"][1])
        self.assertEqual((cents([about["Total on these bills"]]), about["Of it on rows these filters leave out"]), (self.total, 0))

    def test_houses_given_and_billed(self):
        ToiletConstruction.objects.create(slum=self.slum, household_number="415", phase_one_material_date=DAY(2026, 12, 4),
                                          phase_two_material_date=DAY(2026, 12, 7))
        ToiletConstruction.objects.create(slum=self.slum, household_number="900", phase_one_material_date=DAY(2025, 1, 4))
        header, rows = sheets("summary", self.city, cycle="fy-2026-27")["Houses given and billed"]
        row = dict(zip(header, next(row for row in rows if row[2] == self.slum.name)))
        self.assertEqual([row["Phase I given"], row["Phase I billed"], row["Phase II given"], row["Phase II billed"]], [1, 2, 1, 1])
        header, rows = sheets("summary", self.city, cycle="fy-2026-27")["Given and billed by ward"]
        self.assertEqual(header[:3], ["Administrative ward", "Electoral ward", "Phase I given"])
        self.assertEqual(([row[2:6] for row in rows], rows[-1][0]), ([[1, 2, 1, 1]] * 2, "Total"))

    def test_the_pivot_adds_up_what_is_chosen(self):
        for value, total in (("total", float(self.total)), ("bills", 2), ("houses", 2)):
            choice = house_report.pivot_choice({"rows": "phase", "cols": "vendor", "value": value})
            header, rows = sheets("pivot", self.city, choice=choice)["Pivot"]
            self.assertEqual(header[0], "Phase")
            self.assertEqual(rows[-1][-1], total, value)
        choice = house_report.pivot_choice({"rows": "material", "cols": "", "value": "quantity"})
        header, rows = sheets("pivot", self.city, choice=choice)["Pivot"]
        self.assertEqual(header, ["Material", "Quantity"])
        self.assertEqual(house_report.pivot_choice({"rows": "pk", "value": "__class__"}), house_report.PIVOT)
        self.assertEqual(house_report.pivot_choice({"rows": "house", "cols": "house"})["cols"], house_report.PIVOT["cols"])

    def test_every_field_and_value_of_the_pivot_adds_up_to_the_same_total(self):
        found = list(house_report.rows(asked(self.city)))
        for down in house_report.FIELDS:
            for value, total in (("total", float(self.total)), ("rows", len(found))):
                table = house_report.Cross(down, "", value)
                for row in found:
                    table.add(row)
                header, body = table.sheet()
                self.assertEqual(body[-1][1], total, (down, value))
                self.assertAlmostEqual(sum(row[1] for row in body[:-1]), total, 2, (down, value))


class PageTests(LedgerBooks):
    def page(self, **params):
        self.client.force_login(self.accounts)
        return self.client.get(reverse("invoices:downloads"), dict(params, city=self.city.id))

    def test_the_page_says_what_the_file_holds(self):
        bill = self.krupa()
        page = self.page(cycle="")
        self.assertEqual((page.context["bill_count"], page.context["total"]), (1, bill.bill_total))
        header, rows = sheets("house_wise", self.city)["House wise"]
        self.assertEqual(page.context["sums"].rows, len(rows))
        self.assertEqual(len(page.context["rows"]), len(rows))
        self.assertContains(page, "SK/412")
        self.assertContains(page, "house_wise.xlsx?city={}&amp;cycle=\"".format(self.city.id))

    def test_links_carry_every_filter(self):
        self.krupa()
        page = self.page(cycle="custom", source="new", vendor=str(self.vendor.pk), q="SK & 4", **{"from": "2026-12-01", "to": "2026-12-31"})
        address = page.context["address"]
        for part in ("cycle=custom", "from=2026-12-01", "to=2026-12-31", "source=new", "vendor={}".format(self.vendor.pk), "q=SK+%26+4"):
            self.assertIn(part, address)
        response = self.client.get(reverse("invoices:download", args=["house_wise"]) + "?" + address)
        self.assertEqual(response.status_code, 200)
        self.assertIn("2026-12-01-to-2026-12-31-filtered.xlsx", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_the_pivot_is_shown_before_it_is_downloaded(self):
        bill = self.krupa()
        page = self.page(cycle="", rows="house", cols="", value="total")
        header, rows = sheets("pivot", self.city, choice={"rows": "house", "cols": "", "value": "total"})["Pivot"]
        table = page.context["table"]
        self.assertEqual((table["header"], [row[0] for row in table["rows"]]), (header, [row[0] for row in rows]))
        self.assertEqual(table["rows"][-1], ["Total", money.rupees(bill.bill_total)])
        self.assertContains(page, '<input type="hidden" name="rows" value="house">')
        self.assertNotContains(self.page(cycle=""), 'type="hidden" name="rows"')

    def test_a_long_pivot_shows_its_first_part_with_the_totals_of_everything(self):
        self.krupa()
        table = house_report.Cross("house", "material", "total")
        for row in house_report.rows(asked(self.city)):
            table.add(row)
        header, body = table.sheet()
        part = table.on_page(1, 1)
        self.assertEqual((part["cut"], part["header"], len(part["rows"])), (True, [header[0], header[1], "Total"], 2))
        self.assertEqual(part["rows"][-1][-1], money.rupees(body[-1][-1]))

    def test_every_old_download_leads_to_a_new_one_that_opens(self):
        self.krupa()
        page = self.page(cycle="")
        self.assertContains(page, "Where the old downloads are now")
        for note in downloads.OLD_NOTES:
            self.assertContains(page, note)
        names = {}
        for old, link in zip(downloads.OLD_DOWNLOADS, page.context["old_downloads"]):
            self.assertContains(page, old.name)
            self.assertTrue(link["show"] or link["file"], old.name)
            if link["file"]:
                response = self.client.get(link["file"])
                book = names.setdefault(old.kind, openpyxl.load_workbook(io.BytesIO(response.content)).sheetnames)
                self.assertTrue(set(old.sheet.split("; ")) <= set(book), (old.name, book))
            if link["show"].startswith("?"):
                shown = self.client.get(reverse("invoices:downloads") + link["show"].split("#")[0])
                self.assertEqual(shown.context["pivot"], dict(house_report.PIVOT, **old.pivot), old.name)
                self.assertEqual(shown.context["address"], page.context["address"])
            elif link["show"].startswith("/invoices/"):
                self.assertEqual(self.client.get(link["show"]).status_code, 200)

    def test_old_year_links_and_bad_values(self):
        self.krupa()
        self.assertEqual(self.page(fy="2024-25").context["bill_count"], 0)
        self.assertEqual(self.page(fy="2026-27").context["bill_count"], 1)
        page = self.page(slum="x", vendor="-1", material="9" * 30, source="nothing", paid="maybe", cycle="soon", page="-4", q="\0")
        self.assertEqual((page.status_code, page.context["bill_count"]), (200, 1))
        self.assertEqual(self.page(cycle="", page="999").status_code, 200)

    def test_another_citys_bills_never_show(self):
        pune = sanitation_city(make_city("Pune"))
        user = make_user("ravi", "Account", "Pune")
        self.krupa()
        self.client.force_login(user)
        page = self.client.get(reverse("invoices:downloads"), {"city": self.city.id, "cycle": "", "slum": self.slum.id,
                                                               "vendor": self.vendor.id})
        self.assertEqual((page.context["city"], page.context["sums"].rows), (pune, 0))
        self.assertNotContains(page, self.vendor.name)
        response = self.client.get(reverse("invoices:download", args=["house_wise"]), {"city": self.city.id, "cycle": ""})
        sheet = openpyxl.load_workbook(io.BytesIO(response.content))["House wise"]
        self.assertEqual(sheet.max_row, 1)
        self.client.force_login(make_user("nobody", "Data"))
        self.assertEqual(self.client.get(reverse("invoices:download", args=["house_wise"])).status_code, 403)

    def test_queries_do_not_grow_with_the_bills(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.krupa()
        with CaptureQueriesContext(connection) as one:
            list(house_report.rows(asked(self.city)))
        self.navkar_bill()
        with CaptureQueriesContext(connection) as two:
            list(house_report.rows(asked(self.city)))
        self.assertEqual(len(one), len(two))


class SafeTextTests(LedgerBooks):
    def test_text_that_looks_like_a_formula_stays_text_and_control_characters_go(self):
        self.vendor.name = "=HYPERLINK(\"http://evil.example\")"
        self.vendor.save()
        self.slum.name = "@SUM(1)"
        self.slum.save()
        bill = self.krupa(bill_number="+1+1")
        InvoiceEvent.objects.create(invoice=bill, kind="note", user=self.accounts, comment="bell\x07 \x0bhere")
        for kind in list(downloads.BUILDERS) + [downloads.NOT_GIVEN]:
            name, data = downloads.workbook(kind, self.city, TODAY, filters=asked(self.city))
            book = openpyxl.load_workbook(io.BytesIO(data))
            for sheet in book.worksheets:
                for row in sheet.iter_rows():
                    for cell in row:
                        self.assertNotEqual(cell.data_type, "f", (kind, sheet.title, cell.coordinate))
                        if isinstance(cell.value, str) and cell.value[:1] in "=+-@" and cell.row > 1:
                            self.assertTrue(cell.quotePrefix, (kind, sheet.title, cell.coordinate, cell.value))
                        self.assertNotIn("\x07", str(cell.value))
