"""A single voided tracking, daily reporting or factsheet entry leaves the mastersheet, from our own copy (no AVNI calls)."""

from datetime import date, datetime, timedelta, timezone

from django.core.management import call_command
from django.test import TestCase

from avni.sync import voided_entries
from avni.tests.support import make_city, make_slum
from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from survey.models import Answer, Concept, Record

TRACKING, DAILY, FACTSHEET = "Toilet Material & Construction Tracking", "Daily Reporting", "Family factsheet"
WHEN = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)


def instant(day):
    """As the app stores a day: India midnight, 18:30 UTC the evening before."""
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - timedelta(hours=5, minutes=30)


class VoidedEntryCase(TestCase):
    def setUp(self):
        self.city = make_city("Thane")
        self.slum = make_slum(self.city)
        Record.objects.create(provider="avni", kind="subject", external_id="hh-1", subject_external_id="hh-1",
                              subject_type="Household", slum=self.slum, city=self.city, household_number="0578")

    def entry(self, uuid, encounter_type, answers, when=WHEN, voided=False):
        record = Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid, subject_external_id="hh-1",
                                       subject_type="Household", program="Sanitation program", encounter_type=encounter_type,
                                       slum=self.slum, city=self.city, household_number="0578", record_datetime=when,
                                       last_modified_at=when, is_voided=voided)
        for position, (name, value) in enumerate(answers.items()):
            concept, _ = Concept.objects.get_or_create(key=name.lower().replace(" ", "-")[:120], defaults={"name": name})
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, date):
                    Answer.objects.create(record=record, question=concept, value_date=instant(item), value_text=instant(item).isoformat(), position=position)
                elif isinstance(item, (int, float)):       # as the sync stores a number: its text and the number
                    Answer.objects.create(record=record, question=concept, value_text=str(item), value_number=item, position=position)
                else:
                    Answer.objects.create(record=record, question=concept, value_text=str(item), position=position)
        return record

    def toilet(self, **fields):
        return ToiletConstruction.objects.create(slum=self.slum, household_number="0578", source_uuid="trk-2", **fields)


class ToiletTests(VoidedEntryCase):
    def test_a_date_only_the_voided_entry_gave_is_taken_off_and_one_a_live_entry_gives_stays(self):
        self.entry("trk-1", TRACKING, {"Phase 1 delivery date (latest)": date(2026, 11, 10), "Construction status": "Under construction"})
        self.entry("trk-2", TRACKING, {"Phase 1 delivery date (latest)": date(2026, 11, 10), "Phase 2 delivery date (latest)": date(2026, 11, 20),
                                       "Construction status": "Under construction"}, when=WHEN + timedelta(days=1))
        row = self.toilet(phase_one_material_date=date(2026, 11, 9), phase_two_material_date=date(2026, 11, 19))
        changes = voided_entries.undo("trk-2")
        row.refresh_from_db()
        self.assertIsNone(row.phase_two_material_date)
        self.assertEqual(row.phase_one_material_date, date(2026, 11, 9))       # trk-1 still gives it
        self.assertEqual([c["column"] for c in changes], ["phase_two_material_date"])

    def test_a_value_the_voided_entry_gave_falls_back_to_the_newest_live_entry(self):
        self.entry("trk-1", TRACKING, {"Date of agreement": date(2026, 10, 1), "Construction status": "Not started yet"})
        self.entry("trk-2", TRACKING, {"Date of agreement": date(2026, 10, 5), "Construction status": "Not started yet"}, when=WHEN + timedelta(days=1))
        row = self.toilet(agreement_date=date(2026, 10, 4))
        voided_entries.undo("trk-2")
        row.refresh_from_db()
        self.assertEqual(row.agreement_date, date(2026, 9, 30))

    def test_a_row_typed_in_the_mastersheet_is_never_touched(self):
        self.entry("day-1", DAILY, {"Date on which bricks are given": date(2026, 11, 10), "First Phase Material is Given ?": "Yes"})
        row = ToiletConstruction.objects.create(slum=self.slum, household_number="0578", source_uuid=None,
                                                phase_one_material_date=date(2026, 11, 9))
        self.assertEqual(voided_entries.undo("day-1"), [])
        row.refresh_from_db()
        self.assertEqual(row.phase_one_material_date, date(2026, 11, 9))


class FactsheetTests(VoidedEntryCase):
    def test_the_factsheet_shown_goes_when_it_is_voided_and_the_next_live_one_takes_its_place(self):
        self.entry("ff-1", FACTSHEET, {"Number of household members": 4})
        self.entry("ff-2", FACTSHEET, {"Number of household members": 6}, when=WHEN + timedelta(days=1))
        row = HouseholdData.objects.create(household_number="0578", slum=self.slum, city=self.city, rhs_data={}, submission_date=WHEN,
                                           ff_data={"ff_uuid": "ff-2", "Number of household members": 6})
        voided_entries.undo("ff-2")
        row.refresh_from_db()
        self.assertEqual(row.ff_data["ff_uuid"], "ff-1")
        self.assertEqual(row.ff_data["Number of household members"], 4)

    def test_without_another_factsheet_it_is_cleared(self):
        self.entry("ff-2", FACTSHEET, {"Number of household members": 6})
        row = HouseholdData.objects.create(household_number="0578", slum=self.slum, city=self.city, rhs_data={}, submission_date=WHEN,
                                           ff_data={"ff_uuid": "ff-2"})
        voided_entries.undo("ff-2")
        row.refresh_from_db()
        self.assertIsNone(row.ff_data)


