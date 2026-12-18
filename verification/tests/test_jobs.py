"""The nightly step, the mastersheet column and the uploader backfill."""

from unittest import mock

from mastersheet.sheet import challans
from notification.services import reporting
from survey.models import Record
from verification.management.commands import verification_backfill
from verification.models import CHALLAN, Item
from verification.services import facts, readiness, refresh
from verification.tests.support import DAY, Case


class NightlyTests(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan(comment="Two trips")

    def test_one_slum_that_fails_is_reported_and_the_run_goes_on(self):
        recorder = reporting.start("avni_daily_sync")
        with recorder.step("verification"):
            with mock.patch("verification.services.refresh.refresh_slum", side_effect=ValueError("bad slum")):
                refresh.nightly()
        run = recorder.finish()
        self.assertIn("bad slum", str(run.steps.get().sample_failures))

    def test_the_step_collects_the_items(self):
        refresh.nightly()
        self.assertTrue(Item.objects.filter(kind=CHALLAN).exists())

    def test_the_mastersheet_says_what_is_missing(self):
        refresh.nightly()
        self.assertTrue(readiness.by_number(self.slum.id)["42"].startswith("Not ready: Agreement: waiting"))

    def test_the_register_carries_the_number_and_the_comment(self):
        row, = challans.register(self.slum.id)
        self.assertEqual((row["number"], row["comment"]), ("351", "Two trips"))


class BackfillTests(Case):
    def test_only_missing_names_are_filled_and_only_with_apply(self):
        self.challan()
        Record.objects.update(created_by=None, last_modified_by=None)

        class Source(object):
            key = "avni"

            def iter_records(self, kind, subject_type, *rest):
                if subject_type == facts.REGISTER:
                    yield {"ID": "ch-1", "audit": {"Created by": "asha@shelter", "Last modified by": "ravi@shelter"}}

        quiet = lambda line: None
        self.assertEqual(verification_backfill.run("x", False, Source(), quiet), 1)
        self.assertIsNone(Record.objects.get(external_id="ch-1").created_by)
        self.assertEqual(verification_backfill.run("x", True, Source(), quiet), 1)
        self.assertEqual(Record.objects.get(external_id="ch-1").created_by, "asha@shelter")
        self.assertEqual(verification_backfill.run("x", True, Source(), quiet), 0)
