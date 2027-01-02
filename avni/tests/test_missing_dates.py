"""Houses whose toilet entry in the copy has a date the mastersheet lacks (no AVNI calls, nothing corrected)."""

from datetime import date, datetime, timedelta, timezone

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from avni.models import MissingSheetDate
from avni.sync import missing_dates
from avni.tests.support import make_city, make_slum
from mastersheet.models import ToiletConstruction
from notification.models import JobRun, JobStep
from notification.services import email, reporting
from survey.models import Answer, Concept, Record, SlumSyncSetting

TRACKING, DAILY = "Toilet Material & Construction Tracking", "Daily Reporting"
WHEN = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
AGREED, BRICKS, PAN, DOOR, DONE = date(2026, 11, 2), date(2026, 11, 5), date(2026, 11, 9), date(2026, 11, 20), date(2026, 11, 28)
DAILY_ANSWERS = {"Date of agreement": AGREED, "Date on which bricks are given": BRICKS, "Date on which pan is given": PAN,
                 "Date on which door is given": DOOR, "Date on which toilet construction is complete": DONE}
SHEET = {"agreement_date": AGREED, "phase_one_material_date": BRICKS, "phase_two_material_date": PAN,
         "phase_three_material_date": DOOR, "completion_date": DONE, "status": "6"}


class MissingDatesCase(TestCase):
    def setUp(self):
        self.slum = make_slum(make_city("Thane"), "Shastri Nagar, Thane")

    def house(self, uuid="hh-1", number="0672", voided=False):
        return Record.objects.create(provider="avni", kind="subject", external_id=uuid, subject_external_id=uuid,
                                     subject_type="Household", slum=self.slum, household_number=number, is_voided=voided)

    def entry(self, answers=None, uuid="day-1", form=DAILY, house="hh-1", number="672", when=WHEN, **fields):
        record = Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid, subject_external_id=house,
                                       subject_type="Household", encounter_type=form, slum=self.slum, household_number=number,
                                       record_datetime=when, last_modified_at=when, **fields)
        for position, (name, value) in enumerate((DAILY_ANSWERS if answers is None else answers).items()):
            concept, _ = Concept.objects.get_or_create(key=name.lower().replace(" ", "-")[:120], defaults={"name": name})
            moment = None
            if isinstance(value, date):
                moment = datetime(value.year, value.month, value.day, tzinfo=timezone.utc) - timedelta(hours=5, minutes=30)
            Answer.objects.create(record=record, question=concept, value_text="" if moment else value, value_date=moment, position=position)
        return record

    def sheet(self, number="672", **fields):
        return ToiletConstruction.objects.create(slum=self.slum, household_number=number, **dict(SHEET, **fields))

    def found(self):
        return [(row["number"], row["dates"]) for row in missing_dates.find()]


class FindTests(MissingDatesCase):
    def test_a_date_in_the_entry_and_not_in_the_sheet_is_found(self):
        self.house(); self.entry(); self.sheet(phase_three_material_date=None, completion_date=None, status="5")
        self.assertEqual(self.found(), [("672", ["door", "completion"])])

    def test_a_house_with_every_date_is_not(self):
        self.house(); self.entry(); self.sheet()
        self.assertEqual(self.found(), [])

    def test_a_date_that_only_differs_is_not(self):
        self.house(); self.entry(); self.sheet(completion_date=date(2026, 10, 1))
        self.assertEqual(self.found(), [])

    def test_a_house_with_no_toilet_row_is_found_with_all_its_dates(self):
        self.house(); self.entry({"Date of agreement": AGREED, "Date on which bricks are given": BRICKS})
        self.assertEqual(self.found(), [("672", ["agreement", "1st material"])])

    def test_the_tracking_form_is_read_too(self):
        self.house()
        self.entry({"Date of agreement": AGREED, "Phase 2 delivery date (latest)": PAN, "Construction status": "Under construction"}, form=TRACKING)
        self.sheet(phase_two_material_date=None)
        self.assertEqual(self.found(), [("672", ["2nd material"])])

    def test_an_empty_second_entry_that_cleared_the_dates_does_not_hide_them(self):
        self.house(); self.entry(); self.entry({"Name of reporting person": "Sanjay"}, uuid="day-2", when=WHEN + timedelta(days=3))
        self.sheet(**dict.fromkeys(SHEET))
        self.assertEqual(self.found(), [("672", ["agreement", "1st material", "2nd material", "door", "completion"])])


