"""Accounts: houses completed without some material, on the overview, in their list and download, and on the bill page."""

import datetime
import io
from unittest import mock

import openpyxl
from django.urls import reverse

from invoices import bills, checks, downloads
from invoices.dashboard import not_given_since
from invoices.models import AvniVendorName, Invoice, InvoiceHouse, InvoiceLine
from invoices.tests.support import DAY, NOW, add_rate, make_material, make_user, make_vendor, sanitation_city
from invoices.tests.test_checks import TODAY, CheckCase
from invoices.tests.test_dashboard import DashboardCase
from avni.tests.support import make_city, make_slum
from mastersheet.models import ToiletConstruction

DOOR = "Phase 3 (door)"
MARKUP = "<b>bold</b><script>x</script>"


class CompletedCase(DashboardCase):
    def setUp(self):
        super().setUp()
        self.door = make_material("Door", "p3", order=9)
        held = mock.patch("invoices.dashboard.not_given_since", return_value=DAY(2025, 4, 1))  # whatever today is
        held.start()
        self.addCleanup(held.stop)

    def completed(self, number, slum=None, **fields):
        values = dict(agreement_date=DAY(2026, 9, 1), phase_one_material_date=DAY(2026, 9, 5), status="6",
                      phase_two_material_date=DAY(2026, 9, 9), completion_date=DAY(2026, 10, 1), agreement_cancelled=False)
        values.update(fields)
        return ToiletConstruction.objects.create(slum=slum or self.slum, household_number=number, **values)

    def bill_for(self, number, material=None, bill_number="DR/9", status="entered", **fields):
        material = material or self.door
        bill = Invoice.objects.create(vendor=self.vendor, bill_number=bill_number, bill_date=DAY(2026, 10, 3), status=status,
                                      created_by=self.admin, modified_by=self.admin, **fields)
        line = InvoiceLine.objects.create(invoice=bill, material=material, slum=self.slum, phase=material.phase, rate="100",
                                          gst_percent="0", source="toilet")
        InvoiceHouse.objects.create(line=line, slum=self.slum, household_number=number, material=material,
                                    phase=material.phase, quantity=1, qty_source="kit")
        return bill

    def answer_of(self, **asked):
        self.client.force_login(self.accounts)
        return self.client.get(reverse("invoices:not_given_json"), dict({"city": self.city.id}, **asked))

    def houses(self, **asked):
        return [row["house"] for row in self.answer_of(**asked).json()["rows"]]


class FigureTests(CompletedCase):
    def test_the_default_starts_on_the_first_of_april_of_the_last_financial_year(self):
        self.assertEqual(not_given_since(DAY(2026, 12, 12)), DAY(2025, 4, 1))
        self.assertEqual(not_given_since(DAY(2026, 3, 31)), DAY(2024, 4, 1))
        self.assertEqual(not_given_since(DAY(2026, 4, 1)), DAY(2025, 4, 1))

    def test_the_overview_tile_counts_the_houses_and_opens_the_same_list(self):
        self.completed("42")
        self.completed("142")
        self.completed("7", completion_date=DAY(2024, 5, 1))
        self.bill_for("42")
        self.client.force_login(self.accounts)
        response = self.client.get(reverse("invoices:dashboard"), {"city": self.city.id})
        self.assertEqual((response.context["not_given_houses"], response.context["not_given_billed"]), (2, 1))
        link = "{}?city={}".format(reverse("invoices:not_given"), self.city.id)
        self.assertContains(response, 'href="{}"'.format(link))
        self.assertContains(response, "Completed, material not given")
        self.assertContains(response, "1 has a bill for it")
        self.assertEqual(self.houses(), ["42", "142"])

    def test_the_tile_with_nothing_to_show(self):
        self.client.force_login(self.accounts)
        response = self.client.get(reverse("invoices:dashboard"), {"city": self.city.id})
        self.assertEqual(response.context["not_given_houses"], 0)
        self.assertContains(response, "0 houses")

    def test_draft_trial_and_cancelled_bills_are_not_bills(self):
        for number, fields in (("42", {"status": "draft"}), ("43", {"is_practice": True}), ("44", {"status": "cancelled"})):
            self.completed(number)
            self.bill_for(number, bill_number="B" + number, **fields)
        self.assertEqual([row["bills"] for row in self.answer_of().json()["rows"]], [[], [], []])


    def test_a_placeholder_bill_is_not_a_bill(self):
        for number in ("42", "43", "44"):
            self.completed(number)
        self.bill_for("42", bill_number="No bill 12")
        nobody = make_vendor(self.city, "No Vendor", "none")
        Invoice.objects.filter(pk=self.bill_for("43", bill_number="77").pk).update(vendor=nobody)
        self.bill_for("44", bill_number="Nob/1")
        self.assertEqual([row["bills"] for row in not_given_rows(self)], [[], [], ["Nob/1"]])


