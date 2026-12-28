"""Export to Excel on the Missing page: what the filters show, every page of it, for the user's cities only."""

import io

from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from verification.models import Gap, Item, OPEN_STATUSES
from verification.tests.qa_support import Base
from verification.tests.support import make_city, make_slum


class MissingExportTests(Base):
    def setUp(self):
        super().setUp()
        Gap.objects.all().delete()
        self.quiet = make_slum(self.city, name="Quiet Nagar", code="QN1")
        self.gap("no_challan", "42", "p3", detail={"given": "2026-12-09"})
        self.gap("no_challan", "42", "p1")
        self.gap("no_photo", "7", "p1", slum=self.quiet)

    def gap(self, kind, house, phase="", slum=None, city=None, **fields):
        return Gap.objects.create(kind=kind, slum=slum or self.slum, city=city or self.city, household_number=house,
                                  phase=phase, **fields)

    def book(self, **query):
        response = self.client.get(reverse("verification:missing"), dict(query, format="xlsx"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        self.assertIn(".xlsx", response["Content-Disposition"])
        return load_workbook(io.BytesIO(response.content))

    def lines(self, **query):
        return [list(row) for row in self.book(**query).worksheets[0].iter_rows(min_row=2, values_only=True)]

    def shown(self, **query):
        rows = self.client.get(reverse("verification:missing"), query).context["pager"].paginator.object_list
        return sorted((row["slum"].name, row["house"], gap["kind_name"], gap["phase_name"]) for row in rows for gap in row["gaps"])

    def test_every_filter_gives_the_papers_the_page_shows(self):
        for query in ({}, {"kind": "no_challan"}, {"q": "quiet"}, {"house": "42"}, {"slum": self.quiet.pk},
                      {"city": self.city.pk}, {"city": self.city.pk, "kind": "no_challan", "q": self.slum.name, "house": "42"},
                      {"kind": "no_factsheet"}, {"city": "abc", "slum": "²"}):
            with self.subTest(query=query):
                exported = sorted((row[0], row[2], row[3], row[4] or "") for row in self.lines(**query))
                self.assertEqual(exported, self.shown(**query))
        self.assertEqual(len(self.lines(kind="no_challan")), 2)
        self.assertEqual(self.lines(kind="no_factsheet"), [])

    def test_a_line_says_what_where_since_when_and_what_to_do(self):
        row = [row for row in self.lines(house="42") if row[5]][0]
        self.assertEqual(row[:6], [self.slum.name, "Thane", "42", "Material given, no challan", "Phase 3 (door)", "09-12-2026"])
        self.assertIn("Upload the challan", row[6])
        self.assertEqual(row[8], 0)

    def test_every_page_is_in_the_file(self):
        for number in range(100, 230):
            self.gap("no_challan", str(number), "p2")
        page = self.client.get(reverse("verification:missing"), {"kind": "no_challan", "page": 2})
        self.assertGreater(page.context["pager"].paginator.num_pages, 1)
        self.assertEqual(len(self.lines(kind="no_challan", page=2)), page.context["missing_total"])

    def test_to_check_is_exported_with_its_filters(self):
        self.assertEqual(len(self.lines(view="check")), Item.objects.filter(status__in=OPEN_STATUSES).count())
        self.assertGreater(len(self.lines(view="check", house="42")), 0)
        self.assertEqual(self.lines(view="check", q="quiet"), [])

    def test_the_filters_are_written_in_the_file(self):
        used = dict(self.book(city=self.city.pk, kind="no_challan", house="42")["Filters used"].iter_rows(min_row=2, values_only=True))
        self.assertEqual((used["City"], used["What is missing"], used["House"], used["Papers"]),
                         ("Thane", "Material given, no challan", "42", 2))
        used = dict(self.book(slum=self.quiet.pk)["Filters used"].iter_rows(min_row=2, values_only=True))
        self.assertEqual(used["Slum"], "Quiet Nagar")

    def test_other_cities_and_closed_gaps_stay_out(self):
        pune = make_city("Pune")
        self.gap("no_challan", "9", "p1", slum=make_slum(pune, name="Far Nagar", code="FN1"), city=pune)
        self.gap("no_challan", "8", "p1", closed_on=timezone.now(), closed_as="corrected")
        self.as_user(self.user("reader", "Thane"))
        self.assertEqual({row[2] for row in self.lines()}, {"42", "7"})
        self.assertEqual(self.lines(city=pune.pk), [])

    def test_text_that_looks_like_a_formula_or_holds_control_characters_is_safe(self):
        self.gap("no_challan", "=1+1", "p1")
        self.gap("no_challan", "5\x0b", "p1")
        houses = {row[2] for row in self.lines()}
        self.assertTrue({"'=1+1", "5"} <= houses, houses)

    def test_the_button_keeps_the_filters_and_signed_out_people_get_nothing(self):
        html = self.client.get(reverse("verification:missing"), {"slum": self.quiet.pk}).content.decode("utf-8")
        self.assertIn('name="format" value="xlsx"', html)
        self.assertIn('name="slum" value="{}"'.format(self.quiet.pk), html)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("verification:missing"), {"format": "xlsx"}).status_code, 302)
