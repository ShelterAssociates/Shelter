"""The "Old-date limits lifted until" flag: set on one entry or from a file, ended early, shown, logged."""

import io
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from avni import paths
from avni.client import reset_client, use_client
from avni.models import AvniForm, AvniFormQuestion
from avni.tests.support import located, make_city, make_slum
from sanitation_desk.models import ChangeSet, FieldChange, RecordChange
from sanitation_desk.services import days, entries, old_date, old_date_upload
from sanitation_desk.tests import support
from sanitation_desk.tests.test_safe_write import PutApi
from survey.models import Record

AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
FLAG = old_date.FLAG


def ahead(count):
    return days.today() + timedelta(days=count)


def make_factsheet_form():
    form = AvniForm.objects.create(uuid=entries.FACTSHEET_FORM, name="Family factsheet form", form_type="ProgramEncounter",
                                   definition={"formElementGroups": [{"uuid": "g-f", "name": "General Information", "displayOrder": 1,
                                                                      "formElements": []}]})
    AvniFormQuestion.objects.create(form=form, uuid="f1", question_name="Number of members", concept_name="Number of members",
                                    concept_uuid="c-f1", data_type="Numeric", group_name="General Information", display_order=1)
    return form


def factsheet_entry(uuid="ff-1", household="hh-1", **changes):
    record = support.tracking_entry(uuid, household)
    record.update({"Encounter type": "Family factsheet", "observations": dict({"Number of members": 4}, **changes)})
    return record


class StateTests(SimpleTestCase):
    def test_no_flag_an_active_flag_and_one_that_has_ended(self):
        today = days.today()
        self.assertEqual(old_date.state({"observations": {}}), {"until": None, "until_shown": "", "active": False, "ended": False})
        self.assertEqual(old_date.state({"observations": {FLAG: today.isoformat()}}),
                         {"until": today.isoformat(), "until_shown": today.strftime("%d-%m-%Y"), "active": True, "ended": False})
        # the phone app's way of storing a day: India midnight as a UTC instant
        tomorrow = ahead(1)
        stored = (tomorrow - timedelta(days=1)).isoformat() + "T18:30:00.000Z"
        self.assertEqual(old_date.state({"observations": {FLAG: stored}})["until"], tomorrow.isoformat())
        ended = old_date.state({"observations": {FLAG: ahead(-1).isoformat()}})
        self.assertEqual((ended["active"], ended["ended"]), (False, True))

    def test_days_are_whole_numbers_from_1_to_30(self):
        for good, count in (("7", 7), (" 30 ", 30), (1, 1), (12.0, 12)):
            self.assertEqual(old_date.days_from(good), count, good)
        for bad in ("0", 0, 31, "31", "7.5", 7.5, "", None, "seven", True, -3):
            self.assertIsNone(old_date.days_from(bad), bad)

    def test_until_is_today_plus_the_days_in_india(self):
        self.assertEqual(old_date.until(7), ahead(7))


