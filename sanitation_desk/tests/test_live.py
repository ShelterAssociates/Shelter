"""Reads from AVNI, and the desk's own call budget."""

from unittest import mock

from django.test import TestCase, override_settings

from avni import paths
from sanitation_desk.services import budget, live, register
from sanitation_desk.tests import support


class LatestTrackingTests(TestCase):
    def test_the_newest_done_tracking_entry_is_used(self):
        api = support.FakeApi({
            paths.program_enrolment("enr-1"): support.enrolment(encounters=("old", "new", "void", "cancel", "other")),
            paths.program_encounter("old"): support.tracking("old", when="2026-12-01T06:00:00.000Z"),
            paths.program_encounter("new"): support.tracking("new", when="2026-12-10T06:00:00.000Z"),
            paths.program_encounter("void"): support.tracking("void", when="2026-12-12T06:00:00.000Z", voided=True),
            paths.program_encounter("cancel"): support.tracking("cancel", when="2026-12-13T06:00:00.000Z",
                                                                cancelled="2026-12-13T07:00:00.000Z"),
            paths.program_encounter("other"): dict(support.tracking("other", when="2026-12-14T06:00:00.000Z"),
                                                   **{"Encounter type": "Daily Reporting"}),
        })
        self.assertEqual(live.latest_tracking(support.household(), api)["ID"], "new")

    def test_other_programs_and_voided_enrolments_are_skipped(self):
        api = support.FakeApi({
            paths.program_enrolment("enr-1"): support.enrolment(program="Health program"),
            paths.program_enrolment("enr-2"): support.enrolment("enr-2", voided=True),
        })
        self.assertIsNone(live.latest_tracking(support.household(enrolments=("enr-1", "enr-2")), api))

    def test_a_household_with_no_enrolment_has_no_tracking(self):
        self.assertIsNone(live.latest_tracking(support.household(enrolments=()), support.FakeApi()))


class ChallanListTests(TestCase):
    def test_live_challans_of_every_location_without_the_voided_ones(self):
        def listing(location):
            return paths.subjects(register.SUBJECT_TYPE, live.EVERYTHING, location, size=live.PAGE_SIZE)
        api = support.FakeApi({
            listing("loc-a"): support.page([support.challan("ch-1"), support.challan("ch-2", voided=True)]),
            listing("loc-b"): support.page([support.challan("ch-3", location="loc-b")]),
        })
        self.assertEqual([c["ID"] for c in live.challans_at(["loc-a", "loc-b"], api)], ["ch-1", "ch-3"])

    def test_the_stamp_avni_keeps_for_the_last_change(self):
        self.assertEqual(live.modified(support.challan(modified="2026-12-16T12:29:35.486Z")), "2026-12-16T12:29:35.486Z")
        self.assertEqual(live.modified({}), "")


@override_settings(SANITATION_DESK_CALLS_PER_MINUTE=3)
class BudgetTests(TestCase):
    def test_calls_are_counted_across_wrappers_and_refused_at_the_cap(self):
        inner = support.FakeApi({paths.subject("hh-1"): support.household()})
        first, second = budget.Api(inner), budget.Api(inner)
        first.get_json(paths.subject("hh-1"))
        second.get_json(paths.subject("hh-1"))
        first.get_json(paths.subject("hh-1"))
        with mock.patch("sanitation_desk.services.budget.sleep", lambda seconds: None):
            with self.assertRaises(budget.Busy):
                second.get_json(paths.subject("hh-1"))
        self.assertEqual(len(inner.calls), 3)

    def test_a_write_is_refused_before_it_is_sent_when_the_budget_cannot_cover_it(self):
        inner = support.FakeApi()
        api = budget.Api(inner)
        self.assertTrue(budget.spend(3))
        with mock.patch("sanitation_desk.services.budget.sleep", lambda seconds: None):
            with self.assertRaises(budget.Busy):
                api.patch(paths.subject("ch-1"), {})
        self.assertEqual(inner.writes, [])

    def test_a_read_waits_for_the_next_minute_instead_of_failing(self):
        from sanitation_desk.models import CallMinute
        inner = support.FakeApi({paths.subject("hh-1"): support.household()})
        budget.spend(3)
        waited = []

        def next_minute(seconds):
            waited.append(seconds)
            CallMinute.objects.all().update(count=0)      # the minute rolled over

        with mock.patch("sanitation_desk.services.budget.sleep", next_minute):
            budget.Api(inner).get_json(paths.subject("hh-1"))
        self.assertEqual((len(waited), len(inner.calls)), (1, 1))

    def test_a_write_and_its_read_back_are_reserved_together(self):
        inner = support.FakeApi({paths.subject("ch-1"): support.challan()})
        api = budget.Api(inner)
        budget.spend(2)
        with mock.patch("sanitation_desk.services.budget.sleep", lambda seconds: None):
            with self.assertRaises(budget.Busy):
                api.reserve(2)
        self.assertEqual(budget.left(), 1)

    def test_room_left_is_reported(self):
        budget.spend(2)
        self.assertEqual(budget.left(), 1)
