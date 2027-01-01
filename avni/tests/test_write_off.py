"""Write-off from AVNI: "Is the material written off ?" on the Tracking and Daily Reporting forms (mastersheet/writeoff.py)."""

from datetime import date

from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from avni import paths
from avni.provider import sync_context
from avni.sync import program_encounters as pe
from avni.tests.support import FakeApi, make_city, make_slum, page, program_encounter_record, subject_record
from mastersheet.models import ToiletConstruction
from mastersheet.writeoff import is_frozen
from notification.services import email, reporting
from survey import connector
from survey.models import Record

SINCE = "2026-01-01T00:00:00.000Z"
AGREED, P1, P2 = date(2026, 10, 1), date(2026, 10, 10), date(2026, 10, 20)

RUNNING = {"Date of agreement": "2026-10-01", "Phase 1 delivery date (latest)": "2026-10-10",
           "Phase 2 delivery date (latest)": "2026-10-20", "Construction status": "Under construction"}
CANCELLED = dict(RUNNING, **{"Construction status": "Agreement cancelled", pe.CANCELLED_ON: "2026-12-01", pe.SHIFTED: "No"})
WRITTEN_OFF = dict(CANCELLED, **{pe.WRITE_OFF: "Yes", pe.WRITE_OFF_DATE: "2026-12-02"})
NEW_AGREEMENT = {"Date of agreement": "2026-12-20", "Construction status": "Not started yet"}

DAILY_RUNNING = {"Date of agreement": "2026-10-01", "Date on which bricks are given": "2026-10-10",
                 "Date on which pan is given": "2026-10-20"}
DAILY_CANCELLED = dict(DAILY_RUNNING, **{pe.CANCELLED_ON: "2026-12-01", pe.SHIFTED: "No"})
DAILY_WRITTEN_OFF = dict(DAILY_CANCELLED, **{pe.WRITE_OFF: "Yes", pe.WRITE_OFF_DATE: "2026-12-02"})

FORMS = ((pe.TRACKING, RUNNING, CANCELLED, WRITTEN_OFF), (pe.DAILY_REPORTING, DAILY_RUNNING, DAILY_CANCELLED, DAILY_WRITTEN_OFF))


class WriteOffCase(TestCase):
    def setUp(self):
        self.slum = make_slum(make_city())
        self.api = FakeApi({paths.subject("sub-1"): subject_record(), paths.subject("sub-2"): subject_record("sub-2")})
        self.clock = 0
        self.extras = {}
        del connection.connection.notices[:]
        self.addCleanup(self.assert_lock_not_met)

    def assert_lock_not_met(self):
        """The database lock is a net: no writer here may run into it."""
        self.assertEqual([text for text in connection.connection.notices if "write-off" in text], [])

    def entry(self, uuid, answers, form=pe.TRACKING, when="2026-12-05T06:00:00.000Z", voided=False, subject="sub-1"):
        """An AVNI entry, saved later than the ones made before it. `when` is the day of the visit."""
        self.clock += 1
        record = program_encounter_record(uuid, form, subject, voided, dict(answers), "2026-12-30T07:{:02d}:00.000Z".format(self.clock))
        record["Encounter date time"] = when
        return record

    def sync(self, *records, **options):
        """One nightly run over these entries, in this order."""
        recorder = reporting.start("daily_reporting_sync", trigger="manual")
        context = sync_context(self.api)
        context.save_unchanged = options.get("save_unchanged", False)
        for form in options.get("forms") or list(dict.fromkeys(record["Encounter type"] for record in records)):
            self.api.routes[paths.program_encounters(form, SINCE)] = page(
                [record for record in records if record["Encounter type"] == form])
            with recorder.step(form) as step:
                pe.sync_program_encounters(form, from_date=SINCE, context=context)
            self.extras = step.extras
        return recorder.finish()

    def clear(self):
        ToiletConstruction.objects.all().delete()
        Record.objects.all().delete()

    def row(self):
        return ToiletConstruction.objects.get(slum=self.slum, household_number="42")

    def values(self):
        """The whole row, without the day of the last save."""
        return {name: value for name, value in ToiletConstruction.objects.values().get().items() if name not in ("created_on", "updated_on")}

    def state(self):
        row = self.row()
        return row.status, row.agreement_cancelled, row.written_off_uuid

    def phases(self):
        row = self.row()
        return row.phase_one_material_date, row.phase_two_material_date

    def house(self, **fields):
        return ToiletConstruction.objects.create(slum=self.slum, household_number="42", **fields)