class PlanTests(TestCase):
    """Built through the normal entry handler, so the flag goes the same path as every other correction."""

    def setUp(self):
        support.make_tracking_form()
        support.make_daily_form()
        make_factsheet_form()
        self.slum = located(make_slum(make_city("Thane")))
        self.api = support.FakeApi({
            paths.program_encounter("trk-1"): support.tracking_entry(),
            paths.program_encounter("day-1"): support.daily_entry(),
            paths.program_encounter("ff-1"): factsheet_entry(),
            paths.subject("hh-1"): support.household("hh-1", "0578"),
        })

    def plan(self, wanted, kind="tracking", uuid="trk-1"):
        return entries.HANDLERS[kind].plan_for(self.slum, {"uuid": uuid, "wanted": wanted}, self.api, {})[1]

    def test_allowing_sets_only_the_flag_even_though_the_form_cache_does_not_know_the_question_yet(self):
        until = ahead(7)
        plan = self.plan({"set": {FLAG: until.isoformat()}})
        self.assertEqual(plan.errors, [])
        self.assertEqual(plan.changes, {FLAG: until.isoformat()})
        self.assertEqual(plan.fields, [{"concept": FLAG, "old": None, "new": until.strftime("%d-%m-%Y"), "action": "set", "automatic": False}])
        self.assertEqual((plan.label, plan.household_uuids, plan.household_numbers), ("Tracking, house 0578", ["hh-1"], ["0578"]))
        self.assertIn("Until {}".format(until.strftime("%d-%m-%Y")), plan.notes[0])
        self.assertEqual(plan.warnings, [])

    def test_the_question_read_only_in_the_cache_is_still_set_by_this_action(self):
        form = AvniForm.objects.get(uuid=old_date.FORMS["tracking"])
        AvniFormQuestion.objects.create(form=form, uuid=old_date.QUESTIONS["tracking"], question_name=old_date.LABEL, concept_name=FLAG,
                                        concept_uuid=old_date.FLAG_UUID, data_type="Date", group_name="Agreement", display_order=99)
        group = form.definition["formElementGroups"][0]
        group["formElements"].append({"uuid": old_date.QUESTIONS["tracking"], "name": old_date.LABEL,
                                      "concept": {"name": FLAG, "uuid": old_date.FLAG_UUID}, "keyValues": [{"key": "editable", "value": False}]})
        form.save()
        self.assertEqual(self.plan({"set": {FLAG: ahead(3).isoformat()}}).changes, {FLAG: ahead(3).isoformat()})

    def test_daily_reporting_and_the_family_factsheet_take_it_too(self):
        for kind, uuid, label in (("daily", "day-1", "Daily reporting, house 0578"), ("factsheet", "ff-1", "Family factsheet, house 0578")):
            plan = self.plan({"set": {FLAG: ahead(5).isoformat()}}, kind, uuid)
            self.assertEqual((plan.errors, plan.changes, plan.label), ([], {FLAG: ahead(5).isoformat()}, label), kind)
        self.assertIn("3-month lock", self.plan({"set": {FLAG: ahead(5).isoformat()}}, "factsheet", "ff-1").notes[0])

    def test_a_day_in_the_past_or_more_than_30_days_ahead_or_not_a_day_is_refused(self):
        self.assertEqual(self.plan({"set": {FLAG: ahead(30).isoformat()}}).errors, [])
        self.assertEqual(self.plan({"set": {FLAG: days.today().isoformat()}}).errors, [])
        for raw in (ahead(-1).isoformat(), ahead(31).isoformat(), "soon", "5"):
            plan = self.plan({"set": {FLAG: raw}})
            self.assertEqual(len(plan.errors), 1, raw)
            self.assertEqual(plan.changes, {}, raw)
        self.assertIn("30 days", self.plan({"set": {FLAG: ahead(31).isoformat()}}).errors[0])
        self.assertIn("has passed", self.plan({"set": {FLAG: ahead(-1).isoformat()}}).errors[0])

    def test_it_is_never_mixed_with_other_corrections(self):
        plan = self.plan({"set": {FLAG: ahead(7).isoformat(), "Construction status": "Under construction"}})
        self.assertEqual(plan.errors, ["Allowing old-date corrections is saved on its own. Save the other corrections separately."])
        plan = self.plan({"set": {FLAG: ahead(7).isoformat()}, "clear": [FLAG]})
        self.assertEqual(len(plan.errors), 1)

    def test_the_same_day_again_changes_nothing_and_a_new_day_replaces_the_old_one(self):
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry(**{FLAG: ahead(7).isoformat()})
        self.assertTrue(self.plan({"set": {FLAG: ahead(7).isoformat()}}).is_empty)
        plan = self.plan({"set": {FLAG: ahead(10).isoformat()}})
        self.assertEqual(plan.fields[0]["old"], ahead(7).strftime("%d-%m-%Y"))

    def test_ending_early_removes_the_flag_and_nothing_else(self):
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry(**{FLAG: ahead(7).isoformat()})
        plan = self.plan({"clear": [FLAG]})
        self.assertEqual((plan.errors, plan.changes), ([], {FLAG: None}))
        self.assertEqual(plan.fields, [{"concept": FLAG, "old": ahead(7).strftime("%d-%m-%Y"), "new": None, "action": "clear", "automatic": False}])
        self.assertIn("apply again", plan.notes[0])
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry()
        self.assertTrue(self.plan({"clear": [FLAG]}).is_empty)

    def test_a_voided_entry_is_refused_as_for_any_correction(self):
        entry = support.tracking_entry()
        entry["Voided"] = True
        self.api.routes[paths.program_encounter("trk-1")] = entry
        self.assertEqual(self.plan({"set": {FLAG: ahead(7).isoformat()}}).errors, ["This tracking entry is voided in AVNI."])