class ReportTests(VoidedEntryCase):
    def test_the_report_counts_entries_already_voided_and_changes_nothing_without_apply(self):
        self.entry("trk-1", TRACKING, {"Phase 1 delivery date (latest)": date(2026, 11, 10), "Construction status": "Under construction"}, voided=True)
        self.entry("trk-3", TRACKING, {"Phase 1 delivery date (latest)": date(2026, 11, 1), "Construction status": "Under construction"}, voided=True)
        row = self.toilet(phase_one_material_date=date(2026, 11, 9), status="5")
        ToiletConstruction.objects.filter(pk=row.pk).update(source_uuid="trk-1")
        from io import StringIO
        out = StringIO()
        call_command("avni_voided_entries", stdout=out)
        self.assertIn("1 voided entry still shows in the mastersheet", out.getvalue())
        row.refresh_from_db()
        self.assertEqual(row.phase_one_material_date, date(2026, 11, 9))
        call_command("avni_voided_entries", "--apply", stdout=StringIO())
        row.refresh_from_db()
        self.assertIsNone(row.phase_one_material_date)


class NightlyHookTests(VoidedEntryCase):
    def test_the_nightly_sync_takes_a_voided_entry_out_when_avni_sends_it(self):
        from avni.provider import AvniProvider
        self.entry("trk-2", TRACKING, {"Phase 2 delivery date (latest)": date(2026, 11, 20), "Construction status": "Under construction"})
        row = self.toilet(phase_two_material_date=date(2026, 11, 19))
        AvniProvider(api=object()).legacy_void("program_encounter", {"ID": "trk-2", "Voided": True, "Encounter type": TRACKING}, None)
        row.refresh_from_db()
        self.assertIsNone(row.phase_two_material_date)
        from sanitation_desk.models import ChangeSet
        self.assertEqual(ChangeSet.objects.get().get_source_display(), "Voided in AVNI (nightly sync)")


class SafetyTests(VoidedEntryCase):
    def test_false_is_not_a_value_to_take_out(self):
        self.entry("trk-2", TRACKING, {"Phase 2 delivery date (latest)": date(2026, 11, 20), "Construction status": "Under construction"})
        self.toilet(agreement_cancelled=False, phase_two_material_date=date(2026, 11, 19))
        self.assertEqual([c["column"] for c in voided_entries.undo("trk-2", apply=False) if c["column"] != "status"], ["phase_two_material_date"])

    def test_the_same_india_day_stored_another_way_counts_as_the_same(self):
        live = self.entry("trk-1", TRACKING, {"Date of agreement": date(2026, 10, 5), "Construction status": "Not started yet"})
        voided = self.entry("trk-2", TRACKING, {"Date of agreement": "2026-10-05", "Construction status": "Not started yet"}, when=WHEN + timedelta(days=1))
        concept = Answer.objects.filter(record=voided, question__name="Date of agreement").first()
        Answer.objects.filter(pk=concept.pk).update(value_date=datetime(2026, 10, 5, tzinfo=timezone.utc), value_text="2026-10-05")   # a bare day
        self.toilet(agreement_date=date(2026, 10, 5))
        self.assertEqual(voided_entries.undo("trk-2", apply=False), [])

    def test_entries_of_the_same_house_number_under_another_registration_count_as_live(self):
        other = self.entry("trk-9", TRACKING, {"Phase 2 delivery date (latest)": date(2026, 11, 20), "Construction status": "Under construction"})
        Record.objects.filter(pk=other.pk).update(subject_external_id="hh-new")
        self.entry("trk-2", TRACKING, {"Phase 2 delivery date (latest)": date(2026, 11, 20), "Construction status": "Under construction"},
                   when=WHEN + timedelta(days=1))
        self.toilet(phase_two_material_date=date(2026, 11, 19))
        self.assertEqual(voided_entries.undo("trk-2", apply=False), [])

    def test_with_no_live_entry_left_the_status_goes_with_the_dates(self):
        self.entry("trk-2", TRACKING, {"Phase 2 delivery date (latest)": date(2026, 11, 20), "Construction status": "Under construction"})
        row = self.toilet(phase_two_material_date=date(2026, 11, 19), status="5")
        voided_entries.undo("trk-2")
        row.refresh_from_db()
        self.assertEqual((row.phase_two_material_date, row.status), (None, None))

    def test_a_row_written_by_an_entry_the_copy_does_not_know_is_left_alone(self):
        self.entry("trk-2", TRACKING, {"Phase 2 delivery date (latest)": date(2026, 11, 20), "Construction status": "Under construction"})
        ToiletConstruction.objects.create(slum=self.slum, household_number="0578", source_uuid="unknown-entry",
                                          phase_two_material_date=date(2026, 11, 19))
        self.assertEqual(voided_entries.undo("trk-2", apply=False), [])