class NewWriteOffTests(WriteOffCase):
    def test_cancelled_written_off_and_nothing_shifted_is_a_write_off_with_its_dates(self):
        for form, running, cancelled, written_off in FORMS:
            with self.subTest(form):
                self.sync(self.entry("e-1", written_off, form))
                self.assertEqual((self.state(), self.phases()), (("7", False, "e-1"), (P1, P2)))
                self.assertEqual(self.row().agreement_date, AGREED)
                self.assertFalse(is_frozen(self.row()))
                self.clear()

    def test_a_running_house_becomes_a_write_off_and_a_second_run_changes_nothing(self):
        for form, running, cancelled, written_off in FORMS:
            with self.subTest(form):
                self.sync(self.entry("e-1", running, form))
                self.assertEqual(self.state()[0], "5")
                entry = self.entry("e-1", written_off, form)
                self.sync(entry)
                before = self.values()
                self.assertEqual((self.state(), self.phases()), (("7", False, "e-1"), (P1, P2)))
                self.sync(entry)
                self.sync(entry, save_unchanged=True)
                self.assertEqual(self.values(), before)
                self.clear()

    def test_a_row_typed_or_uploaded_becomes_a_write_off_and_keeps_what_the_entry_does_not_give(self):
        self.house(agreement_date=date(2025, 1, 1), septic_tank_date=date(2025, 2, 2), pocket=3)
        self.sync(self.entry("e-1", WRITTEN_OFF))
        row = self.row()
        self.assertEqual((self.state(), self.phases()), (("7", False, "e-1"), (P1, P2)))
        self.assertEqual((row.septic_tank_date, row.pocket, row.agreement_date), (date(2025, 2, 2), 3, AGREED))

    def test_yes_without_a_cancelled_agreement_or_with_a_completed_toilet_is_no_write_off(self):
        self.sync(self.entry("e-1", dict(RUNNING, **{pe.WRITE_OFF: "Yes"})))
        self.assertEqual(self.state(), ("5", False, None))
        self.sync(self.entry("e-1", dict(WRITTEN_OFF, **{"Date on which toilet construction is complete": "2026-11-20"})))
        self.assertEqual(self.state(), ("6", True, None))

    def test_without_an_entry_uuid_it_stays_a_cancelled_agreement(self):
        pe.save_daily_reporting(DAILY_WRITTEN_OFF, "Lokmanya Nagar", "42")
        self.assertEqual(self.state(), ("2", True, None))

    def test_a_row_saved_by_hand_stays_a_write_off(self):
        self.sync(self.entry("e-1", WRITTEN_OFF))
        row = self.row()
        row.comment = "typed in admin"
        row.save()
        self.assertEqual((self.state(), self.phases()), (("7", False, "e-1"), (P1, P2)))