@override_settings(AVNI_SYNC_GROUPS=["Data readers"], AVNI_WRITE_GROUPS=["Data team"], SANITATION_DESK_WRITES_ENABLED=True)
class DeskCase(TestCase):
    def setUp(self):
        support.make_register_form()
        support.make_tracking_form()
        support.make_daily_form()
        make_factsheet_form()
        self.city = make_city("Thane")
        self.slum = located(make_slum(self.city))
        self.other_slum = located(make_slum(make_city("Pune"), name="Elsewhere", code="EL1"))
        when = timezone.now() - timedelta(days=200)
        households = (("hh-1", "0578"), ("hh-2", "0042"), ("hh-3", "12A"), ("hh-4", "0142"), ("hh-5", "0099"), ("hh-6", "99"))
        for uuid, number in households:
            Record.objects.create(provider="avni", kind="subject", external_id=uuid, subject_external_id=uuid,
                                  subject_type="Household", slum=self.slum, city=self.city, household_number=number)
        copy = (("trk-1", "hh-1", "Toilet Material & Construction Tracking"), ("day-1", "hh-1", "Daily Reporting"),
                ("ff-1", "hh-1", "Family factsheet"), ("trk-2", "hh-2", "Toilet Material & Construction Tracking"),
                ("trk-2b", "hh-2", "Toilet Material & Construction Tracking"), ("trk-3", "hh-3", "Toilet Material & Construction Tracking"))
        for uuid, household, kind in copy:
            Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid, subject_external_id=household,
                                  subject_type="Household", encounter_type=kind, slum=self.slum, city=self.city,
                                  record_datetime=when, last_modified_at=when)
        self.api = PutApi({
            paths.program_encounter("trk-1"): support.tracking_entry(),
            paths.program_encounter("day-1"): support.daily_entry(),
            paths.program_encounter("ff-1"): factsheet_entry(),
            paths.program_encounter("trk-3"): support.tracking_entry("trk-3", "hh-3"),
            paths.subject("hh-1"): support.household("hh-1", "0578"),
            paths.subject("hh-3"): support.household("hh-3", "12A"),
        })
        use_client(self.api)
        self.addCleanup(reset_client)
        patcher = mock.patch("sanitation_desk.services.safe_write.refresh_copy")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.writer = self.user("writer", "Sanitation desk editors", "Data team", "ulb:Thane")
        self.reader = self.user("reader", "Data readers", "ulb:Thane")

    def user(self, name, *groups):
        user = User.objects.create_user(name, password="pw")
        for group in groups:
            user.groups.add(Group.objects.get_or_create(name=group)[0])
        return user

    def url(self, name, *args):
        return reverse("sanitation_desk:" + name, args=args)

    def post(self, name, body, *args):
        return self.client.post(self.url(name, *args), json.dumps(body), content_type="application/json", **AJAX)


