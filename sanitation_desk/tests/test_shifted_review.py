"""Shifted houses, the points of the security review of 31-12-2026: doubt that only AVNI shows, write-offs, saves that were
not confirmed, two shifts on one challan, and an automatic run that says when something is wrong."""

import json
from io import StringIO
from unittest import mock

import requests
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from invoices.models import Invoice, InvoiceHouse, InvoiceLine
from invoices.tests.support import make_material, make_vendor
from avni import paths
from mastersheet.models import ToiletConstruction
from notification.models import JobStep
from notification.services import reporting
from sanitation_desk.models import RecordChange
from sanitation_desk.services import challan_plan, register, safe_write, shifted_challans
from sanitation_desk.tests import support
from sanitation_desk.tests.test_shifted_challans import GIVER, NEIGHBOUR, ORIGINAL, RECEIVER, SHIFTED_ON, LINE, ShiftCase, StampingApi

SECOND_LINE = "House 44 changed to 162: Phase 1 material shifted on 26-12-2026"
SERVICE = "sanitation_desk.services.shifted_challans"


class TwoOnOneChallan(ShiftCase):
    """Houses 43 and 44 are both on challan 366; 43 went to 161 and 44 to 162."""

    def second_shift(self, comment=None):
        self.house("hh-44", "44")
        self.house("hh-162", "162")
        self.gives(giver="hh-44", to=("hh-162",))
        self.receives("hh-162", giver="hh-44", number="44")
        self.challan(houses=(GIVER, "hh-44"), comment=comment)

    def saved_now(self):
        """AVNI stamps every save with the present moment, as it really does."""
        real = StampingApi.stamp

        def stamp(api, day):
            return real(api, day) if day != "2026-12-28" else timezone.now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:23] + "Z"
        patcher = mock.patch.object(StampingApi, "stamp", stamp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def undo(self, record):
        source, item = safe_write.revert_item(record)
        with mock.patch("sanitation_desk.services.challan_io.client", return_value=self.api):
            review = safe_write.preview(self.user, self.slum, source, [item], api=self.api)
            warnings = [warning for one in review["records"] for warning in one["warnings"]]
            done = safe_write.confirm(self.user, review["token"], [warning["key"] for warning in warnings], "undo",
                                      "The shift was entered wrong.", api=self.api)
        self.assertEqual(done.records.get().status, "verified")
        return [warning["text"] for warning in warnings]


class SecondChallanInAvniTests(ShiftCase):
    def test_a_second_challan_made_on_a_phone_after_the_sync_stops_the_change(self):
        line = self.one()
        self.challan("ch-2", "367", day="2026-11-27")
        result = self.press(line)
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("already in challan 367 for Bricks, Cement", result["message"])
        self.assertEqual(self.patches(), [])

    def test_a_second_challan_made_between_the_review_and_the_write(self):
        line, real = self.one(), safe_write.confirm

        def confirm(*args, **kwargs):
            self.challan("ch-2", "367", day="2026-11-27")
            return real(*args, **kwargs)
        with mock.patch(SERVICE + ".safe_write.confirm", side_effect=confirm):
            self.assertNotEqual(self.press(line)["state"], "verified")
        self.assertEqual(self.patches(), [])

    def test_a_second_challan_without_a_date_is_a_doubt_too(self):
        line = self.one()
        self.challan("ch-2", "367", day=None)
        self.assertEqual(self.press(line)["state"], "not_applied")

    def test_other_material_or_another_phase_is_no_doubt(self):
        line = self.one()
        self.challan("ch-2", "367", materials=("Sanala",))
        self.challan("ch-3", "368", phase="Phase 2", materials=("Pan",))
        self.assertEqual(self.press(line)["state"], "verified")

    def refused_beside_a_challan_of(self, day):
        line = self.one()
        self.challan("ch-4", "369", day=day)
        result = self.press(line)
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("came by shifting", result["message"])
        self.assertEqual(self.patches(), [])

    def test_the_form_refuses_beside_a_later_challan_of_the_same_material(self):
        self.refused_beside_a_challan_of("2026-12-28")

    def test_the_form_refuses_beside_a_much_older_challan_of_the_same_material(self):
        self.refused_beside_a_challan_of("2026-06-01")


class WriteOffTests(ShiftCase):
    WRITTEN_OFF = {"Is the material written off ?": "Yes"}

    def test_the_givers_entry_says_written_off_and_shifted(self):
        self.gives(status=register.CANCELLED, extra=self.WRITTEN_OFF)
        self.refused("House 43's entry says the material was written off.")

    def test_a_cancelled_giver_that_shifted_is_the_usual_case(self):
        self.gives(status=register.CANCELLED, extra={"Is the material written off ?": "No"})
        self.assertEqual(self.one()["reason"], "")

    def test_the_receivers_entry_says_written_off(self):
        self.receives(extra=self.WRITTEN_OFF)
        self.refused("House 161's entry says the material was written off.")

    def test_an_old_or_a_new_write_off_of_either_house(self):
        self.sync()
        for number, shown in (("0043", "43"), ("161", "161")):
            for uuid in (None, "", "trk-x"):
                with self.subTest(number=number, uuid=uuid), transaction.atomic():
                    ToiletConstruction.objects.filter(household_number=number).delete()      # the row the sync made
                    ToiletConstruction.objects.create(slum=self.slum, household_number=number, status="7", written_off_uuid=uuid)
                    line, = shifted_challans.propose(self.slum)
                    self.assertEqual((line["reason"], line["without_doubt"]), ("House {} is written off in the mastersheet.".format(shown), False))
                    transaction.set_rollback(True)      # an old write-off cannot be deleted

    def test_the_write_off_of_another_house_or_another_status_does_not_count(self):
        ToiletConstruction.objects.create(slum=self.slum, household_number="143", status="7")
        ToiletConstruction.objects.create(slum=self.slum, household_number="43", status="2")
        self.assertEqual(self.one()["reason"], "")

    def test_written_off_in_avni_after_the_sync(self):
        line = self.one()
        for house in (GIVER, RECEIVER):
            entry = self.api.routes[paths.program_encounter("trk-" + house)]["observations"]
            entry.update(self.WRITTEN_OFF)
            self.assertEqual(self.press(line)["state"], "not_applied", house)
            entry.pop("Is the material written off ?")
        self.assertEqual(self.patches(), [])


class NotConfirmedTests(ShiftCase):
    def test_a_save_avni_did_not_confirm_is_not_called_changed_back(self):
        def server_error(api, *args, **kwargs):
            return support.FakeResponse(500, {"message": "x"})

        def silence(api, *args, **kwargs):
            raise requests.exceptions.ReadTimeout("slow")
        line = self.one()
        for answer in (server_error, silence):
            with mock.patch.object(StampingApi, "patch", answer):
                self.assertEqual(self.press(line)["state"], "written")
            again = self.refused("was not confirmed", "Check against AVNI")
            self.assertNotIn("changed back", again["reason"])
            self.assertEqual(again["change_set_id"], RecordChange.objects.latest("id").change_set_id)
            RecordChange.objects.update(status="failed")


class DesksOwnSaveTests(TwoOnOneChallan):
    def test_both_houses_of_one_challan_can_be_changed_one_after_the_other(self):
        self.saved_now()
        self.second_shift()
        self.assertEqual(self.press(self.lines()[0])["state"], "verified")
        self.assertEqual(self.press(self.one())["state"], "verified")
        self.assertEqual((sorted(self.on()), self.comment()), (sorted([RECEIVER, "hh-162"]), LINE + "\n" + SECOND_LINE))

    def test_somebody_elses_change_after_the_desks_still_waits(self):
        self.saved_now()
        self.second_shift()
        self.press(self.lines()[0])
        self.api.routes[paths.subject("ch-1")]["audit"].update(
            {"Last modified at": timezone.now().strftime("%Y-%m-%dT%H:%M:%S.999Z"), "Last modified by": "asha@shelter"})
        result = self.press(self.one())
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("asha@shelter", result["message"])

    def test_somebody_elses_change_just_before_the_desks_still_waits(self):
        """A person ticked the warning about it on the desk; that does not end the 24 hours for the next change."""
        self.saved_now()
        self.second_shift()
        self.challan(houses=(GIVER, "hh-44"), modified=timezone.now().strftime("%Y-%m-%dT%H:%M:%S.000Z"))
        self.sync()
        with mock.patch("sanitation_desk.services.challan_io.client", return_value=self.api):
            review = safe_write.preview(self.user, self.slum, "challan", [{"uuid": "ch-1", "wanted": {"number": "370"}}], api=self.api)
            keys = [warning["key"] for warning in review["records"][0]["warnings"]]
            safe_write.confirm(self.user, review["token"], keys, "wrong_number", "The photo shows 370.", api=self.api)
        result = self.press(self.lines()[0])
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("changed in AVNI in the last {} hours".format(challan_plan.RECENT_HOURS), result["message"])


class UndoOneOfTwoTests(TwoOnOneChallan):
    def test_each_undo_takes_out_only_its_own_line(self):
        for comment in (None, "Paid by cash", "Paid by cash\n"):
            for first in (0, 1):
                with self.subTest(comment=comment, first=first):
                    RecordChange.objects.update(record_uuid="earlier")      # the log cannot be deleted
                    self.second_shift(comment)
                    self.press(self.lines()[0])
                    self.press(self.one())
                    records = list(RecordChange.objects.filter(record_uuid="ch-1").order_by("id"))
                    kept = (SECOND_LINE, LINE)[first]
                    self.undo(records[first])
                    self.assertEqual(self.comment(), "{}\n{}".format(comment, kept) if comment else kept)
                    self.undo(records[1 - first])
                    self.assertEqual((self.comment(), sorted(self.on())), (comment, sorted([GIVER, "hh-44"])))

    def test_a_note_written_since_stays(self):
        self.press()
        record = self.api.routes[paths.subject("ch-1")]
        record["observations"][register.COMMENTS] = LINE + "\nTwo bags were wet."
        self.assertTrue(any("Only the line" in text for text in self.undo(RecordChange.objects.get())))
        self.assertEqual(self.comment(), "Two bags were wet.")

    def test_an_undo_can_be_undone(self):
        self.challan(comment="Paid by cash")
        self.press()
        self.undo(RecordChange.objects.latest("id"))
        self.undo(RecordChange.objects.latest("id"))
        self.assertEqual((sorted(self.on()), self.comment()), (sorted([NEIGHBOUR, RECEIVER]), "Paid by cash\n" + LINE))


class TrialBillTests(ShiftCase):
    def test_a_trial_bill_without_a_challan_number_holds_the_house(self):
        bricks = make_material()
        invoice = Invoice.objects.create(vendor=make_vendor(self.city, "Krupa"), bill_number="T-1", bill_date="2026-12-01",
                                         status="entered", is_practice=True, created_by=self.user, modified_by=self.user)
        line = InvoiceLine.objects.create(invoice=invoice, slum=self.slum, material=bricks, phase="p1", source="toilet", rate=1, gst_percent=0)
        InvoiceHouse.objects.create(line=line, slum=self.slum, household_number="43", material=bricks, phase="p1", quantity=1,
                                    qty_source="kit", is_active=False)
        self.assertEqual(self.one()["reason"], "", "it takes the new house when it is opened")
        InvoiceHouse.objects.update(household_number="161", household_key="161")
        self.refused("Bill T-1 (Krupa) holds Phase 1 of house 161.")
        Invoice.objects.update(status="cancelled")
        self.assertEqual(self.one()["reason"], "")


class ShiftedOnAgainTests(ShiftCase):
    def shift_on(self, to="hh-200", number="200"):
        self.house(to, number)
        self.receives(extra={register.IS_SHIFTED: register.WITHIN_SLUM, register.SHIFTED_ON: "2026-12-30",
                             register.SHIFTED_TO["Phase 1"]: [to]})
        self.receives(to, giver=RECEIVER, number="161", on="2026-12-30")

    def test_the_first_line_leaves_when_the_whole_way_is_done(self):
        self.press()
        self.shift_on()
        line = self.one()
        self.assertEqual((line["giver_number"], line["reason"]), ("161", ""))
        self.assertEqual(self.press(line)["state"], "verified")
        self.assertEqual(self.on(), [NEIGHBOUR, "hh-200"])
        self.assertEqual(self.lines(), [])

    def test_a_circle_of_shifts_ends(self):
        self.press()
        self.receives(extra={register.IS_SHIFTED: register.WITHIN_SLUM, register.SHIFTED_ON: "2026-12-30",
                             register.SHIFTED_TO["Phase 1"]: [GIVER]})
        self.gives(extra={register.SHIFTED: json.dumps({"v": 1, "ph": {"Phase 1": {"d": ORIGINAL, "src": [
            {"u": RECEIVER, "n": "161", "sd": "2026-12-30"}]}}})})
        self.challan(houses=(NEIGHBOUR,))
        self.assertTrue(all(line["reason"] for line in self.lines()))


@override_settings(SHIFTED_CHALLANS_AUTOMATIC=True, SHIFTED_CHALLANS_USER="data")
class AutomaticRunTests(ShiftCase):
    def three(self):
        """Lines 43 -> 161, 60 -> 70 and 61 -> 71, each on its own challan."""
        for giver, receiver in (("60", "70"), ("61", "71")):
            self.house("hh-" + giver, giver)
            self.house("hh-" + receiver, receiver)
            self.gives(giver="hh-" + giver, to=("hh-" + receiver,))
            self.receives("hh-" + receiver, giver="hh-" + giver, number=giver)
            self.challan("ch-" + giver, "4" + giver, houses=("hh-" + giver,))

    def nightly(self):
        """The step as the nightly job runs and records it."""
        from avni.jobs.steps import run_step
        self.sync()
        with mock.patch("sanitation_desk.services.challan_io.client", return_value=self.api), \
                mock.patch("sanitation_desk.services.safe_write.client", return_value=self.api):
            recorder = reporting.start("avni_daily_sync")
            run_step(recorder, "shifted_challans", shifted_challans.after_sync, from_date=None)
            recorder.finish()
        return JobStep.objects.latest("id")

    def test_a_good_night_is_a_success(self):
        step = self.nightly()
        self.assertEqual((step.status, step.error or ""), ("success", ""))
        self.assertEqual(self.on(), [NEIGHBOUR, RECEIVER])

    def test_changed_form_rules_stop_it(self):
        with mock.patch("sanitation_desk.services.rule_history.notice", return_value="The form's rules changed in AVNI"):
            step = self.nightly()
        self.assertEqual(self.patches(), [])
        self.assertEqual(step.status, "partial")
        self.assertIn("rules changed", step.error)

    def test_a_missing_user_is_a_problem_in_the_mail(self):
        User.objects.create(username="reader")
        for name in ("", "nobody", "reader"):
            with override_settings(SHIFTED_CHALLANS_USER=name):
                step = self.nightly()
            self.assertEqual(step.status, "partial", name)
            self.assertIn("SHIFTED_CHALLANS_USER", step.error)
        self.assertEqual(self.patches(), [])

    def test_a_user_who_may_not_work_in_the_slum_is_a_problem(self):
        with mock.patch(SERVICE + ".permissions.slum_allowed", return_value=False):
            step = self.nightly()
        self.assertEqual((step.status, self.patches()), ("partial", []))
        self.assertIn("SHIFTED_CHALLANS_USER", step.error)

    def test_avni_not_answering_is_a_problem(self):
        self.three()
        with mock.patch(SERVICE + ".apply", side_effect=requests.exceptions.ConnectionError("host")) as apply:
            step = self.nightly()
        self.assertEqual((step.status, apply.call_count), ("partial", 1))
        self.assertIn("AVNI did not answer", step.error)

    def test_a_save_that_was_not_confirmed_is_a_problem(self):
        with mock.patch.object(StampingApi, "patch", lambda api, *args, **kwargs: support.FakeResponse(500, {"message": "x"})):
            step = self.nightly()
        self.assertEqual((step.status, step.records_failed), ("partial", 1))
        self.assertIn("1 not saved or not confirmed: ", step.error)      # the mail shows this

    def test_an_unexpected_error_on_one_line_does_not_stop_the_others(self):
        self.three()
        real, calls = shifted_challans.apply, []

        def apply(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise KeyError("Sunita Pawar")
            return real(*args, **kwargs)
        with mock.patch(SERVICE + ".apply", side_effect=apply), self.assertLogs(SERVICE, "ERROR") as logs:
            step = self.nightly()
        self.assertEqual((len(calls), len(self.patches())), (3, 2))
        self.assertEqual((step.status, step.records_failed), ("partial", 1))
        self.assertIn("unexpected error (KeyError)", step.error)
        told = "\n".join(logs.output) + json.dumps(step.sample_failures) + (step.error or "")
        self.assertIn("KeyError", told)
        self.assertNotIn("Sunita", told)

    def test_three_unexpected_errors_in_a_row_stop_it(self):
        self.three()
        self.house("hh-62", "62")
        self.house("hh-72", "72")
        self.gives(giver="hh-62", to=("hh-72",))
        self.receives("hh-72", giver="hh-62", number="62")
        self.challan("ch-62", "462", houses=("hh-62",))
        with mock.patch(SERVICE + ".apply", side_effect=KeyError("x")) as apply, self.assertLogs(SERVICE, "ERROR"):
            step = self.nightly()
        self.assertEqual((apply.call_count, step.status), (3, "partial"))
        self.assertIn("stopped", step.error)

    def test_no_more_than_the_nights_share(self):
        self.assertEqual(shifted_challans.CHANGES_A_NIGHT, 25)
        self.three()
        with mock.patch(SERVICE + ".CHANGES_A_NIGHT", 2):
            step = self.nightly()
            self.assertEqual((len(self.patches()), step.status), (2, "success"))
            self.assertEqual(step.extras["left_for_the_next_night"], "1")
            self.nightly()
        self.assertEqual(len(self.patches()), 3)

    def test_the_command_does_nothing_either_when_the_rules_changed(self):
        self.sync()
        with mock.patch("sanitation_desk.services.rule_history.notice", return_value="The form's rules changed in AVNI."), \
                self.assertRaisesMessage(CommandError, "The form's rules changed in AVNI. Nothing was changed."):
            call_command("shifted_challans", "--apply", "--user", "data", stdout=StringIO())
        self.assertEqual(self.patches(), [])