class ShiftedTests(WriteOffCase):
    def test_yes_with_a_shift_is_a_cancelled_agreement_named_in_the_summary(self):
        for form, running, cancelled, written_off in FORMS:
            with self.subTest(form):
                self.sync(self.entry("e-1", dict(written_off, **{pe.SHIFTED: "Yes, Within the Slum"}), form))
                self.assertEqual((self.state(), self.phases()), (("2", True, None), (None, None)))
                self.assertEqual(self.extras[pe.SHIFTED_WRITE_OFF_EXTRA], "Lokmanya Nagar 42")
                self.clear()

    def test_a_house_number_in_the_old_form_is_a_shift_too(self):
        self.house()
        self.sync(self.entry("e-1", dict(DAILY_WRITTEN_OFF, **{pe.SHIFTED: "", pe.SHIFTED_TO["p1_material_shifted_to"]: "17"}),
                             pe.DAILY_REPORTING))
        self.assertEqual(self.state(), ("2", True, None))
        self.assertEqual(self.row().p1_material_shifted_to, "17")

    def test_a_house_the_material_went_to_is_a_shift_whatever_the_other_answer_says(self):
        for question in ("Phase 1 material shifted to", "Phase 2 material shifted to", "Phase 3 (door) shifted to", "Septic tank shifted to"):
            with self.subTest(question):
                self.sync(self.entry("e-1", dict(WRITTEN_OFF, **{question: ["hh-17"]})))
                self.assertEqual((self.state(), self.phases()), (("2", True, None), (None, None)))
                self.assertEqual(self.extras[pe.SHIFTED_WRITE_OFF_EXTRA], "Lokmanya Nagar 42")
                self.clear()

    def test_material_that_came_from_another_house_is_no_shift(self):
        self.sync(self.entry("e-1", dict(WRITTEN_OFF, **{"Material shifted from another household": "Phase 1: shifted from 0043"})))
        self.assertEqual(self.state(), ("7", False, "e-1"))

    def test_a_write_off_shifted_after_all_goes_back_to_a_cancelled_agreement(self):
        for form, running, cancelled, written_off in FORMS:
            for answer in ("Yes, Within the Slum", "Yes, Outside the Slum"):
                with self.subTest((form, answer)):
                    self.sync(self.entry("e-1", written_off, form))
                    self.sync(self.entry("e-1", dict(written_off, **{pe.SHIFTED: answer}), form))
                    self.assertEqual((self.state(), self.phases()), (("2", True, None), (None, None)))
                    self.assertEqual(self.extras[pe.SHIFTED_WRITE_OFF_EXTRA], "Lokmanya Nagar 42")
                    self.clear()


class UndoTests(WriteOffCase):
    def test_no_goes_back_to_what_a_cancelled_agreement_holds_today(self):
        for form, running, cancelled, written_off in FORMS:
            with self.subTest(form):
                self.sync(self.entry("e-1", cancelled, form))
                plain = self.values()
                self.sync(self.entry("e-1", written_off, form))
                self.sync(self.entry("e-1", dict(cancelled, **{pe.WRITE_OFF: "No"}), form))
                self.assertEqual(self.values(), plain)
                self.assertEqual((self.state(), self.phases()), (("2", True, None), (None, None)))
                self.clear()

    def test_no_longer_cancelled_is_a_running_house_again(self):
        for form, running, cancelled, written_off in FORMS:
            with self.subTest(form):
                self.sync(self.entry("e-1", written_off, form))
                self.sync(self.entry("e-1", running, form))
                self.assertEqual((self.state(), self.phases()), (("5", False, None), (P1, P2)))
                self.clear()

    def test_an_entry_that_gives_no_status_any_more_undoes_it_too(self):
        self.sync(self.entry("e-1", WRITTEN_OFF))
        self.sync(self.entry("e-1", {"Comment if any ?": "x", "Construction status": "Not started yet"}))
        self.assertEqual(self.state(), (None, False, None))

    def test_a_typed_date_the_entry_never_gave_stays_when_it_is_undone(self):
        self.house(septic_tank_date=date(2025, 2, 2))
        self.sync(self.entry("e-1", WRITTEN_OFF))
        self.sync(self.entry("e-1", dict(CANCELLED, **{pe.WRITE_OFF: "No"})))
        self.assertEqual((self.state(), self.phases()), (("2", True, None), (None, None)))
        self.assertEqual(self.row().septic_tank_date, date(2025, 2, 2))

    def test_everything_changes_in_one_update(self):
        self.sync(self.entry("e-1", WRITTEN_OFF))
        for change in (self.entry("e-1", CANCELLED), self.entry("e-1", WRITTEN_OFF), self.entry("e-1", WRITTEN_OFF, voided=True)):
            with CaptureQueriesContext(connection) as queries:
                self.sync(change)
            self.assertEqual(len([q for q in queries.captured_queries if q["sql"].startswith('UPDATE "mastersheet_toilet')]), 1)


    def test_a_date_typed_after_the_yes_stays_when_it_is_undone(self):
        typed = {"phase_two_material_date": date(2026, 11, 11), "phase_three_material_date": date(2026, 11, 12)}
        for form, running, cancelled, written_off in FORMS:
            for change, phase_one in ((cancelled, None), (dict(written_off, **{pe.SHIFTED: "Yes, Within the Slum"}), None)):
                with self.subTest((form, change)):
                    self.sync(self.entry("e-1", written_off, form))
                    ToiletConstruction.objects.update(**typed)
                    self.sync(self.entry("e-1", change, form))
                    self.assertEqual((self.state(), self.phases()), (("2", True, None), (phase_one, date(2026, 11, 11))))
                    self.assertEqual(self.row().phase_three_material_date, date(2026, 11, 12))
                    self.clear()