class OneEntryTests(DeskCase):
    def allow(self, kind="tracking", uuid="trk-1", until=None, reason="Bill came late; phone must correct it."):
        preview = self.post("preview", {"source": kind, "items": [{"uuid": uuid, "wanted": {"set": {FLAG: (until or ahead(7)).isoformat()}}}]},
                            self.slum.id).json()
        return preview, self.post("confirm", {"token": preview["token"], "category": old_date.CATEGORY, "reason": reason}).json()

    def test_allowing_writes_the_day_reads_it_back_and_logs_who_when_why_and_before_after(self):
        self.client.force_login(self.writer)
        preview, result = self.allow()
        self.assertEqual([field["concept"] for field in preview["records"][0]["fields"]], [FLAG])
        self.assertEqual((result["status"], result["records"][0]["status"]), ("done", "verified"))
        method, path, body = self.api.writes[0]
        self.assertEqual((method, body["observations"][FLAG]), ("PUT", ahead(7).isoformat()))
        self.assertEqual(body["observations"]["Phase 1 delivery date (latest)"], "2026-11-09T18:30:00.000Z")       # the rest as it was
        change = ChangeSet.objects.get(pk=result["id"])
        self.assertEqual((change.user, change.reason_category, change.reason, change.source, change.dry_run),
                         (self.writer, "old_date", "Bill came late; phone must correct it.", "tracking", False))
        self.assertEqual(change.get_reason_category_display(), "Allow old-date corrections")
        record = RecordChange.objects.get(change_set=change)
        self.assertNotIn(FLAG, record.before["observations"])
        self.assertEqual(record.after["observations"][FLAG], ahead(7).isoformat())
        field = FieldChange.objects.get(record_change=record)
        self.assertEqual((field.concept_name, field.old_value, field.new_value, field.action), (FLAG, None, ahead(7).strftime("%d-%m-%Y"), "set"))

    def test_daily_and_factsheet_entries_are_allowed_the_same_way(self):
        self.client.force_login(self.writer)
        for kind, uuid in (("daily", "day-1"), ("factsheet", "ff-1")):
            result = self.allow(kind, uuid)[1]
            self.assertEqual(result["records"][0]["status"], "verified", kind)
            self.assertEqual(self.api.routes[paths.program_encounter(uuid)]["observations"][FLAG], ahead(7).isoformat())

    def test_ending_early_removes_the_day_in_avni(self):
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry(**{FLAG: ahead(7).isoformat()})
        self.client.force_login(self.writer)
        preview = self.post("preview", {"source": "tracking", "items": [{"uuid": "trk-1", "wanted": {"clear": [FLAG]}}]}, self.slum.id).json()
        result = self.post("confirm", {"token": preview["token"], "category": "old_date", "reason": "Corrected already, close it."}).json()
        self.assertEqual(result["records"][0]["status"], "verified")
        self.assertNotIn(FLAG, self.api.writes[0][2]["observations"])
        self.assertEqual(FieldChange.objects.get().action, "clear")

    def test_with_writes_off_it_is_a_dry_run_that_is_logged_and_sends_nothing(self):
        self.client.force_login(self.writer)
        with override_settings(SANITATION_DESK_WRITES_ENABLED=False):
            preview, result = self.allow()
        self.assertTrue(preview["dry_run"])
        self.assertEqual((result["records"][0]["status"], self.api.writes), ("dry_run", []))
        self.assertEqual(FieldChange.objects.get().concept_name, FLAG)

    def test_a_reason_is_required(self):
        self.client.force_login(self.writer)
        preview = self.post("preview", {"source": "tracking", "items": [{"uuid": "trk-1", "wanted": {"set": {FLAG: ahead(7).isoformat()}}}]},
                            self.slum.id).json()
        response = self.post("confirm", {"token": preview["token"], "category": "old_date", "reason": "short"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.api.writes, [])

    def test_only_people_who_can_save_corrections_can_allow_it(self):
        self.client.force_login(self.reader)
        response = self.post("preview", {"source": "tracking", "items": [{"uuid": "trk-1", "wanted": {"set": {FLAG: ahead(7).isoformat()}}}]},
                             self.slum.id)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.api.writes, [])

    def test_the_entry_says_whether_corrections_are_allowed_and_until_when(self):
        self.client.force_login(self.reader)
        data = self.client.get(self.url("entry_json", self.slum.id, "tracking", "trk-1"), **AJAX).json()
        self.assertEqual(data["old_date"], {"until": None, "until_shown": "", "active": False, "ended": False})
        self.assertEqual(data["today"], days.today().isoformat())
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry(**{FLAG: ahead(4).isoformat()})
        data = self.client.get(self.url("entry_json", self.slum.id, "tracking", "trk-1"), **AJAX).json()
        self.assertEqual((data["old_date"]["active"], data["old_date"]["until_shown"]), (True, ahead(4).strftime("%d-%m-%Y")))
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry(**{FLAG: ahead(-2).isoformat()})
        data = self.client.get(self.url("entry_json", self.slum.id, "tracking", "trk-1"), **AJAX).json()
        self.assertEqual((data["old_date"]["active"], data["old_date"]["ended"]), (False, True))

    def test_the_page_offers_the_action_only_to_those_who_can_save(self):
        self.client.force_login(self.writer)
        page = self.client.get(self.url("slum", self.slum.id)).content.decode()
        config = json.loads(page.split('id="sd-config" type="application/json">')[1].split("</script>")[0])
        self.assertEqual(config["old_date"], {"flag": FLAG, "kinds": ["tracking", "daily", "factsheet"], "min": 1, "max": 30,
                                              "default": 7, "category": "old_date"})
        self.assertIn(self.url("old_date"), self.client.get(self.url("home")).content.decode())
        self.client.force_login(self.reader)
        self.assertNotIn(self.url("old_date"), self.client.get(self.url("home")).content.decode())


