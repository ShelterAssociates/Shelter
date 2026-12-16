"""Accounts invoice items for houses whose number has a letter (565A).

Such a house is entered as text inside the list, [415, "565A"], and from there on it is billed, checked for
repeats and reported exactly like a house with a plain number. 565A and 565 are two different houses; 565A,
565a and 0565A are the same one.
"""

import datetime
import io
import json

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone
from openpyxl import load_workbook

from graphs.models import HouseholdData
from avni.tests.support import make_slum
from mastersheet.models import Invoice, InvoiceItems, MaterialType, ToiletConstruction
from mastersheet.sheet import challans, legacy
from mastersheet.tests.test_financial_values import INVOICE_URL, FinanceCase
from sponsor.models import Sponsor, SponsorProject, SponsorProjectDetails

AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
HOUSE_COLUMN = 7
AMOUNT_COLUMN = 19


def refusal(response):
    """What a refused page tells the user about the household numbers."""
    said = []
    for inline in response.context["inline_admin_formsets"]:
        said += [str(error) for error in inline.formset.non_form_errors()]
        for errors in inline.formset.errors:
            said += [str(error) for error in errors.get("household_numbers", [])]
    said += [str(error) for error in response.context["adminform"].form.errors.get("household_numbers", [])]
    return " | ".join(said)