class VoidTests(WriteOffCase):
    EARLY, LATE = "2026-12-01T06:00:00.000Z", "2026-12-22T06:00:00.000Z"

    def test_a_voided_write_off_leaves_nothing_and_comes_back_when_restored(self):
        for form, running, cancelled, written_off in FORMS:
            with self.subTest(form):
                self.sync(self.entry("e-1", written_off, form))
                self.sync(self.entry("e-1", written_off, form, voided=True))
                self.assertEqual((self.state(), self.phases()), ((None, False, None), (None, None)))
                self.sync(self.entry("e-1", written_off, form))
                self.assertEqual((self.state(), self.phases()), (("7", False, "e-1"), (P1, P2)))
                self.clear()

    def test_with_another_live_entry_the_house_is_what_that_one_says(self):
        for answers, state, phases in (
                (DAILY_RUNNING, ("5", False, None), (P1, P2)),
                (DAILY_CANCELLED, ("2", True, None), (None, None)),
                (DAILY_WRITTEN_OFF, ("7", False, "d-1"), (P1, P2)),
                ({"Date of agreement": "2026-09-01", "x": "y"}, ("3", False, None), (None, None))):
            with self.subTest(state):
                self.sync(self.entry("d-1", answers, pe.DAILY_REPORTING, self.EARLY))
                self.sync(self.entry("e-1", WRITTEN_OFF))
                self.assertEqual(self.state(), ("7", False, "e-1"))
                self.sync(self.entry("e-1", WRITTEN_OFF, voided=True))
                self.assertEqual((self.state()[0], bool(self.state()[1]), self.state()[2]), state)
                self.assertEqual(self.phases(), phases)
                self.clear()

    def test_voiding_the_new_agreement_brings_the_write_off_back(self):
        self.sync(self.entry("e-1", WRITTEN_OFF, when=self.EARLY))
        new = dict(NEW_AGREEMENT, **{"Date on which door is given": "2026-12-24", "Construction status": "Under construction"})
        self.sync(self.entry("e-2", new, when=self.LATE))
        self.assertEqual(self.state()[:2], ("5", False))
        self.sync(self.entry("e-2", new, when=self.LATE, voided=True))
        self.assertEqual((self.state(), self.phases()), (("7", False, "e-1"), (P1, P2)))
        self.assertIsNone(self.row().phase_three_material_date)

    def test_voiding_the_replaced_write_off_leaves_the_new_agreement(self):
        self.sync(self.entry("e-1", WRITTEN_OFF, when=self.EARLY))
        self.sync(self.entry("e-2", NEW_AGREEMENT, when=self.LATE))
        before = self.values()
        self.sync(self.entry("e-1", WRITTEN_OFF, when=self.EARLY, voided=True))
        self.assertEqual(self.values(), before)

    def test_an_ordinary_entry_voided_takes_its_status_along(self):
        self.sync(self.entry("d-1", {"Date of agreement": "2026-10-01", "x": "y"}, pe.DAILY_REPORTING, self.EARLY))
        self.sync(self.entry("e-1", RUNNING))
        self.assertEqual(self.state()[0], "5")
        self.sync(self.entry("e-1", RUNNING, voided=True))
        self.assertEqual((self.state(), self.phases()), (("3", False, None), (None, None)))