def csv_file(lines, name="flags.csv"):
    upload = io.BytesIO("\n".join(lines).encode("utf-8-sig"))
    upload.name = name
    return upload


def xlsx_file(rows, name="flags.xlsx"):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    buffer.seek(0)
    buffer.name = name
    return buffer


REASON = "Late bill so the field team must correct it."


class ReadUploadTests(SimpleTestCase):
    def test_csv_and_xlsx_are_read_with_flexible_headers(self):
        rows = old_date_upload.read_upload("a.csv", csv_file(["Slum ID,Household Number,Form,Days,Reason", "7,0578,tracking,7," + REASON]).read())
        self.assertEqual(rows, [{"line": 2, "slum": "7", "household": "0578", "form": "tracking", "days": "7", "reason": REASON}])
        rows = old_date_upload.read_upload("a.xlsx", xlsx_file([["slum", "household number", "form", "days", "reason"],
                                                                ["Lokmanya Nagar", 578, "Daily", 7.0, REASON], [None, None, None, None, None]]).read())
        self.assertEqual(rows, [{"line": 2, "slum": "Lokmanya Nagar", "household": "578", "form": "Daily", "days": "7", "reason": REASON}])

    def test_a_file_without_the_columns_or_rows_or_of_another_kind_is_refused_with_a_reason(self):
        with self.assertRaisesRegex(ValueError, "Missing: days, reason"):
            old_date_upload.read_upload("a.csv", csv_file(["slum,household,form", "7,1,daily"]).read())
        with self.assertRaisesRegex(ValueError, "no rows"):
            old_date_upload.read_upload("a.csv", csv_file(["slum,household,form,days,reason"]).read())
        with self.assertRaisesRegex(ValueError, "CSV or XLSX"):
            old_date_upload.read_upload("a.pdf", b"%PDF")
        with self.assertRaisesRegex(ValueError, "could not be read"):
            old_date_upload.read_upload("a.xlsx", b"not a workbook")