def not_given_rows(case):
    from mastersheet.sheet import not_given

    return not_given.for_city(case.city)


class ListTests(CompletedCase):
    def test_a_row_says_everything(self):
        self.completed("42", comment=MARKUP)
        bill = self.bill_for("42")
        found = self.answer_of().json()
        self.assertEqual(found["rows"], [{
            "slum": self.slum.name, "house": "42", "completed": "01-Oct-2026", "not_given": DOOR,
            "bills": [{"number": "DR/9", "url": reverse("invoices:invoice", args=[bill.pk])}], "comment": MARKUP}])
        self.assertEqual((found["houses"], found["billed"]), (1, 1))

    def test_the_page_writes_no_house_data_into_its_html(self):
        self.completed("42", comment=MARKUP)
        self.client.force_login(self.accounts)
        response = self.client.get(reverse("invoices:not_given"), {"city": self.city.id, "house": '"><script>x</script>'})
        self.assertNotContains(response, "<script>x</script>")
        self.assertNotContains(response, "bold</b>")
        self.assertNotContains(response, " onclick=")
        self.assertContains(response, "inv-skeleton")

    def test_house_search_compares_whole_numbers(self):
        for number in ("42", "142", "420", "42A"):
            self.completed(number)
        self.assertEqual(self.houses(house="42"), ["42"])
        self.assertEqual(self.houses(house="042"), ["42"])
        self.assertEqual(self.houses(house="42a"), ["42A"])
        self.assertEqual(self.houses(house="42, 142"), ["42", "142"])
        self.assertEqual(self.houses(house="4"), [])
        self.assertEqual(self.houses(house=" "), ["42", "42A", "142", "420"])

    def test_year_filter(self):
        self.completed("1", completion_date=DAY(2026, 4, 1))
        self.completed("2", completion_date=DAY(2026, 3, 31))
        self.completed("3", completion_date=DAY(2025, 3, 31))
        self.completed("4", completion_date=DAY(2012, 1, 1))
        self.assertEqual(self.houses(), ["1", "2"])
        self.assertEqual(self.houses(fy="2026-27"), ["1"])
        self.assertEqual(self.houses(fy="2025-26"), ["2"])
        self.assertEqual(self.houses(fy="2024-25"), ["3"])
        self.assertEqual(self.houses(fy="all"), ["1", "2", "3", "4"])
        self.assertEqual(self.houses(fy="nonsense"), ["1", "2"])

    def test_the_same_date_filter_as_the_other_lists(self):
        self.completed("1", completion_date=DAY(2026, 4, 6))
        self.completed("2", completion_date=DAY(2026, 3, 31))
        self.completed("3", completion_date=DAY(2012, 1, 1))
        self.assertEqual(self.houses(cycle="2026-04-06"), ["1"])
        self.assertEqual(self.houses(cycle="fy-2025-26"), ["2"])
        self.assertEqual(self.houses(cycle="all"), ["1", "2", "3"])
        self.assertEqual(self.houses(cycle="custom", to="2026-04-05"), ["2", "3"])
        self.assertEqual(self.houses(cycle="custom", **{"from": "2026-04-01"}), ["1"])
        self.assertEqual(self.houses(cycle="custom"), ["1", "2"])

    def test_phase_and_bill_filters(self):
        self.completed("1")
        self.completed("2", phase_two_material_date=None)
        self.completed("3", phase_one_material_date=None, phase_three_material_date=DAY(2026, 9, 12))
        self.bill_for("2")
        self.assertEqual(self.houses(phase="p3"), ["1", "2"])
        self.assertEqual(self.houses(phase="p2"), ["2"])
        self.assertEqual(self.houses(phase="p1"), ["3"])
        self.assertEqual(self.houses(phase="st"), ["1", "2", "3"])
        self.assertEqual(self.houses(bill="yes"), ["2"])
        self.assertEqual(self.houses(bill="no"), ["1", "3"])
        self.assertEqual(self.houses(bill="yes", phase="p1"), [])

    def test_a_written_off_house_is_left_out(self):
        self.completed("42", status="7")
        self.assertEqual(self.houses(), [])