class TwoEntriesTests(WriteOffCase):
    """An old agreement written off and a new one running: the newer entry decides, in whatever order they arrive."""

    EARLY, LATE = "2026-12-01T06:00:00.000Z", "2026-12-22T06:00:00.000Z"

    def both_orders(self, old, new):
        results = []
        for order in ((old, new), (new, old)):
            self.clear()
            for record in order:
                self.sync(record)
            self.sync(*order, save_unchanged=True)
            status, cancelled, uuid = self.state()
            results.append(((status, cancelled, uuid if status == "7" else None), self.phases(), self.row().agreement_date, self.row().source_uuid))
        self.assertEqual(results[0], results[1])
        return results[0]

    def test_a_new_agreement_replaces_the_write_off_with_nothing_left_of_it(self):
        found = self.both_orders(self.entry("e-1", WRITTEN_OFF, when=self.EARLY),
                                 self.entry("e-2", NEW_AGREEMENT, when=self.LATE, subject="sub-2"))
        self.assertEqual(found, (("3", False, None), (None, None), date(2026, 12, 20), "e-2"))

    def test_an_older_entry_does_not_take_a_write_off_back(self):
        found = self.both_orders(self.entry("e-1", RUNNING, when=self.EARLY, subject="sub-2"),
                                 self.entry("e-2", WRITTEN_OFF, when=self.LATE))
        self.assertEqual(found, (("7", False, "e-2"), (P1, P2), AGREED, "e-2"))

    def test_the_tracking_form_counts_before_the_old_form_whatever_the_day(self):
        found = self.both_orders(self.entry("e-1", WRITTEN_OFF, when=self.EARLY),
                                 self.entry("d-1", DAILY_RUNNING, pe.DAILY_REPORTING, self.LATE))
        self.assertEqual(found[0], ("7", False, "e-1"))
        found = self.both_orders(self.entry("d-1", DAILY_WRITTEN_OFF, pe.DAILY_REPORTING, self.LATE),
                                 self.entry("e-1", NEW_AGREEMENT, when=self.EARLY))
        self.assertEqual((found[0][0], found[1]), ("3", (None, None)))

    def test_an_entry_without_an_agreement_leaves_the_write_off_standing(self):
        for form in (pe.TRACKING, pe.DAILY_REPORTING):
            for number, answers in enumerate((
                    {"Comment if any ?": "door locked", "Construction status": "Not started yet"},
                    {"Comment if any ?": "door locked", "Construction status": "Under construction"},
                    {"Phase 1 delivery date (latest)": "2026-10-10", "Date on which bricks are given": "2026-10-10"},
                    {pe.CANCELLED_ON: "2026-12-10", pe.SHIFTED: "No"})):
                with self.subTest((form, number)):
                    found = self.both_orders(self.entry("e-1", WRITTEN_OFF, when=self.EARLY), self.entry("x-1", answers, form, self.LATE))
                    self.assertEqual(found[:3], (("7", False, "e-1"), (P1, P2), AGREED))

    def test_an_old_form_write_off_stands_when_a_tracking_entry_says_nothing_of_the_toilet(self):
        self.sync(self.entry("d-1", DAILY_WRITTEN_OFF, pe.DAILY_REPORTING, self.EARLY))
        self.sync(self.entry("e-1", {"Comment if any ?": "x", "Construction status": "Not started yet"}, when=self.LATE))
        self.assertEqual((self.state(), self.phases(), self.row().agreement_date), (("7", False, "d-1"), (P1, P2), AGREED))

    def test_a_write_off_without_an_agreement_does_not_empty_the_one_that_has_it(self):
        bare = {key: WRITTEN_OFF[key] for key in ("Construction status", pe.CANCELLED_ON, pe.SHIFTED, pe.WRITE_OFF, pe.WRITE_OFF_DATE)}
        found = self.both_orders(self.entry("e-1", WRITTEN_OFF, when=self.EARLY), self.entry("e-2", bare, when=self.LATE))
        self.assertEqual(found[:3], (("7", False, "e-1"), (P1, P2), AGREED))

    def test_a_yes_that_is_not_used_is_named_for_a_person(self):
        old, new = self.entry("e-1", WRITTEN_OFF, when=self.EARLY), self.entry("e-2", NEW_AGREEMENT, when=self.LATE)
        self.sync(new)
        run = self.sync(old)
        self.assertEqual(self.extras[pe.UNUSED_WRITE_OFF_EXTRA], "Lokmanya Nagar 42")
        self.assertEqual((run.records_ok, run.steps.get().records_skipped), (0, 1))
        self.assertIn("decide by hand): Lokmanya Nagar 42", "\n".join(email.run_lines(run)))

    def test_the_same_agreement_running_in_a_newer_entry_is_named_too(self):
        old, new = self.entry("e-1", WRITTEN_OFF, when=self.EARLY), self.entry("e-2", RUNNING, when=self.LATE)
        for order in ((old, new), (new, old)):
            self.clear()
            self.sync(order[0])
            self.assertNotIn(pe.UNUSED_WRITE_OFF_EXTRA, self.extras)
            self.sync(order[1])
            self.assertEqual((self.state()[0], self.extras[pe.UNUSED_WRITE_OFF_EXTRA]), ("5", "Lokmanya Nagar 42"))

    def test_a_house_a_new_agreement_has_taken_over_is_not_changed_by_an_older_entry(self):
        new = self.entry("e-2", dict(NEW_AGREEMENT, **{"Construction status": "Under construction"}), when=self.LATE)
        later_visit = self.entry("e-3", {"Phase 1 delivery date (latest)": "2026-12-24", "Construction status": "Under construction"},
                                 when="2026-12-25T06:00:00.000Z")
        for first in ("write-off", "agreement"):
            for change in (CANCELLED, dict(CANCELLED, **{pe.WRITE_OFF: "No"}), RUNNING):
                with self.subTest((first, change)):
                    self.clear()
                    old = self.entry("e-1", WRITTEN_OFF, when=self.EARLY)
                    for record in ((old, new) if first == "write-off" else (new, old)):
                        self.sync(record)
                    self.sync(later_visit)
                    before = self.values()
                    self.sync(self.entry("e-1", change, when=self.EARLY))
                    self.sync(self.entry("e-1", dict(change, x="y"), when=self.EARLY))
                    self.assertEqual(self.values(), before)
                    self.assertEqual((before["status"], before["phase_one_material_date"]), ("5", date(2026, 12, 24)))

    def test_it_stays_taken_over_when_a_later_visit_is_voided(self):
        self.sync(self.entry("e-1", WRITTEN_OFF, when=self.EARLY))
        self.sync(self.entry("e-2", dict(NEW_AGREEMENT, **{"Construction status": "Under construction"}), when=self.LATE))
        visit = {"Phase 1 delivery date (latest)": "2026-12-24", "Construction status": "Under construction"}
        self.sync(self.entry("e-3", visit, when="2026-12-25T06:00:00.000Z"))
        self.sync(self.entry("e-1", CANCELLED, when=self.EARLY))
        self.sync(self.entry("e-3", visit, when="2026-12-25T06:00:00.000Z", voided=True))
        self.assertEqual(self.state()[:2], ("5", False))
        self.sync(self.entry("e-1", dict(CANCELLED, x="y"), when=self.EARLY))
        self.assertEqual(self.state()[:2], ("5", False))

    def test_entries_without_any_write_off_go_on_as_before(self):
        self.sync(self.entry("e-2", RUNNING, when=self.LATE))
        self.sync(self.entry("e-1", CANCELLED, when=self.EARLY))
        self.assertEqual(self.state(), ("2", True, None))

    def test_a_yes_that_was_not_used_counts_when_the_newer_entry_is_voided(self):
        """The older entry was saved after the newer one, so the row carries its uuid as the source."""
        new = {pe.TRACKING: dict(NEW_AGREEMENT, **{"Construction status": "Under construction", "Date on which door is given": "2026-12-24"}),
               pe.DAILY_REPORTING: {"Date of agreement": "2026-12-20", "Date on which door is given": "2026-12-24"}}
        for form, running, cancelled, written_off in FORMS:
            for new_form in (pe.TRACKING, form):
                for order in (("old", "new"), ("new", "old")):
                    with self.subTest((form, new_form, order)):
                        self.clear()
                        entries = {"old": (("e-1", running, form, self.EARLY),), "new": (("e-2", new[new_form], new_form, self.LATE),)}
                        for name in order:
                            for values in entries[name]:
                                self.sync(self.entry(*values))
                        self.sync(self.entry("e-1", written_off, form, self.EARLY))
                        self.assertEqual(self.state()[0], "5")
                        self.sync(self.entry("e-2", new[new_form], new_form, self.LATE, voided=True))
                        self.assertEqual((self.state(), self.phases()), (("7", False, "e-1"), (P1, P2)))
                        self.assertIsNone(self.row().phase_three_material_date)

    def test_an_old_visit_voided_does_not_touch_a_house_taken_over(self):
        self.sync(self.entry("e-0", {"Comment if any ?": "x", "Construction status": "Under construction"}, when="2026-11-01T06:00:00.000Z"))
        self.sync(self.entry("e-1", WRITTEN_OFF, when=self.EARLY))
        self.sync(self.entry("e-2", NEW_AGREEMENT, when=self.LATE))
        ToiletConstruction.objects.update(status="6", completion_date=date(2026, 12, 28))       # typed
        before = self.values()
        self.sync(self.entry("e-0", {"Comment if any ?": "x", "Construction status": "Under construction"}, when="2026-11-01T06:00:00.000Z", voided=True))
        self.assertEqual(self.values(), before)

    def test_a_new_agreement_that_does_not_count_is_named_for_a_person(self):
        for when in ("2026-11-20T06:00:00.000Z", self.EARLY, None):     # an earlier visit, the same moment, no visit time
            old, new = self.entry("e-2", WRITTEN_OFF, when=self.EARLY), self.entry("e-1", NEW_AGREEMENT, when=when)
            for order in ((old, new), (new, old)):
                with self.subTest((when, order[0]["ID"])):
                    self.clear()
                    self.sync(order[0])
                    self.assertNotIn(pe.UNUSED_AGREEMENT_EXTRA, self.extras)
                    run = self.sync(order[1])
                    self.assertEqual((self.state(), self.extras.get(pe.UNUSED_AGREEMENT_EXTRA)), (("7", False, "e-2"), "Lokmanya Nagar 42"))
                    self.assertIn("decide by hand): Lokmanya Nagar 42", "\n".join(email.run_lines(run)))

    def test_an_older_entry_of_the_same_agreement_is_not_named(self):
        old, new = self.entry("e-1", RUNNING, when=self.EARLY), self.entry("e-2", WRITTEN_OFF, when=self.LATE)
        for order in ((old, new), (new, old)):
            self.clear()
            for record in order:
                self.sync(record)
                self.assertNotIn(pe.UNUSED_AGREEMENT_EXTRA, self.extras)

    def test_a_new_agreement_emptied_later_gives_the_write_off_back(self):
        for form, running, cancelled, written_off in FORMS:
            for answers in ({"Comment if any ?": "by mistake"}, {"Comment if any ?": "by mistake", "Construction status": "Not started yet"}):
                with self.subTest((form, answers)):
                    self.clear()
                    self.sync(self.entry("e-1", written_off, form, self.EARLY))
                    self.sync(self.entry("e-2", dict(NEW_AGREEMENT, **{"Date on which door is given": "2026-12-24"}), form, self.LATE))
                    self.assertNotEqual(self.state()[0], "7")
                    self.sync(self.entry("e-2", answers, form, self.LATE))
                    row = self.row()
                    self.assertEqual((self.state(), self.phases(), row.agreement_date, row.phase_three_material_date),
                                     (("7", False, "e-1"), (P1, P2), AGREED, None))
                    self.assertEqual((row.source_uuid, row.source_form), ("e-1", "tracking" if form == pe.TRACKING else "daily_reporting"))

    def test_a_visit_after_the_new_agreement_does_not_bring_the_write_off_back(self):
        self.sync(self.entry("e-1", WRITTEN_OFF, when=self.EARLY))
        self.sync(self.entry("e-2", NEW_AGREEMENT, when=self.LATE))
        self.sync(self.entry("e-3", {"Comment if any ?": "x", "Construction status": "Not started yet"}, when="2026-12-25T06:00:00.000Z"))
        self.assertEqual((self.state()[0], self.row().agreement_date), ("3", date(2026, 12, 20)))

    def test_two_write_offs_belong_to_the_newer_entry(self):
        found = self.both_orders(self.entry("e-1", WRITTEN_OFF, when=self.EARLY, subject="sub-2"),
                                 self.entry("e-2", WRITTEN_OFF, when=self.LATE))
        self.assertEqual(found[0], ("7", False, "e-2"))


