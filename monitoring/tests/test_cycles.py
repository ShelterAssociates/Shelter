import datetime

from django.test import SimpleTestCase
from django.utils import timezone

from monitoring import cycles

D = datetime.date


def at(*parts):
    return timezone.make_aware(datetime.datetime(*parts))


class CycleOfTests(SimpleTestCase):
    def test_days_belong_to_a_cycle(self):
        self.assertEqual(cycles.cycle_of(D(2026, 12, 6)), (D(2026, 12, 6), D(2026, 12, 20)))
        self.assertEqual(cycles.cycle_of(D(2026, 12, 20)), (D(2026, 12, 6), D(2026, 12, 20)))
        self.assertEqual(cycles.cycle_of(D(2026, 12, 21)), (D(2026, 12, 21), D(2027, 1, 5)))
        self.assertEqual(cycles.cycle_of(D(2027, 1, 3)), (D(2026, 12, 21), D(2027, 1, 5)))
        self.assertEqual(cycles.cycle_of(D(2027, 1, 5)), (D(2026, 12, 21), D(2027, 1, 5)))
        self.assertEqual(cycles.cycle_of(D(2027, 2, 28)), (D(2027, 2, 21), D(2027, 3, 5)))
        self.assertEqual(cycles.cycle_of(D(2027, 3, 1)), (D(2027, 2, 21), D(2027, 3, 5)))

    def test_neighbours(self):
        cycle = cycles.cycle_of(D(2026, 12, 10))
        self.assertEqual(cycles.cycle_after(cycle), (D(2026, 12, 21), D(2027, 1, 5)))
        self.assertEqual(cycles.cycle_before(cycle), (D(2026, 11, 21), D(2026, 12, 5)))
        self.assertEqual(cycles.cycle_before(cycles.cycle_of(D(2027, 1, 10))), (D(2026, 12, 21), D(2027, 1, 5)))

    def test_closing_day_and_label(self):
        self.assertEqual(cycles.closing_day(cycles.cycle_of(D(2026, 12, 10))), D(2026, 12, 21))
        self.assertEqual(cycles.label(cycles.cycle_of(D(2026, 12, 10))), "6-20 Dec 2026")
        self.assertEqual(cycles.label(cycles.cycle_of(D(2026, 12, 25))), "21 Dec 2026-5 Jan 2027")
        self.assertEqual(cycles.label(cycles.cycle_of(D(2026, 11, 25))), "21 Nov-5 Dec 2026")


class MailDaysTests(SimpleTestCase):
    def days(self, day, holidays=frozenset()):
        return cycles.mail_days(cycles.cycle_of(day), holidays)

    def test_the_six_cycle_table(self):
        self.assertEqual(self.days(D(2026, 12, 10)), (D(2026, 12, 22), D(2026, 12, 23), D(2026, 12, 24)))
        self.assertEqual(self.days(D(2026, 12, 25)), (D(2027, 1, 7), D(2027, 1, 8), D(2027, 1, 11)))
        self.assertEqual(self.days(D(2027, 1, 10), {D(2027, 1, 26)}), (D(2027, 1, 22), D(2027, 1, 25), D(2027, 1, 27)))
        self.assertEqual(self.days(D(2027, 1, 25)), (D(2027, 2, 8), D(2027, 2, 9), D(2027, 2, 10)))
        self.assertEqual(self.days(D(2027, 2, 10)), (D(2027, 2, 22), D(2027, 2, 23), D(2027, 2, 24)))
        self.assertEqual(self.days(D(2027, 2, 25)), (D(2027, 3, 8), D(2027, 3, 9), D(2027, 3, 10)))

    def test_friday_closing_goes_to_monday_and_tuesday(self):
        self.assertEqual(D(2026, 8, 21).weekday(), 4)
        first, second, update = self.days(D(2026, 8, 10))
        self.assertEqual((first, second, update), (D(2026, 8, 24), D(2026, 8, 25), D(2026, 8, 26)))

    def test_holiday_on_a_mail_day_is_skipped(self):
        first, second, _ = self.days(D(2026, 12, 10), {D(2026, 12, 22)})
        self.assertEqual((first, second), (D(2026, 12, 23), D(2026, 12, 24)))

    def test_weekend_and_holidays_are_not_working(self):
        self.assertFalse(cycles.is_working(D(2026, 12, 19), set()))
        self.assertFalse(cycles.is_working(D(2026, 12, 20), set()))
        self.assertFalse(cycles.is_working(D(2026, 12, 25), {D(2026, 12, 25)}))
        self.assertTrue(cycles.is_working(D(2026, 12, 24), set()))


class ReviewTests(SimpleTestCase):
    def test_review_cycle_follows_the_end_day(self):
        self.assertEqual(cycles.review_cycle(D(2026, 12, 20)).start, D(2026, 12, 6))
        self.assertEqual(cycles.review_cycle(D(2026, 12, 22)).start, D(2026, 12, 6))
        self.assertEqual(cycles.review_cycle(D(2027, 1, 4)).start, D(2026, 12, 6))
        self.assertEqual(cycles.review_cycle(D(2027, 1, 5)).start, D(2026, 12, 21))
        self.assertEqual(cycles.review_cycle(D(2027, 1, 6)).start, D(2026, 12, 21))
        self.assertEqual(cycles.review_cycle(D(2027, 1, 21)).start, D(2027, 1, 6))

    def test_cycles_from_the_floor_newest_first(self):
        found = cycles.cycles_from(D(2026, 11, 21), D(2026, 12, 20))
        self.assertEqual([cycle.start for cycle in found], [D(2026, 12, 6), D(2026, 11, 21)])
        found = cycles.cycles_from(D(2026, 11, 21), D(2026, 12, 21))
        self.assertEqual(found[0].start, D(2026, 12, 21))


class FilingRuleTests(SimpleTestCase):
    def test_given_4_dec_filed_5_6_7_counts_in_the_old_cycle_and_8_in_the_new(self):
        old = cycles.cycle_of(D(2026, 12, 4))
        for day in (4, 5, 6, 7):
            self.assertEqual(cycles.counted_in(D(2026, 12, 4), at(2026, 12, day, 10), set()), old)
        self.assertEqual(cycles.counted_in(D(2026, 12, 4), at(2026, 12, 8, 10), set()), cycles.cycle_of(D(2026, 12, 8)))

    def test_filed_on_the_first_mail_day_is_not_late(self):
        self.assertFalse(cycles.filed_late(D(2026, 12, 20), at(2026, 12, 22, 23, 0), set()))
        self.assertTrue(cycles.filed_late(D(2026, 12, 20), at(2026, 12, 23, 1, 0), set()))

    def test_ist_day_uses_local_time(self):
        moment = datetime.datetime(2026, 12, 21, 18, 30, tzinfo=datetime.timezone.utc)
        self.assertEqual(cycles.ist_day(moment), D(2026, 12, 22))

    def test_no_filing_time_counts_by_the_given_date(self):
        self.assertEqual(cycles.counted_in(D(2026, 12, 4), None, set()), cycles.cycle_of(D(2026, 12, 4)))