class AccessTests(CompletedCase):
    def urls(self):
        return [reverse("invoices:not_given"), reverse("invoices:not_given_json"),
                reverse("invoices:download", args=["completed_not_given"])]

    def test_only_the_accounts_team(self):
        self.client.force_login(make_user("dataperson", "Data", str(self.city)))
        for url in self.urls():
            self.assertEqual(self.client.get(url, {"city": self.city.id}).status_code, 403, url)

    def test_signed_out(self):
        page, data, file = self.urls()
        self.assertEqual(self.client.get(page).status_code, 302)
        self.assertEqual(self.client.get(data).status_code, 401)
        self.assertEqual(self.client.get(file).status_code, 302)

    def test_another_city_is_not_shown(self):
        pune = sanitation_city(make_city("Pune"))
        self.completed("99", slum=make_slum(pune, name="Far", code="FA1"))
        self.assertEqual(self.answer_of(city=pune.id).status_code, 400)
        self.client.force_login(self.accounts)
        book = self.client.get(reverse("invoices:download", args=["completed_not_given"]), {"city": pune.id, "fy": "all"})
        sheet = openpyxl.load_workbook(io.BytesIO(book.content)).active
        self.assertEqual([row[1] for row in sheet.iter_rows(min_row=2, values_only=True)], [])

    def test_only_get(self):
        self.client.force_login(self.accounts)
        for url in self.urls():
            self.assertEqual(self.client.post(url).status_code, 405, url)


class DownloadTests(CompletedCase):
    def rows(self, **asked):
        self.client.force_login(self.accounts)
        response = self.client.get(reverse("invoices:download", args=["completed_not_given"]), dict({"city": self.city.id}, **asked))
        self.assertEqual(response.status_code, 200)
        self.name = response["Content-Disposition"]
        return list(openpyxl.load_workbook(io.BytesIO(response.content)).active.iter_rows(values_only=True))

    def test_the_file_holds_what_the_page_shows(self):
        self.completed("42", comment="=1+1\x0b")
        self.completed("142")
        self.completed("7", completion_date=DAY(2024, 5, 1))
        self.bill_for("42")
        header, first, second = self.rows()
        self.assertEqual(header, ("Slum", "House", "Completed on", "Not given", "Bill no.", "Comment"))
        self.assertEqual(first, (self.slum.name, "42", datetime.datetime(2026, 10, 1), DOOR, "DR/9", "=1+1"))
        self.assertEqual(second[1], "142")
        self.assertIn("completed-not-given-navi-mumbai-2025-04-01-to-", self.name)
        self.assertEqual([row[1] for row in self.rows(house="42")[1:]], ["42"])
        self.assertEqual([row[1] for row in self.rows(bill="no")[1:]], ["142"])
        self.assertEqual([row[1] for row in self.rows(fy="2024-25")[1:]], ["7"])
        self.assertEqual([row[1] for row in self.rows(fy="all")[1:]], ["7", "42", "142"])
        self.assertIn("all-years", self.name)

    def test_the_other_downloads_keep_their_year(self):
        name, data = downloads.workbook("purchase_register", self.city, TODAY)
        self.assertEqual(name, "purchase-register-navi-mumbai-2026-04-01-to-2026-12-12.xlsx")


