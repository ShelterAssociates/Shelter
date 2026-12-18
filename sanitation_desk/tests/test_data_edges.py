"""Edge cases of what the desk shows, found by the independent review of 18-12-2026. Each test names its finding."""

from datetime import date, datetime, timedelta, timezone
from unittest import mock

from django.test import TestCase
from django.utils import timezone as dj_timezone

from avni import paths
from sanitation_desk import views
from sanitation_desk.models import FormRuleSnapshot
from sanitation_desk.services import copy_sync, register, rule_history, slum_view
from sanitation_desk.tests import support
from sanitation_desk.tests.test_slum_view import WHEN, SlumCase
from survey.models import Record


class ChallanRowEdgeTests(SlumCase):
    def rows(self, *challans):
        return {row["uuid"]: row for row in slum_view.challan_rows(self.slum, challans=list(challans))["rows"]}

    def test_a_challan_without_a_date_never_breaks_the_list(self):                       # finding 3
        undated = support.challan("ch-1", day=None, households=("hh-1",))
        undated["observations"].pop("Delivery date")
        rows = self.rows(undated)
        self.assertIn("No delivery date", rows["ch-1"]["flags"])
        missing = slum_view.missing_challans(self.slum, [undated])
        self.assertTrue(all(row["fits"] == [] for row in missing))

    def test_blank_numbers_and_missing_parts_are_flagged_as_such(self):                   # finding 17
        a = support.challan("ch-1", number="", households=())
        b = support.challan("ch-2", number="", households=("hh-1",))
        a["observations"].pop("Material phase")
        rows = self.rows(a, b)
        self.assertEqual(rows["ch-1"]["flags"][:3], ["No number", "No phase", "No households"])
        self.assertNotIn("Same number as another challan", rows["ch-2"]["flags"])
        self.assertFalse([f for f in rows["ch-2"]["flags"] if f.startswith("Looks like")])

    def test_a_household_listed_twice_is_shown_once_and_flagged(self):                    # finding 18
        row = self.rows(support.challan("ch-1", households=("hh-1", "hh-1")))["ch-1"]
        self.assertEqual([h["uuid"] for h in row["households"]], ["hh-1"])
        self.assertIn("House 0578 is listed twice", row["flags"])


class HouseholdEdgeTests(SlumCase):
    def test_entries_follow_their_household_not_the_slum_they_were_stored_under(self):   # finding 6a
        Record.objects.filter(external_id="trk-hh-1").update(slum=None)
        self.assertIsNotNone(slum_view.households(self.slum)["hh-1"]["tracking"])

    def test_every_form_says_how_many_entries_it_has_and_the_daily_summary_uses_all(self):  # finding 7
        def daily(uuid, when, answers):
            record = Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid, subject_external_id="hh-4",
                                           subject_type="Household", program=register.PROGRAM, encounter_type="Daily Reporting",
                                           slum=self.slum, city=self.city, record_datetime=when, last_modified_at=when)
            for name, text in answers.items():
                self.answer(record, name, text, moment=datetime(2026, 10, 1, tzinfo=timezone.utc) if "Date" in name else None)
        daily("day-old", WHEN - timedelta(days=30), {"Date on which river sand is given": "2026-10-01", "First Phase Material is Given ?": "Yes"})
        daily("day-new", WHEN, {"Date on which pan is given": "2026-10-01", "Second Phase Material is Given ?": "Yes"})
        row = {r["uuid"]: r for r in slum_view.household_rows(self.slum)}["hh-4"]
        self.assertEqual(row["counts"]["daily"], 2)
        self.assertEqual(sorted(row["given"]), ["Phase 1", "Phase 2"])
        self.assertEqual([e["uuid"] for e in row["all_entries"]["daily"]], ["day-new", "day-old"])

    def test_a_household_with_only_daily_reporting_is_in_the_missing_panel_too(self):    # finding 8
        record = Record.objects.create(provider="avni", kind="program_encounter", external_id="day-1", subject_external_id="hh-4",
                                       subject_type="Household", program=register.PROGRAM, encounter_type="Daily Reporting",
                                       slum=self.slum, city=self.city, record_datetime=WHEN, last_modified_at=WHEN)
        self.answer(record, "First Phase Material is Given ?", "Yes")
        self.answer(record, "Date on which bricks are given", "2026-12-10", moment=datetime(2026, 12, 9, 18, 30, tzinfo=timezone.utc))
        self.assertIn(("0042", "Phase 1"), [(row["number"], row["phase"]) for row in slum_view.missing_challans(self.slum, [])])

    def test_entries_under_a_voided_enrolment_are_left_out(self):                         # finding 25
        Record.objects.create(provider="avni", kind="enrolment", external_id="enr-x", subject_external_id="hh-2",
                              subject_type="Household", program=register.PROGRAM, slum=self.slum, city=self.city, is_voided=True)
        self.assertIsNone(slum_view.households(self.slum)["hh-2"]["tracking"])

    def test_two_entries_of_one_day_are_ordered_the_same_way_every_time(self):            # finding 24
        self.track("hh-4", uuid="trk-b", when=WHEN)
        self.track("hh-4", uuid="trk-a", when=WHEN)
        Record.objects.filter(external_id="trk-a").update(last_modified_at=WHEN + timedelta(hours=1))
        self.assertEqual(slum_view.households(self.slum)["hh-4"]["tracking"]["ID"], "trk-a")