class NormalCasesTests(MissingDatesCase):
    def test_a_cancelled_agreement(self):
        self.house(); self.entry(dict(DAILY_ANSWERS, **{"Date on which agreement is cancelled": DONE}))
        self.sheet(phase_one_material_date=None, phase_two_material_date=None, phase_three_material_date=None, status="2")
        self.assertEqual(self.found(), [])

    def test_an_agreement_cancelled_by_a_later_entry(self):
        self.house(); self.entry()
        self.entry({"Date of agreement": AGREED, "Date on which agreement is cancelled": DONE}, uuid="day-2", when=WHEN + timedelta(days=3))
        self.sheet(phase_one_material_date=None, completion_date=None, status="2", agreement_cancelled=True)
        self.assertEqual(self.found(), [])

    def test_material_shifted_within_the_slum(self):
        answers = dict(DAILY_ANSWERS, **{
            "Is the material is shifted ?": "Yes, Within the Slum",
            "House numbers of houses where PHASE 1 material bricks, sand and cement is given": "7944"})
        self.house(); self.entry(answers); self.sheet(phase_one_material_date=None)
        self.assertEqual(self.found(), [])

    def test_material_shifted_outside_the_slum(self):
        self.house(); self.entry(dict(DAILY_ANSWERS, **{"Is the material is shifted ?": "Yes, Outside the Slum"}))
        self.assertEqual(self.found(), [])

    def test_a_written_off_house(self):
        self.house(); self.entry(); self.sheet(phase_one_material_date=None, status="7", written_off_uuid="day-9")
        self.assertEqual(self.found(), [])

    def test_a_renumbered_house_is_looked_up_under_its_number_of_today(self):
        self.house(number="0108"); self.entry(number="229"); self.sheet(number="108")
        self.assertEqual(self.found(), [])

    def test_an_old_form_entry_of_a_house_on_the_tracking_form(self):
        self.house(); self.entry()
        self.entry({"Date of agreement": AGREED, "Construction status": "Not started yet"}, uuid="trk-1", form=TRACKING)
        self.sheet(phase_one_material_date=None, phase_two_material_date=None, phase_three_material_date=None, completion_date=None, status="3")
        self.assertEqual(self.found(), [])

    def test_entries_that_do_not_count(self):
        self.house(); self.house("hh-2", "0700", voided=True)
        self.entry(is_voided=True)
        self.entry(uuid="day-2", cancel_datetime=WHEN)
        self.entry(uuid="day-3", when=None)
        self.entry(uuid="day-4", house="hh-2", number="700")
        self.assertEqual(self.found(), [])

    def test_a_slum_whose_sync_is_off(self):
        self.house(); self.entry()
        SlumSyncSetting.objects.create(slum=self.slum, sync_enabled=False)
        self.assertEqual(self.found(), [])


class NightlyStepTests(MissingDatesCase):
    def setUp(self):
        super().setUp()
        self.house(); self.entry()
        self.row = self.sheet(completion_date=None, status="5")

    def night(self):
        """The step as the nightly job runs it. Returns what it puts in the mail."""
        recorder = reporting.start("avni_daily_sync", trigger="manual")
        with recorder.step(missing_dates.STEP):
            missing_dates.after_sync()
        run = recorder.finish()
        return email.house_notes(run.steps.get().extras or {})

    def first_check_done(self):
        run = JobRun.objects.create(job_key="avni_daily_sync", status="success", started_on=WHEN)
        JobStep.objects.create(run=run, name=missing_dates.STEP, status="success")

    def test_the_first_check_gives_only_the_number_of_houses(self):
        notes = self.night()
        self.assertEqual(len(notes), 1)
        self.assertIn("1 house", notes[0])
        self.assertNotIn("672", notes[0])
        self.assertEqual(MissingSheetDate.objects.get().household_number, "672")

    def test_a_new_house_is_named_once_with_its_dates(self):
        self.first_check_done()
        notes = self.night()
        self.assertEqual(len(notes), 1)
        self.assertIn("Shastri Nagar / Thane 672 (completion)", notes[0])
        self.assertEqual(self.night(), [])

    def test_a_house_is_named_again_when_another_date_goes_missing(self):
        self.first_check_done(); self.night()
        ToiletConstruction.objects.filter(pk=self.row.pk).update(phase_three_material_date=None)
        self.assertIn("672 (door + completion)", self.night()[0])

    def test_a_corrected_house_leaves_the_list_and_is_named_if_it_comes_back(self):
        self.first_check_done(); self.night()
        ToiletConstruction.objects.filter(pk=self.row.pk).update(completion_date=DONE)
        self.assertEqual(self.night(), [])
        self.assertFalse(MissingSheetDate.objects.exists())
        ToiletConstruction.objects.filter(pk=self.row.pk).update(completion_date=None)
        self.assertEqual(len(self.night()), 1)

    def test_a_long_list_is_cut_in_the_mail_and_whole_in_the_table(self):
        self.first_check_done()
        for number in range(1, missing_dates.NAMED_IN_MAIL + 5):
            self.house("h-{}".format(number), str(number))
            self.entry(uuid="e-{}".format(number), house="h-{}".format(number), number=str(number))
        notes = self.night()
        self.assertIn("and 5 more", notes[0])
        self.assertEqual(MissingSheetDate.objects.count(), missing_dates.NAMED_IN_MAIL + 5)

    def test_it_changes_no_toilet_row(self):
        before = ToiletConstruction.objects.filter(pk=self.row.pk).values().get()
        self.night()
        self.assertEqual(ToiletConstruction.objects.filter(pk=self.row.pk).values().get(), before)


class AdminTests(MissingDatesCase):
    def test_the_list_can_be_read_and_not_changed(self):
        self.client.force_login(User.objects.create_superuser("boss", "", "x"))
        self.house(); self.entry(); self.sheet(completion_date=None)
        missing_dates.after_sync()
        page = self.client.get(reverse("admin:avni_missingsheetdate_changelist"))
        self.assertContains(page, "672"); self.assertContains(page, "completion")
        self.assertEqual(self.client.get(reverse("admin:avni_missingsheetdate_add")).status_code, 403)