class BillPageTests(CompletedCase, CheckCase):
    def notes(self, **fields):
        return [remark for remark in self.remarks(**fields) if remark.code == "A34"]

    def test_the_note_names_the_houses_of_the_phase_and_never_stops_the_bill(self):
        self.completed("86", phase_one_material_date=None, phase_three_material_date=DAY(2026, 9, 12))
        self.completed("298", phase_one_material_date=None, phase_three_material_date=DAY(2026, 9, 12))
        self.completed("300")
        note, = self.notes()
        self.assertEqual(note.kind, checks.REMARK)
        self.assertEqual(note.text, "Completed, Phase 1 not given: houses 86, 298. No Phase 1 to bill for them.")
        bill = bills.save(self.form(bill_total=str(self.total())), self.accounts_user(), finish=True, today=TODAY)[0]
        self.assertEqual(bill.status, "entered")

    def test_one_house(self):
        self.completed("86", phase_two_material_date=None)
        self.assertEqual(self.notes(), [])
        note, = self.notes(vendor=self.navkar, groups=[{"challan": "ch-2"}])
        self.assertEqual(note.text, "Completed, Phase 2 not given: house 86. No Phase 2 to bill for it.")

    def test_two_challans_of_a_phase_say_it_once(self):
        self.completed("86", phase_one_material_date=None)
        self.challan("ch-5", "131", ["hh-2"])
        self.assertEqual(len(self.notes(groups=[{"challan": "ch-1"}, {"challan": "ch-5"}])), 1)

    def test_a_bill_over_two_slums_names_the_slum(self):
        second = make_slum(self.city, name="Second", code="SE1")
        self.household("hh-9", "900", slum=second)
        self.challan("ch-9", "139", ["hh-9"], slum=second)
        self.completed("86", phase_one_material_date=None)
        self.completed("86", slum=second, phase_one_material_date=None)
        self.assertEqual({note.text for note in self.notes(groups=[{"challan": "ch-1"}, {"challan": "ch-9"}])}, {
            "Completed, Phase 1 not given in {}: house 86. No Phase 1 to bill for it.".format(name)
            for name in (self.slum.name, "Second")})

    def test_a_long_list_is_shortened(self):
        for number in range(501, 516):
            self.completed(str(number), phase_one_material_date=None)
        note, = self.notes()
        self.assertIn("512 and 3 more (all on the Invoices overview). No Phase 1", note.text)
        self.assertEqual(len(note.where["houses"]), 15)

    def test_a_house_of_the_challan_is_told_about_its_items_only_once(self):
        """House 415 is on the challan: the bill page already says an item of it is missing (A30)."""
        from survey.models import Record
        visit = Record.objects.get(external_id="tr-hh-1")
        visit.household_number = "415"
        visit.save()
        self.answer(visit, "Phase 1 items given", coded="Cement")
        self.completed("415", source_form=ToiletConstruction.FORM_TRACKING)
        self.assertEqual([row["not_given"] for row in self.answer_of().json()["rows"]], ["Bricks, Sand, " + DOOR])
        self.assertEqual(self.notes(), [])

    def tracked(self, number, items, **fields):
        """A completed Tracking house (not on the bill's challan) with these Phase 1 items."""
        self.completed(number, source_form=ToiletConstruction.FORM_TRACKING, phase_three_material_date=DAY(2026, 9, 12), **fields)
        visit = self.record("program_encounter", "tr-" + number, subject="hh-" + number, number=number,
                            encounter_type="Toilet Material & Construction Tracking")
        for item in items:
            self.answer(visit, "Phase 1 items given", coded=item)

    def test_an_item_is_named_only_when_the_bill_has_a_line_for_it(self):
        self.tracked("500", ["Cement", "River sand"])
        self.assertEqual([note.text for note in self.notes()], ["Completed, Bricks not given: house 500. No bricks to bill for it."])
        seller = make_vendor(self.city, "Cement House", "none")
        AvniVendorName.objects.create(avni_name="Cement House", vendor=seller, confirmed_by=self.admin, confirmed_on=NOW)
        add_rate(seller, self.cement, "340", "0", DAY(2026, 11, 1), self.admin)
        self.household("hh-7", "700")
        self.tracking("hh-7", p1_vendors=("Cement House",))
        self.challan("ch-7", "137", ["hh-7"])
        self.assertEqual(self.notes(vendor=seller, groups=[{"challan": "ch-7"}]), [])

    def test_a_house_with_a_bill_for_the_missing_thing_says_so(self):
        self.tracked("500", ["Cement", "River sand"])
        self.tracked("501", ["Cement", "River sand"])
        self.bill_for("500", self.bricks, "BR/3")
        self.assertEqual([note.text for note in self.notes()],
                         ["Completed, Bricks not given: houses 500 (already on bill BR/3), 501. No bricks to bill for it."])
        self.bill_for("501", self.bricks, "BR/4")
        self.assertEqual([note.text for note in self.notes()],
                         ["Completed, Bricks not given: houses 500 (already on bill BR/3), 501 (already on bill BR/4)."])

    def test_old_completions_are_not_brought_up(self):
        self.completed("86", phase_one_material_date=None, completion_date=DAY(2024, 5, 1))
        self.assertEqual(self.notes(), [])

    def test_no_such_house_no_note(self):
        self.assertEqual(self.notes(), [])