class OldWriteOffTests(WriteOffCase):
    def lines(self, run):
        """[(status, house)] of the run's log."""
        with open(run.detail_file_path, encoding="utf-8") as handle:
            rows = [line for line in handle if "  SKIP  " in line or "  OK    " in line or "  FAIL  " in line]
        return [(line.split()[2], "42" in line.split("Lokmanya Nagar")[-1].split("e-")[0]) for line in rows]

    def test_an_old_write_off_stays_as_it_is_whatever_its_forms_say(self):
        self.house(status="7", agreement_date=date(2020, 1, 1), comment="old")
        before = self.values()
        for answers in (WRITTEN_OFF, CANCELLED, {"Comment if any ?": "x", "Construction status": "Not started yet"}, dict(WRITTEN_OFF, **{pe.SHIFTED: "Yes, Outside the Slum"})):
            self.sync(self.entry("e-1", answers))
            self.assertNotIn(pe.OLD_WRITE_OFF_EXTRA, self.extras)
        self.sync(self.entry("d-1", DAILY_WRITTEN_OFF, pe.DAILY_REPORTING))
        self.sync(self.entry("d-1", DAILY_WRITTEN_OFF, pe.DAILY_REPORTING, voided=True), self.entry("e-1", WRITTEN_OFF, voided=True))
        self.assertEqual(self.values(), before)

    def test_a_new_agreement_of_an_old_write_off_is_named_for_a_person(self):
        self.house(status="7")
        before = self.values()
        for form, answers, _, _ in FORMS:
            self.sync(self.entry("e-1", answers, form))
            self.assertEqual(self.extras[pe.OLD_WRITE_OFF_EXTRA], "Lokmanya Nagar 42")
            self.assertEqual(self.values(), before)
            Record.objects.all().delete()

    def test_the_house_is_counted_once_as_skipped_and_named_in_the_log(self):
        self.house(status="7")
        for answers in (WRITTEN_OFF, RUNNING):
            run = self.sync(self.entry("e-1", answers))
            step = run.steps.get()
            self.assertEqual((step.records_total, step.records_ok, step.records_failed, step.records_skipped), (0, 0, 0, 1))
            city = step.city_stats.get()
            self.assertEqual((city.records_ok, city.records_failed, city.records_skipped), (0, 0, 1))
            self.assertEqual((step.status, self.lines(run)), ("success", [("SKIP", True)]))