class BulkTests(DeskCase):
    def check(self, rows, user=None):
        self.client.force_login(user or self.writer)
        lines = ["slum,household number,form,days,reason"] + [",".join(str(cell) for cell in row) for row in rows]
        return self.client.post(self.url("old_date_check"), {"file": csv_file(lines)}, **AJAX)

    def states(self, rows):
        return [(row["line"], row["state"]) for row in self.check(rows).json()["rows"]]

    def test_every_row_is_previewed_with_what_was_found(self):
        data = self.check([
            [self.slum.id, "578", "tracking", 7, REASON],             # found: whole number, leading zeros ignored
            ["lokmanya  nagar", " 0578 ", "Daily", 10, REASON],       # slum by name, spaces and case ignored
            [self.slum.id, "12a", "tracking", 3, REASON],             # letters: case ignored
            [self.slum.id, "57", "tracking", 7, REASON],              # never a part of a number
            [self.slum.id, "42", "tracking", 7, REASON],              # two tracking entries
            [self.slum.id, "12A", "daily", 7, REASON],                # no daily reporting entry
            [self.slum.id, "578", "tracking", 0, REASON],
            [self.slum.id, "578", "factsheet", 31, REASON],
            [self.slum.id, "578", "factsheet", "7.5", REASON],
            [self.slum.id, "578", "survey", 7, REASON],
            [self.slum.id, "578", "factsheet", 7, "short"],
            [self.other_slum.id, "578", "tracking", 7, REASON],       # a slum of another city
            ["Nowhere", "578", "tracking", 7, REASON],
            [self.slum.id, "99", "tracking", 7, REASON],              # two households hold 0099
            [self.slum.id, "0578", "tracking", 5, REASON],            # the same entry again
            [self.slum.id, "578", "factsheet", 30, REASON],
        ]).json()
        states = [(row["line"], row["state"]) for row in data["rows"]]
        self.assertEqual(states, [(2, "ready"), (3, "ready"), (4, "ready"), (5, "household_not_found"), (6, "several_entries"),
                                  (7, "no_entry"), (8, "invalid_days"), (9, "invalid_days"), (10, "invalid_days"), (11, "invalid_form"),
                                  (12, "invalid_reason"), (13, "slum_not_found"), (14, "slum_not_found"), (15, "household_ambiguous"),
                                  (16, "repeated"), (17, "ready")])
        first = data["rows"][0]
        self.assertEqual((first["entry_uuid"], first["number"], first["form_label"], first["until"], first["slum_name"]),
                         ("trk-1", "0578", "Tracking", ahead(7).isoformat(), "Lokmanya Nagar"))
        self.assertEqual(data["rows"][1]["entry_uuid"], "day-1")
        self.assertIn("2 tracking entries", data["rows"][4]["message"])
        self.assertEqual(data["counts"], {"rows": 16, "ready": 4, "not_ready": 12})
        self.assertEqual(self.api.writes, [])      # a preview writes nothing
        self.assertEqual(self.api.calls, [])       # and reads only the web app's copy

    def test_a_slum_name_held_by_two_slums_asks_for_the_id(self):
        make_slum(self.city, name="Lokmanya Nagar", code="LN2")
        self.assertEqual(self.states([["Lokmanya Nagar", "578", "tracking", 7, REASON]]), [(2, "slum_ambiguous")])

    def test_applying_writes_each_ready_row_as_its_own_logged_change(self):
        rows = self.check([[self.slum.id, "578", "tracking", 7, REASON], [self.slum.id, "578", "daily", 3, REASON + " Daily."],
                           [self.slum.id, "57", "tracking", 7, REASON]]).json()["rows"]
        result = self.post("old_date_apply", {"rows": [row["raw"] for row in rows]}).json()
        self.assertEqual([(row["line"], row["state"]) for row in result["rows"]], [(2, "verified"), (3, "verified"), (4, "household_not_found")])
        self.assertEqual(self.api.routes[paths.program_encounter("trk-1")]["observations"][FLAG], ahead(7).isoformat())
        self.assertEqual(self.api.routes[paths.program_encounter("day-1")]["observations"][FLAG], ahead(3).isoformat())
        self.assertEqual(len(self.api.writes), 2)
        sets = ChangeSet.objects.exclude(status="draft").order_by("id")
        self.assertEqual([(c.source, c.reason, c.reason_category, c.user) for c in sets],
                         [("tracking", REASON, "old_date", self.writer), ("daily", REASON + " Daily.", "old_date", self.writer)])
        self.assertEqual(result["rows"][0]["url"], self.url("change_detail", sets[0].pk))

    def test_a_row_whose_live_check_has_a_warning_or_error_is_not_written(self):
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry(modified=timezone.now().isoformat())
        voided = support.tracking_entry("trk-3", "hh-3")
        voided["Voided"] = True
        self.api.routes[paths.program_encounter("trk-3")] = voided
        rows = self.check([[self.slum.id, "578", "tracking", 7, REASON], [self.slum.id, "12A", "tracking", 7, REASON]]).json()["rows"]
        result = self.post("old_date_apply", {"rows": [row["raw"] for row in rows]}).json()["rows"]
        self.assertEqual([row["state"] for row in result], ["not_applied", "not_applied"])
        self.assertIn("changed in AVNI in the last", result[0]["message"])
        self.assertIn("voided", result[1]["message"])
        self.assertEqual(self.api.writes, [])

    def test_a_day_already_allowed_is_said_and_not_written_again(self):
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry(**{FLAG: ahead(7).isoformat()})
        rows = self.check([[self.slum.id, "578", "tracking", 7, REASON]]).json()["rows"]
        result = self.post("old_date_apply", {"rows": [row["raw"] for row in rows]}).json()["rows"]
        self.assertEqual(result[0]["state"], "unchanged")
        self.assertEqual(self.api.writes, [])

    def test_with_writes_off_the_rows_are_dry_runs(self):
        rows = self.check([[self.slum.id, "578", "tracking", 7, REASON]]).json()["rows"]
        with override_settings(SANITATION_DESK_WRITES_ENABLED=False):
            result = self.post("old_date_apply", {"rows": [row["raw"] for row in rows]}).json()
        self.assertEqual((result["rows"][0]["state"], result["dry_run"], self.api.writes), ("dry_run", True, []))

    def test_only_people_who_can_save_corrections_can_upload_or_apply(self):
        self.assertEqual(self.check([[self.slum.id, "578", "tracking", 7, REASON]], user=self.reader).status_code, 403)
        raw = {"line": 2, "slum": str(self.slum.id), "household": "578", "form": "tracking", "days": "7", "reason": REASON}
        self.assertEqual(self.post("old_date_apply", {"rows": [raw]}).status_code, 403)
        self.assertEqual(self.client.get(self.url("old_date")).status_code, 403)
        self.assertEqual(self.api.writes, [])

    def test_the_apply_request_is_checked_and_kept_small(self):
        self.client.force_login(self.writer)
        raw = {"line": 2, "slum": str(self.slum.id), "household": "578", "form": "tracking", "days": "7", "reason": REASON}
        too_many = [dict(raw, line=index) for index in range(old_date_upload.APPLY_BATCH + 1)]
        self.assertEqual(self.post("old_date_apply", {"rows": too_many}).status_code, 400)
        for bad in ({"rows": "x"}, {"rows": [{"line": 2}]}, {"rows": [dict(raw, days=["7"])]}, {}):
            self.assertEqual(self.post("old_date_apply", bad).status_code, 400, bad)
        self.assertEqual(self.api.writes, [])

    def test_the_upload_page_opens_for_people_who_can_save(self):
        self.client.force_login(self.writer)
        html = self.client.get(self.url("old_date")).content.decode()
        self.assertIn('id="sd-olddate-page"', html)
        self.assertIn("slum, household number, form, days, reason", html)