class AccountsCase(FinanceCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.bricks = MaterialType.objects.create(name="Bricks", display_flag=True, display_order=2)

    def stored(self, households, number="OLD", material=None, slum=None, phase="1"):
        """An invoice item already in the database, its houses kept exactly as given (the way old rows are)."""
        invoice = Invoice.objects.create(vendor=self.vendor, invoice_number=number,
                                         invoice_date=datetime.date(2026, 10, 1),
                                         created_by=self.admin, modified_by=self.admin)
        item = InvoiceItems.objects.create(invoice=invoice, material_type=material or self.material,
                                           slum=slum or self.slum, household_numbers=[], phase=phase, quantity=10,
                                           rate=100, created_by=self.admin, modified_by=self.admin)
        InvoiceItems.objects.filter(pk=item.pk).update(household_numbers=households)
        invoice.recalculate_totals()
        item.refresh_from_db()
        return item

    def post_lines(self, lines, number="INV-1", invoice=None, transport="0"):
        """Add an invoice with several item lines, or save an existing one again (lines then carry their id)."""
        data = {
            "vendor": self.vendor.id, "invoice_number": number, "invoice_date": "2026-11-01", "total": "0",
            "loading_unloading_charges": "0", "transport_charges": transport, "roundoff": "0", "final_total": "0",
            "invoiceitems_set-TOTAL_FORMS": str(len(lines)),
            "invoiceitems_set-INITIAL_FORMS": str(sum(1 for line in lines if "id" in line)),
            "invoiceitems_set-MIN_NUM_FORMS": "1", "invoiceitems_set-MAX_NUM_FORMS": "1000",
        }
        for index, line in enumerate(lines):
            prefix = "invoiceitems_set-%d-" % index
            data.update({
                prefix + "material_type": line.get("material", self.material).id,
                prefix + "phase": line.get("phase", "1"), prefix + "slum": line.get("slum", self.slum).id,
                prefix + "household_numbers": line["households"], prefix + "quantity": "10", prefix + "unit": "2",
                prefix + "rate": "100", prefix + "tax": line.get("tax", "0"), prefix + "total": "0",
            })
            if "id" in line:
                data.update({prefix + "id": line["id"], prefix + "invoice": invoice.id})
        url = "/accounts/mastersheet/invoice/%d/change/" % invoice.id if invoice else INVOICE_URL
        return self.client.post(url, data)

    def post_item(self, item, households):
        """Save one item on its own admin page."""
        return self.client.post("/accounts/mastersheet/invoiceitems/%d/change/" % item.id, {
            "invoice": item.invoice_id, "material_type": item.material_type_id, "phase": "1", "slum": item.slum_id,
            "household_numbers": households, "quantity": "10", "unit": "2", "rate": "100", "tax": "0", "total": "0",
        })

    def houses(self, number="INV-1"):
        return InvoiceItems.objects.get(invoice__invoice_number=number).household_numbers

    def assert_saved(self, response):
        self.assertEqual(response.status_code, 302, response.status_code == 200 and refusal(response))

    def assert_refused(self, response, *named):
        self.assertEqual(response.status_code, 200)
        said = refusal(response)
        for text in named:
            self.assertIn(text, said)
        return said


class EntryTests(AccountsCase):
    def test_a_house_with_a_letter_is_saved_next_to_plain_ones(self):
        self.assert_saved(self.post_invoice(households='[415, "565A"]', item_total="0"))
        self.assertEqual(self.houses(), [415, "565A"])

    def test_the_entry_page_says_how_to_type_a_number_with_a_letter(self):
        self.assertContains(self.client.get(INVOICE_URL), "double quotes around a number that has a letter")

    def test_a_saved_list_is_shown_back_the_way_it_is_typed(self):
        self.assert_saved(self.post_invoice(households='[415, "565a"]'))
        page = self.client.get("/accounts/mastersheet/invoice/%d/change/" % Invoice.objects.get().id)
        self.assertContains(page, "[415, &quot;565A&quot;]")

    def test_plain_numbers_are_stored_as_they_always_were(self):
        self.assert_saved(self.post_invoice(households="[101, 102, 103]"))
        self.assertEqual(self.houses(), [101, 102, 103])

    def test_a_house_is_stored_one_way_however_it_was_typed(self):
        self.assert_saved(self.post_invoice(households='["415", " 0416 ", "565a", "0566B", " 567c "]'))
        self.assertEqual(self.houses(), [415, 416, "565A", "566B", "567C"])

    def test_each_house_is_billed_once_whatever_its_number(self):
        self.assert_saved(self.post_invoice(households='[101, "102A", 103]', tax="18", transport="50"))
        invoice = Invoice.objects.get()
        self.assertEqual(InvoiceItems.objects.get().total, 3540.0)
        self.assertEqual((invoice.total, invoice.final_total), (3540.0, 3590.0))

    def test_a_house_and_its_lettered_neighbours_are_three_households(self):
        self.assert_saved(self.post_invoice(households='[565, "565A", "565B"]'))
        self.assertEqual(InvoiceItems.objects.get().total, 3000.0)

    def test_what_is_not_a_house_number_is_refused_and_named(self):
        cases = (
            ('["A12"]', "A12"), ('["10#"]', "10#"), ('["565 A"]', "565 A"), ('["565-A"]', "565-A"),
            ('["12/3"]', "12/3"), ('[""]', '""'), ('["abc"]', "abc"), ("[12.5]", "12.5"), ("[-5]", "-5"),
            ("[true]", "true"), ("[null]", "null"), ("[[101]]", "[101]"), ('[{"house": 101}]', "house"),
        )
        for typed, named in cases:
            said = self.assert_refused(self.post_invoice(households=typed), named)
            self.assertIn('[415, "565A"]', said, "the message shows how to type it")
            self.assertFalse(Invoice.objects.exists(), typed)

    def test_only_the_wrong_values_are_named(self):
        said = self.assert_refused(self.post_invoice(households='[415, "A12", "565A", "10#"]'), "A12", "10#")
        before_the_example = said.split("[415")[0]
        self.assertNotIn("415", before_the_example)
        self.assertNotIn("565A", before_the_example)

    def test_a_letter_without_quotes_is_refused_with_the_way_to_type_it(self):
        for typed in ("[415, 565A]", "415, 565A", "565A"):
            self.assert_refused(self.post_invoice(households=typed), '[415, "565A"]')
            self.assertFalse(Invoice.objects.exists(), typed)

    def test_a_single_value_in_place_of_a_list_is_refused(self):
        for typed in ("415", '"565A"', '{"565A": 1}'):
            self.assert_refused(self.post_invoice(households=typed), '[415, "565A"]')
            self.assertFalse(Invoice.objects.exists(), typed)


class RepeatAcrossInvoicesTests(AccountsCase):
    """A house gets a material once: a second invoice item for the same slum, material and house is refused."""

    SAME_HOUSE = (
        ([415], "[415]"), ([415], '["415"]'), ([415], '["0415"]'), ([415], '[" 415 "]'), (["415"], "[415]"),
        (["0415"], "[415]"), (["565A"], '["565A"]'), (["565A"], '["565a"]'), (["565A"], '["0565A"]'),
        (["565A"], '[" 0565a "]'), (["565a"], '["565A"]'), (["0565a"], '["565A"]'),
    )
    OTHER_HOUSE = (
        ([565], '["565A"]'), (["565A"], "[565]"), (["565A"], '["565B"]'), (["56A"], '["565A"]'),
        ([41], "[415]"), ([415], "[4150]"), ([415], '["4150A"]'), (["5A"], '["50A"]'),
    )

    def test_the_same_house_is_caught_however_either_one_was_typed(self):
        for index, (old, typed) in enumerate(self.SAME_HOUSE):
            slum = make_slum(self.vendor.city, "Slum %d" % index, "S%d" % index)
            self.stored(old, number="OLD-%d" % index, slum=slum)
            response = self.post_lines([{"households": typed, "slum": slum}], number="NEW-%d" % index)
            self.assert_refused(response, "OLD-%d" % index)
            self.assertFalse(Invoice.objects.filter(invoice_number="NEW-%d" % index).exists(), (old, typed))

    def test_a_different_house_is_not_a_repeat(self):
        for index, (old, typed) in enumerate(self.OTHER_HOUSE):
            slum = make_slum(self.vendor.city, "Slum %d" % index, "S%d" % index)
            self.stored(old, number="OLD-%d" % index, slum=slum)
            self.assert_saved(self.post_lines([{"households": typed, "slum": slum}], number="NEW-%d" % index))
            self.assertTrue(InvoiceItems.objects.filter(invoice__invoice_number="NEW-%d" % index).exists(), (old, typed))

    def test_the_message_names_the_repeated_houses_and_the_invoice_that_has_them(self):
        self.stored([415, "565A", 700])
        said = self.assert_refused(self.post_invoice(households='[100, "0565a", "415"]'), "415", "565A", "OLD")
        self.assertNotIn("100", said)
        self.assertNotIn("700", said)

    def test_a_refused_repeat_saves_nothing_and_leaves_the_first_invoice_alone(self):
        self.assert_saved(self.post_invoice(number="FIRST", households='[415, "565A"]'))
        self.assert_refused(self.post_invoice(number="SECOND", households='["565a"]'))
        self.assertEqual(list(Invoice.objects.values_list("invoice_number", "total")), [("FIRST", 2000.0)])
        self.assertEqual(self.houses("FIRST"), [415, "565A"])

    def test_the_same_house_can_get_another_material(self):
        self.stored([415, "565A"], material=self.bricks)
        self.assert_saved(self.post_invoice(households='[415, "565A"]'))

    def test_the_same_number_in_another_slum_is_another_house(self):
        self.stored([415, "565A"], slum=make_slum(self.vendor.city, "Other Nagar", "ON1"))
        self.assert_saved(self.post_invoice(households='[415, "565A"]'))

    def test_a_stored_value_that_is_not_a_list_blocks_nothing(self):
        self.stored(1)
        self.assert_saved(self.post_invoice(households='[415, "565A"]'))


class RepeatInsideOneInvoiceTests(AccountsCase):
    def test_two_lines_of_one_material_cannot_share_a_house(self):
        for first, second, named in (("[415, 416]", '["0415"]', "415"), ('["565A"]', '[700, "565a"]', "565A")):
            response = self.post_lines([{"households": first}, {"households": second}])
            self.assert_refused(response, named)
            self.assertFalse(Invoice.objects.exists(), (first, second))

    def test_every_material_line_of_an_invoice_lists_the_same_houses(self):
        """The usual invoice: cement and bricks for the same houses."""
        lines = [{"households": '[415, "565A"]'}, {"households": '[415, "565A"]', "material": self.bricks}]
        self.assert_saved(self.post_lines(lines))
        self.assertEqual([item.household_numbers for item in InvoiceItems.objects.order_by("id")],
                         [[415, "565A"], [415, "565A"]])
        self.assertEqual(Invoice.objects.get().total, 4000.0)

    def test_two_lines_of_one_material_for_different_houses_are_saved(self):
        self.assert_saved(self.post_lines([{"households": "[565]"}, {"households": '["565A"]'}]))
        self.assertEqual(InvoiceItems.objects.count(), 2)

    def test_two_lines_of_one_material_for_two_slums_are_saved(self):
        other = make_slum(self.vendor.city, "Other Nagar", "ON1")
        self.assert_saved(self.post_lines([{"households": '["565A"]'}, {"households": '["565A"]', "slum": other}]))
        self.assertEqual(InvoiceItems.objects.count(), 2)


class EditTests(AccountsCase):
    def saved_invoice(self, households='[415, "565A"]'):
        self.assert_saved(self.post_invoice(households=households))
        invoice = Invoice.objects.get(invoice_number="INV-1")
        return invoice, invoice.invoiceitems_set.get()

    def test_saving_an_invoice_again_does_not_clash_with_itself(self):
        invoice, item = self.saved_invoice()
        self.assert_saved(self.post_lines([{"households": '[415, "565A"]', "id": item.id}], invoice=invoice))
        self.assertEqual(self.houses(), [415, "565A"])
        self.assertEqual(Invoice.objects.get().total, 2000.0)

    def test_a_house_can_be_added_to_a_saved_line(self):
        invoice, item = self.saved_invoice()
        self.assert_saved(self.post_lines([{"households": '[415, "565A", "566b"]', "id": item.id}], invoice=invoice))
        self.assertEqual(self.houses(), [415, "565A", "566B"])
        self.assertEqual(Invoice.objects.get().total, 3000.0)

    def test_a_line_cannot_be_changed_to_a_house_another_invoice_has(self):
        self.stored(["700A"])
        invoice, item = self.saved_invoice()
        response = self.post_lines([{"households": '[415, "0700a"]', "id": item.id}], invoice=invoice)
        self.assert_refused(response, "700A", "OLD")
        self.assertEqual(self.houses(), [415, "565A"])

    def test_a_new_line_on_a_saved_invoice_is_checked_against_its_other_lines(self):
        invoice, item = self.saved_invoice()
        lines = [{"households": '[415, "565A"]', "id": item.id}, {"households": '["565a"]'}]
        self.assert_refused(self.post_lines(lines, invoice=invoice), "565A")
        self.assertEqual(InvoiceItems.objects.count(), 1)

    def test_the_item_page_refuses_a_repeat_with_a_message_not_an_error_page(self):
        self.stored(["700A"])
        invoice, item = self.saved_invoice()
        self.assert_refused(self.post_item(item, '["700a"]'), "700A", "OLD")
        self.assertEqual(self.houses(), [415, "565A"])

    def test_the_item_page_saves_a_house_with_a_letter_and_updates_the_invoice(self):
        invoice, item = self.saved_invoice()
        self.assert_saved(self.post_item(item, '[415, "565a", 600]'))
        self.assertEqual(self.houses(), [415, "565A", 600])
        self.assertEqual(Invoice.objects.get().total, 3000.0)

    def test_an_old_line_that_lists_a_house_twice_can_still_be_saved(self):
        """22 lines on prod repeat a house inside their own list; they are billed twice and stay editable."""
        item = self.stored([317, 317, 400])
        response = self.post_lines([{"households": "[317, 317, 400]", "id": item.id}], number="OLD", invoice=item.invoice)
        self.assert_saved(response)
        self.assertEqual(self.houses("OLD"), [317, 317, 400])
        self.assertEqual(Invoice.objects.get().total, 3000.0)


class DirectSaveTests(AccountsCase):
    """Saves that do not pass the admin form (scripts, the shell) meet the same repeat rule."""

    def new_item(self, households, material=None):
        invoice = Invoice.objects.create(vendor=self.vendor, invoice_number="DIRECT", invoice_date=datetime.date(2026, 11, 1),
                                         created_by=self.admin, modified_by=self.admin)
        return InvoiceItems(invoice=invoice, material_type=material or self.material, slum=self.slum,
                            household_numbers=households, phase="1", created_by=self.admin, modified_by=self.admin)

    def test_the_same_house_is_refused_however_it_is_written(self):
        for old, new in (([415], ["0415"]), (["415"], [415]), (["565A"], ["565a"]), (["0565a"], ["565A"])):
            self.stored(old)
            with self.assertRaises(ValidationError, msg=(old, new)) as refused:
                self.new_item(new).save()
            self.assertIn("OLD", str(refused.exception))
            Invoice.objects.all().delete()

    def test_another_house_or_material_is_saved(self):
        self.stored([565])
        self.new_item(["565A"]).save()
        Invoice.objects.filter(invoice_number="DIRECT").delete()
        self.new_item([565], material=self.bricks).save()
        self.assertEqual(InvoiceItems.objects.count(), 2)

    def test_saving_an_item_again_does_not_clash_with_itself(self):
        item = self.stored([415, "565A"])
        item.quantity = 20
        item.save()
        self.assertEqual(InvoiceItems.objects.get().quantity, 20)


class AccountsReportTests(AccountsCase):
    """The Accounts report (preview, pivot and Excel): one row per house and material."""

    def rows(self, **extra):
        body = {"account_cityname": "", "account_slumname": self.slum.id, "account_start_date": "",
                "account_end_date": ""}
        body.update(extra)
        response = self.client.post("/mastersheet/accounts/data/", body)
        self.assertEqual(response.status_code, 200)
        return response.json()["data"]

    def by_house(self):
        return {row[HOUSE_COLUMN]: row for row in self.rows()}

    def test_a_house_with_a_letter_gets_its_own_row_and_its_share(self):
        self.assert_saved(self.post_invoice(households='[415, "565A"]', transport="100"))
        rows = self.by_house()
        self.assertEqual(sorted(rows, key=str), [415, "565A"])
        self.assertEqual([rows[415][AMOUNT_COLUMN], rows["565A"][AMOUNT_COLUMN]], [1050.0, 1050.0])

    def test_565_and_565A_are_two_rows(self):
        self.assert_saved(self.post_invoice(households='[565, "565A"]'))
        self.assertEqual(sorted(self.by_house(), key=str), [565, "565A"])

    def test_the_toilet_record_is_found_for_the_lettered_house_only(self):
        ToiletConstruction.objects.create(slum=self.slum, household_number="565A",
                                          phase_one_material_date=datetime.date(2026, 10, 20))
        self.assert_saved(self.post_invoice(households='[565, "565a"]'))
        rows = self.by_house()
        self.assertEqual(rows["565A"][-1], "Toilet Record Found")
        self.assertEqual(rows[565][-1], "Toilet Record Not Found")

    def test_the_funder_is_found_for_the_lettered_house_only(self):
        sponsor = Sponsor.objects.create(organization_name="Giver", address="Pune", user=self.admin)
        projects = [SponsorProject.objects.create(name="Project %d" % n, project_type="1", funds_sponsored=1000,
                                                  status="2", created_by=self.admin) for n in range(2)]
        project = [p for p in projects if p.id != 1][0]  # the report leaves out the project with id 1
        SponsorProjectDetails.objects.create(sponsor=sponsor, sponsor_project=project, slum=self.slum,
                                             household_code=["0565A"])
        self.assert_saved(self.post_invoice(households='[565, "565A"]'))
        rows = self.by_house()
        self.assertEqual(rows["565A"][3], project.name)
        self.assertEqual(rows[565][3], "Funder Not Assign")

    def test_the_house_column_sorts_numbers_and_letters_together(self):
        self.assert_saved(self.post_invoice(households='[1000, 415, "565A", 565, "9B"]'))
        for direction, expected in (("asc", ["9B", 415, 565, "565A", 1000]), ("desc", [1000, "565A", 565, 415, "9B"])):
            rows = self.rows(**{"draw": "1", "start": "0", "length": "25", "order[0][column]": str(HOUSE_COLUMN),
                                "order[0][dir]": direction})
            self.assertEqual([row[HOUSE_COLUMN] for row in rows], expected, direction)

    def test_a_plain_number_report_sorts_as_before(self):
        self.assert_saved(self.post_invoice(households="[1000, 415, 9]"))
        rows = self.rows(**{"draw": "1", "start": "0", "length": "25", "order[0][column]": str(HOUSE_COLUMN),
                            "order[0][dir]": "asc"})
        self.assertEqual([row[HOUSE_COLUMN] for row in rows], [9, 415, 1000])

    def test_the_search_finds_a_lettered_house(self):
        self.assert_saved(self.post_invoice(households='[415, "565A"]'))
        rows = self.rows(**{"draw": "1", "start": "0", "length": "25", "search[value]": "565a"})
        self.assertEqual([row[HOUSE_COLUMN] for row in rows], ["565A"])

    def test_the_excel_download_lists_the_lettered_house(self):
        self.assert_saved(self.post_invoice(households='[415, "565A"]'))
        response = self.client.post("/mastersheet/account/excel/", {
            "account_cityname": "", "account_slumname": self.slum.id, "account_start_date": "", "account_end_date": ""})
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(io.BytesIO(response.content)).active
        houses = [row[HOUSE_COLUMN] for row in sheet.iter_rows(min_row=2, values_only=True)]
        self.assertEqual(sorted(houses, key=str), [415, "565A"])


class PhaseCountTests(AccountsCase):
    """The report table counts the houses that got material in each phase, each house once."""

    def setUp(self):
        super().setUp()
        Group.objects.create(name="city:Thane")

    def phase_one(self):
        body = {"tag": "slum", "keys": [self.slum.id], "startDate": None, "endDate": None}
        response = self.client.post("/mastersheet/report_table_accounts/", json.dumps(body),
                                    content_type="application/json", **AJAX)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)[0]["total_material_phase_1"]

    def test_a_lettered_house_counts_once_across_its_material_lines(self):
        lines = [{"households": '[415, "565A"]'}, {"households": '[415, "565a"]', "material": self.bricks}]
        self.assert_saved(self.post_lines(lines))
        self.assertEqual(self.phase_one(), 2)

    def test_565_and_565A_count_as_two(self):
        self.assert_saved(self.post_lines([{"households": "[565]"}, {"households": '["565A"]', "material": self.bricks}]))
        self.assertEqual(self.phase_one(), 2)

    def test_a_house_stored_in_two_ways_still_counts_once(self):
        self.stored([415, "565A"], number="OLD-1")
        self.stored(["0415", "565a"], number="OLD-2", material=self.bricks)
        self.assertEqual(self.phase_one(), 2)


class MastersheetTests(AccountsCase):
    """The mastersheet puts an invoice on the row of the house it names."""

    def test_the_invoice_lands_on_the_lettered_house_not_its_neighbour(self):
        city = self.vendor.city
        for number in ("565", "0565A"):
            HouseholdData.objects.create(household_number=number, slum=self.slum, city=city,
                                         submission_date=timezone.now(), rhs_data={"rhs_uuid": "hh-" + number})
        self.assert_saved(self.post_invoice(households='["565a"]'))
        rows = {row["Household_number"]: row for row in legacy.household_rows(self.slum.id, fetch_rhs=False, fetch_ff=False)}
        self.assertEqual(rows["565A"].get("invoice_numberCement"), "INV-1")
        self.assertNotIn("invoice_numberCement", rows["565"])

    def test_the_challan_register_gives_the_lettered_house_its_share(self):
        self.assert_saved(self.post_invoice(households='[565, "565a"]'))
        lines = challans.invoice_lines(self.slum.id)
        self.assertEqual(sorted(lines), [("565", "p1"), ("565A", "p1")])
        self.assertEqual([lines[("565A", "p1")][0]["amount"], lines[("565", "p1")][0]["amount"]], [1000.0, 1000.0])