class SwitchedOffTests(WriteOffCase):
    @override_settings(WRITE_OFF_FROM_AVNI=False)
    def test_the_answer_is_not_read(self):
        for form, running, cancelled, written_off in FORMS:
            with self.subTest(form):
                self.sync(self.entry("e-1", dict(written_off, **{pe.SHIFTED: "Yes, Within the Slum"}), form))
                self.assertNotIn(pe.SHIFTED_WRITE_OFF_EXTRA, self.extras)
                self.sync(self.entry("e-1", written_off, form))
                self.assertEqual((self.state(), self.phases()), (("2", True, None), (None, None)))
                self.sync(self.entry("e-1", written_off, form, voided=True))
                self.assertEqual(self.state(), (None, None, None))
                self.clear()

    def test_a_write_off_made_before_can_still_be_undone(self):
        for voided in (False, True):
            for form, running, cancelled, written_off in FORMS:
                with self.subTest((form, voided)):
                    self.sync(self.entry("e-1", written_off, form))
                    with override_settings(WRITE_OFF_FROM_AVNI=False):
                        self.sync(self.entry("e-1", written_off, form, voided=voided))
                    self.assertEqual(self.state(), (None, False, None) if voided else ("2", True, None))
                    self.assertEqual(self.phases(), (None, None))
                    self.clear()


class SavepointTests(WriteOffCase):
    def test_a_save_that_fails_does_not_end_the_transaction_around_it(self):
        bad = self.entry("e-0", dict(RUNNING, **{"Type of material support provided": "x" * 200}))     # refused by the database
        subject = subject_record()
        subject["enrolments"] = [{"ID": "enr-1", "Subject ID": "sub-1", "Program": "Sanitation program", "observations": {}, "audit": {},
                                  "encounters": [bad, self.entry("e-1", WRITTEN_OFF)]}]
        self.api.routes[paths.subject("sub-1")] = subject
        with transaction.atomic():
            connector.sync_subject("sub-1", sync_context(self.api))
        self.assertEqual(self.state(), ("7", False, "e-1"))