class CopyEdgeTests(SlumCase):
    def test_records_kept_out_of_the_copy_are_not_counted_as_read(self):                 # finding 10
        def kept_out(kind, raw, context):
            context.bump("duplicate_household")
        with mock.patch("sanitation_desk.services.copy_sync.connector.sync_record", side_effect=kept_out):
            result = copy_sync.store("subject", [support.household("hh-9", "0999")], support.FakeApi({}))
        self.assertEqual((result["read"], result["failed"]), (0, 1))
        self.assertIn("house 0999 (held: the same number is on another live household)", result["failed_records"])

    def test_a_partial_nightly_counts_as_the_last_nightly(self):                          # finding 11
        from notification.models import JobRun
        JobRun.objects.create(job_key="avni_daily_sync", status="success", started_on=dj_timezone.now() - timedelta(days=5))
        partial = JobRun.objects.create(job_key="avni_daily_sync", status="partial", started_on=dj_timezone.now() - timedelta(hours=10))
        self.assertEqual(copy_sync.last_nightly().pk, partial.pk)


class RuleHistoryEdgeTests(TestCase):
    def test_a_rule_changed_back_shows_the_current_one_first_and_a_removed_rule_is_not_current(self):  # finding 15
        t0 = dj_timezone.now() - timedelta(days=3)
        def row(place, sha, first, last):
            return FormRuleSnapshot.objects.create(form_uuid="f", place=place, rule_text=sha, sha256=sha, first_seen=first, last_seen=last)
        row("question:a", "A", t0, t0 + timedelta(days=2))
        row("question:a", "B", t0 + timedelta(days=1), t0 + timedelta(days=1))
        row("question:gone", "G", t0, t0)
        self.assertEqual([r.sha256 for r in rule_history.history("f")["question:a"]], ["B", "A"])
        self.assertEqual([r.place for r in rule_history.current("f")], ["question:a"])
        self.assertIn("removed", rule_history.notice("f", ported={"f": {"question:gone": "G"}}))


class VoidedHouseholdOnChallanTests(SlumCase):
    def test_a_voided_household_on_a_challan_is_named_and_flagged_not_called_new(self):
        self.subject("hh-9", "0990", voided=True)
        row = slum_view.challan_rows(self.slum, challans=[support.challan("ch-1", households=("hh-1", "hh-9"))])["rows"][0]
        gone = row["households"][1]
        self.assertEqual((gone["number"], gone["known"], gone["reason"]), ("0990", False, "voided in AVNI"))
        self.assertIn("House 0990 is voided in AVNI", row["flags"])
