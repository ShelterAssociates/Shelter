"""AVNI stores a day as the UTC instant of India midnight; the console writes a bare day. Both are one day."""

from datetime import date, datetime, timezone

from django.test import SimpleTestCase

from sanitation_desk.services import days


class DayTests(SimpleTestCase):
    def test_an_avni_instant_is_read_as_the_india_day(self):
        self.assertEqual(days.to_day("2026-12-15T18:30:00.000Z"), date(2026, 12, 16))

    def test_a_bare_day_is_that_day(self):
        self.assertEqual(days.to_day("2026-12-16"), date(2026, 12, 16))

    def test_dates_and_datetimes_are_accepted(self):
        self.assertEqual(days.to_day(date(2026, 12, 16)), date(2026, 12, 16))
        self.assertEqual(days.to_day(datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc)), date(2026, 12, 16))

    def test_nothing_and_rubbish_are_no_day(self):
        for value in (None, "", "   ", "not a date"):
            self.assertIsNone(days.to_day(value))

    def test_the_two_stored_forms_of_one_day_are_the_same_day(self):
        self.assertTrue(days.same_day("2026-12-15T18:30:00.000Z", "2026-12-16"))
        self.assertFalse(days.same_day("2026-12-15T18:30:00.000Z", "2026-12-15"))
        self.assertTrue(days.same_day(None, ""))

    def test_days_are_shown_day_first(self):
        self.assertEqual(days.show("2026-12-15T18:30:00.000Z"), "16-12-2026")
        self.assertEqual(days.show(None), "")
