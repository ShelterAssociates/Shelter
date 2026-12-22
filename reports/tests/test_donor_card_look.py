"""How the card is drawn: slum rows, up to nine cards and photos, one page that grows, and old versions as they were."""

import re
from datetime import date

from reports.models import BeneficiaryIndicator
from reports.services.donor_card import card_data, card_html, page_percent, save_project_settings, version_card
from reports.services.monthly_report_service import initialize_beneficiary_values, initialize_monthly_work_progress
from reports.tests.support import add_photo_row, draw, make_month
from reports.tests.test_donor_card import CardTestCase
from survey.tests.support import make_slum


class LookTestCase(CardTestCase):
    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.project = self.month.project_report

    def add_slums(self, count):
        city = self.project.project_locations.first().electoral_ward.administrative_ward.city
        self.project.project_locations.add(*[make_slum(city, "Slum %d, East" % n, "S%d" % n) for n in range(count)])
        initialize_monthly_work_progress(self.month)

    def show_people(self, count):
        ids = [BeneficiaryIndicator.objects.create(name="Group %d" % n).id for n in range(count)]
        save_project_settings(self.project, {"indicators": ids})
        initialize_beneficiary_values(self.month)

    def html(self, **options):
        return card_html(card_data(self.month), **options)

    def body(self, **options):
        return self.html(**options).split("<body>")[1]


class SlumRowTests(LookTestCase):
    def test_two_slums_stay_columns(self):
        body = self.body()

        self.assertNotIn("by-slum", body)
        self.assertIn("<th>Parameter</th>", body)
        self.assertIn("Shastri Nagar; Gholai Nagar", body)

    def test_from_three_slums_each_is_a_row_with_a_total(self):
        self.add_slums(1)
        for number, row in enumerate(self.month.work_progress.filter(
                parameter__name="Toilets Completed").order_by("location_id"), start=1):
            row.value = number * 10
            row.save()

        body = self.body()

        self.assertIn('class="work-progress by-slum"', body)
        self.assertIn("<th>Slum</th>", body)
        self.assertNotIn("<th>Parameter</th>", body)
        table = body[body.index("by-slum"):body.index("section-title teal")]
        self.assertEqual(re.findall(r"<tr[^>]*>\s*<td>([^<]*)</td>", table),
                         ["Shastri Nagar", "Gholai Nagar", "Slum 0, East", "Total"])
        self.assertIn("<td>Total</td>\n<td>0</td><td>60</td>", table)

    def test_every_number_can_still_be_typed_on_the_card(self):
        self.add_slums(3)
        body = self.body()

        for row in self.month.work_progress.all():
            self.assertIn('data-field="work:%d"' % row.id, body)

    def test_places_are_told_apart_when_a_name_has_a_comma(self):
        self.add_slums(2)

        self.assertIn("Slum 0, East; Slum 1, East", self.body())

    def test_no_rows_chosen_leaves_the_table_out(self):
        self.add_slums(2)
        save_project_settings(self.project, {"parameters": []})

        self.assertNotIn("<table data-block=\"work_table\"", self.body())


class MoreCardsTests(LookTestCase):
    def rows(self, name, body):
        return [len(re.findall('class="%s"' % name[1], part)) for part in body.split('<div class="%s' % name[0])[1:]]

    def test_up_to_four_cards_and_photos_look_as_before(self):
        self.show_people(4)
        for number in range(4):
            add_photo_row(self.month, "Photo %d" % number)

        body = self.body()

        for mark in ("b-many", "p-many", " tight", "b-icon-box"):
            self.assertNotIn(mark, body)

    def test_five_sit_in_one_row_and_nine_in_two(self):
        for count, rows in ((5, [5]), (6, [3, 3]), (9, [5, 4])):
            BeneficiaryIndicator.objects.filter(name__startswith="Group").delete()
            self.show_people(count)
            body = self.body()
            self.assertEqual(self.rows(("beneficiary b-many", "b-card"), body), rows, count)
            self.assertIn(" tight", body)

    def test_nine_photos_sit_in_two_rows(self):
        for number in range(9):
            add_photo_row(self.month, "Photo %d" % number)

        self.assertEqual(self.rows(("photos p-many", "photo-card"), self.body()), [5, 4])

    def test_a_project_that_never_chose_keeps_its_first_four(self):
        for number in range(5):
            BeneficiaryIndicator.objects.create(name="Later %d" % number)
        initialize_beneficiary_values(self.month)

        self.assertEqual(len(card_data(self.month)["beneficiaries"]), 4)

    def test_photo_nine_can_be_moved(self):
        for number in range(9):
            add_photo_row(self.month, "Photo %d" % number)
        self.month.card_settings = {"layout": {"photo:9": {"dx": 3, "dy": 0}}}
        self.month.save()

        self.assertRegex(self.body(), r'data-block="photo:9" style="position:relative;left:3px;top:0px"')


class PageSizeTests(LookTestCase):
    def test_a4_unless_a_size_is_given(self):
        html = self.html()

        self.assertIn("@page { size: A4; margin: 0; }", html)
        self.assertIn("width: 8.2700in; height: 11.6900in", html)

    def test_the_page_grows_in_a4_shape(self):
        html = self.html(page=120)

        self.assertIn("@page { size: 9.9240in 14.0280in; margin: 0; }", html)
        self.assertIn("width: 9.9240in; height: 14.0280in", html)

    def test_only_whole_sizes_from_100_to_125_are_taken(self):
        self.assertEqual([page_percent(raw) for raw in (100, 125, 99, 126, None, "110", True, 110.5, 10 ** 9)],
                         [100, 125, None, None, None, None, None, None, None])
        self.assertIn("size: A4;", self.html(page="1in; } body { display: none"))


class TotalsLineTests(LookTestCase):
    def test_the_card_says_its_numbers_are_totals(self):
        self.assertNotIn("numbers are totals", self.html())

        self.project.start_month = date(2025, 4, 1)
        self.project.save()

        html = card_html(card_data(type(self.month).objects.get(pk=self.month.pk)))
        self.assertIn("(numbers are totals from Apr 2025 to Feb 2026)", html)


class OldVersionTests(LookTestCase):
    """A version finished before this look keeps the one it was sent with."""

    def test_an_old_snapshot_draws_as_it_did(self):
        self.add_slums(4)
        snapshot = card_data(self.month)
        del snapshot["look"], snapshot["page"]
        version = self.month.versions.create(number=1, snapshot=snapshot, created_by=self.project.sponsor_project.created_by)

        card = version_card(version)
        body = draw(card).split("<body>")[1]

        self.assertEqual((card["look"], card["page"]), (1, 100))
        self.assertIn("<th>Parameter</th>", body)
        self.assertIn("Shastri Nagar, Gholai Nagar", body)
        for mark in ("by-slum", "new-look", " tight", "numbers are totals"):
            self.assertNotIn(mark, body)

    def test_a_damaged_size_in_a_snapshot_falls_back_to_a4(self):
        version = self.month.versions.create(
            number=1, snapshot=dict(card_data(self.month), page="900", look="x"),
            created_by=self.project.sponsor_project.created_by)

        self.assertEqual((version_card(version)["look"], version_card(version)["page"]), (1, 100))