class AcceptedValuesTests(DeskCase):
    """"Old-date accepted values" is written only by the phone: the desk never sets or clears it, and carries it through."""

    ACCEPTED = '{"Phase 1 delivery date (latest)":"2026-06-10"}'

    def setUp(self):
        super().setUp()
        form = AvniForm.objects.get(uuid=old_date.FORMS["tracking"])
        AvniFormQuestion.objects.create(form=form, uuid="8c5791e4-8512-4de8-a890-ebb522b8ae23", question_name="Old dates accepted",
                                        concept_name=old_date.ACCEPTED, concept_uuid=old_date.ACCEPTED_UUID, data_type="Text",
                                        group_name="Agreement", display_order=98)      # the cache does not even say read-only
        self.api.routes[paths.program_encounter("trk-1")] = support.tracking_entry(**{FLAG: ahead(3).isoformat(), old_date.ACCEPTED: self.ACCEPTED})
        self.client.force_login(self.writer)

    def preview(self, wanted):
        return self.post("preview", {"source": "tracking", "items": [{"uuid": "trk-1", "wanted": wanted}]}, self.slum.id).json()

    def test_it_cannot_be_set_or_cleared_on_the_desk(self):
        for wanted in ({"set": {old_date.ACCEPTED: "{}"}}, {"clear": [old_date.ACCEPTED]}):
            record = self.preview(wanted)["records"][0]
            self.assertEqual(record["errors"], [old_date.ACCEPTED + " cannot be changed on the desk."], wanted)
        households = self.client.get(self.url("households_json", self.slum.id), **AJAX).json()
        editable = {row["name"]: row["editable"] for row in households["forms"]["tracking"]["questions"]}
        self.assertFalse(editable[old_date.ACCEPTED])

    def test_ending_early_and_other_corrections_carry_it_through_unchanged(self):
        preview = self.preview({"clear": [FLAG]})
        self.post("confirm", {"token": preview["token"], "category": "old_date", "reason": "Corrected already, close it."})
        preview = self.preview({"set": {"Comments - Page 5 (Construction)": "Bill checked."}})
        acknowledged = [warning["key"] for warning in preview["records"][0]["warnings"]]       # the first save was just now
        self.post("confirm", {"token": preview["token"], "category": "other", "reason": "Vendor bill checked.", "acknowledged": acknowledged})
        self.assertEqual([body["observations"][old_date.ACCEPTED] for method, path, body in self.api.writes], [self.ACCEPTED, self.ACCEPTED])
        self.assertEqual(FieldChange.objects.filter(concept_name=old_date.ACCEPTED).count(), 0)
