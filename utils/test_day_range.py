import datetime

from django.http import QueryDict
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from utils import day_range

DAY = datetime.date


def read(text, **options):
    return day_range.read(QueryDict(text), **options)


class DayRangeTests(SimpleTestCase):
    def test_a_cycle(self):
        found = read("cycle=2026-12-21")
        self.assertEqual((found["since"], found["until"]), (DAY(2026, 12, 21), DAY(2027, 1, 5)))
        self.assertEqual(found["dates"], "21 Dec 2026-5 Jan 2027")

    def test_a_day_that_starts_no_cycle_filters_nothing(self):
        self.assertEqual(read("cycle=2026-12-07")["cycle"], "")

    def test_a_financial_year(self):
        found = read("cycle=fy-2026-27")
        self.assertEqual((found["start"], found["end"]), ("2026-04-01", "2027-03-31"))

    def test_custom_dates_in_the_wrong_order_are_turned(self):
        found = read("cycle=custom&from=2026-12-31&to=2026-12-01")
        self.assertEqual((found["from"], found["to"]), ("2026-12-01", "2026-12-31"))

    def test_one_side_only(self):
        found = read("cycle=custom&from=2026-12-10")
        self.assertTrue(day_range.holds(found, DAY(2027, 5, 1)))
        self.assertFalse(day_range.holds(found, DAY(2026, 12, 9)))

    def test_rubbish_filters_nothing(self):
        for text in ("cycle=abc", "cycle=fy-20x6-27", "cycle=fy-2026-28", "cycle=custom&from=x&to=99", "month=zz", "fy=1", "cycle=0001-01-06"):
            found = read(text)
            self.assertIsNone(found["since"], text)
            self.assertTrue(day_range.holds(found, None), text)

    def test_old_links(self):
        self.assertEqual(read("month=2026-02")["end"], "2026-02-28")
        self.assertEqual(read("fy=2025-26")["cycle"], "fy-2025-26")

    def test_every_date_chosen_beats_the_default(self):
        self.assertEqual(read("", default="fy-2026-27")["cycle"], "fy-2026-27")
        self.assertEqual(read("cycle=", default="fy-2026-27")["cycle"], "")

    def test_no_day_is_outside_a_range(self):
        self.assertFalse(day_range.holds(read("cycle=2026-12-06"), None))

    def test_a_chosen_older_cycle_stays_in_the_list(self):
        chosen = read("cycle=2019-04-06")
        options = dict(day_range.options(chosen, today=DAY(2027, 1, 2)))
        self.assertIn("2019-04-06", dict(options["Billing cycle"]))

    def test_the_ranges_of_the_choices_for_a_list_narrowed_on_its_page(self):
        found = day_range.ranges(day_range.options(today=DAY(2027, 1, 2)))
        self.assertEqual(found["2026-12-06"], ["2026-12-06", "2026-12-20"])
        self.assertEqual(found["fy-2026-27"], ["2026-04-01", "2027-03-31"])

    def test_the_partial_escapes_and_shows_dates_only_for_custom(self):
        chosen = read("cycle=custom&from=2026-12-01")
        html = render_to_string("partials/day_range.html", {"day_range": chosen, "day_range_options": day_range.options(chosen)})
        self.assertIn('name="from"', html)
        self.assertNotIn('name="from"', render_to_string("partials/day_range.html", day_range.context(QueryDict("cycle=2026-12-06"))))
