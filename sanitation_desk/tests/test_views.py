"""The desk's pages and JSON endpoints: who gets in, and one change from preview to the log."""

import datetime
import io
import json
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from avni import paths
from avni.client import reset_client, use_client
from avni.tests.support import located, make_city, make_slum
from sanitation_desk import views
from sanitation_desk.models import ChangeSet, HouseholdNote, SlumSync
from sanitation_desk.services import live, register
from sanitation_desk.tests import support
from sanitation_desk.tests.test_safe_write import LiveApi
from survey.models import Record

AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}


@override_settings(AVNI_SYNC_GROUPS=["Data readers"], AVNI_WRITE_GROUPS=["Data team"], SANITATION_DESK_WRITES_ENABLED=True)
class ViewCase(TestCase):
    def setUp(self):
        support.make_register_form()
        self.city = make_city("Thane")
        self.slum = located(make_slum(self.city))
        self.other_slum = located(make_slum(make_city("Pune"), name="Elsewhere", code="EL1"))
        for uuid, number in (("hh-1", "0578"), ("hh-3", "0583")):
            Record.objects.create(provider="avni", kind="subject", external_id=uuid, subject_external_id=uuid,
                                  subject_type="Household", slum=self.slum, city=self.city, household_number=number)
        routes = {paths.subject("ch-1"): support.challan(households=("hh-1",))}
        routes[paths.subjects(register.SUBJECT_TYPE, live.EVERYTHING, support.LOCATION, size=live.PAGE_SIZE)] = \
            support.page([support.challan(households=("hh-1",))])
        for uuid, number in (("hh-1", "0578"), ("hh-3", "0583")):
            routes.update(support.household_routes(uuid, number))
        self.api = LiveApi(routes)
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

    def login(self, user):
        self.client.force_login(user)

    def url(self, name, *args):
        return reverse("sanitation_desk:" + name, args=args)

    def post(self, name, body, *args, client=None):
        return (client or self.client).post(self.url(name, *args), json.dumps(body), content_type="application/json", **AJAX)


class AccessTests(ViewCase):
    def test_anonymous_visitors_are_sent_to_login(self):
        for url in (self.url("home"), self.url("slum", self.slum.id), self.url("changes")):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertIn("/accounts/login/", response["Location"])

    def test_a_user_outside_the_data_groups_is_refused(self):
        self.login(self.user("field", "ulb:Thane"))
        self.assertEqual(self.client.get(self.url("home")).status_code, 403)

    def test_a_reader_reads_but_cannot_preview_or_confirm(self):
        self.login(self.reader)
        self.assertEqual(self.client.get(self.url("home")).status_code, 200)
        self.assertEqual(self.client.get(self.url("slum", self.slum.id)).status_code, 200)
        self.assertEqual(self.client.get(self.url("challans_json", self.slum.id), **AJAX).status_code, 200)
        self.assertEqual(self.post("preview", {"items": []}, self.slum.id).status_code, 403)
        self.assertEqual(self.post("confirm", {"token": "x"}).status_code, 403)

    def test_a_slum_of_another_city_is_refused(self):
        self.login(self.writer)
        self.assertEqual(self.client.get(self.url("slum", self.other_slum.id)).status_code, 403)
        self.assertEqual(self.client.get(self.url("challans_json", self.other_slum.id), **AJAX).status_code, 403)

    def test_a_post_without_the_csrf_token_is_refused(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.writer)
        response = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id, client=strict)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ChangeSet.objects.count(), 0)

    def test_pages_carry_the_script_nonce_and_no_inline_handlers(self):
        self.login(self.writer)
        for url in (self.url("home"), self.url("slum", self.slum.id), self.url("changes"), self.url("rules")):
            html = self.client.get(url).content.decode()
            self.assertNotRegex(html, r"\son(click|change|submit|input)=")
            self.assertNotRegex(html, r"<script(?![^>]*\b(nonce|src|type=\"application/json\")=?)[^>]*>")


class ChallanFlowTests(ViewCase):
    def copy_of_the_challan(self):
        from survey.models import Answer, Concept
        record = Record.objects.create(provider="avni", kind="subject", external_id="ch-1", subject_external_id="ch-1",
                                       subject_type=register.SUBJECT_TYPE, slum=self.slum, city=self.city, household_number="0366",
                                       record_datetime=timezone.now(), last_modified_at=timezone.now())
        for question, text in (("First name", "0366"), ("Material phase", "Phase 1"), ("Households served", "hh-1")):
            concept, _ = Concept.objects.get_or_create(key=question.lower().replace(" ", "-"), defaults={"name": question})
            Answer.objects.create(record=record, question=concept, value_text=text)

    def test_the_challan_list_comes_from_our_copy_and_asks_avni_nothing(self):
        self.copy_of_the_challan()
        self.login(self.reader)
        data = self.client.get(self.url("challans_json", self.slum.id), **AJAX).json()
        self.assertEqual([(row["number"], row["households"][0]["number"]) for row in data["rows"]], [("0366", "0578")])
        self.assertIn("missing", data)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(data["sync"]["slum"], "")       # this slum has not been synced from the desk yet

    def test_syncing_a_slum_runs_one_step_at_a_time_and_is_recorded(self):
        self.login(self.reader)
        done, step = [], ""
        with mock.patch("sanitation_desk.views.copy_sync.run_step", return_value={"read": 3, "failed": 0}) as run_step:
            while True:
                answer = self.post("sync", {"step": step}, self.slum.id).json()
                done.append(answer["done"])
                step = answer["next"]
                if not step:
                    break
        self.assertEqual(done, ["challans", "households", "tracking", "daily", "factsheet"])
        self.assertEqual(run_step.call_args[0][:3], ("factsheet", self.slum, [support.LOCATION]))
        row = SlumSync.objects.get()
        self.assertEqual((row.slum_id, row.user), (self.slum.id, self.reader))
        data = self.client.get(self.url("challans_json", self.slum.id), **AJAX).json()
        self.assertIn("reader", data["sync"]["slum"])
        self.assertEqual(data["copy_synced"], data["sync"]["slum"].split(" by ")[0])

    def test_a_slum_of_another_city_cannot_be_synced(self):
        self.login(self.writer)
        with mock.patch("sanitation_desk.views.copy_sync.run_step") as run_step:
            self.assertEqual(self.post("sync", {"step": ""}, self.other_slum.id).status_code, 403)
        run_step.assert_not_called()

    def test_get_latest_reads_one_challan_and_updates_the_list(self):
        self.login(self.reader)
        self.assertEqual(self.client.get(self.url("challans_json", self.slum.id), **AJAX).json()["rows"], [])
        self.assertTrue(self.post("latest", {}, self.slum.id, "challan", "ch-1").json()["read_at"])
        self.assertEqual([row["number"] for row in self.client.get(self.url("challans_json", self.slum.id), **AJAX).json()["rows"]], ["0366"])

    def test_get_latest_refuses_a_challan_of_another_slum(self):
        self.api.routes[paths.subject("ch-1")] = support.challan(location="loc-elsewhere")
        self.login(self.reader)
        self.assertEqual(self.post("latest", {}, self.slum.id, "challan", "ch-1").status_code, 403)

    def test_one_challan_with_the_households_that_could_join_it(self):
        self.login(self.reader)
        data = self.client.get(self.url("challan_json", self.slum.id, "ch-1"), **AJAX).json()
        self.assertEqual(data["challan"]["number"], "0366")
        self.assertEqual([row["number"] for row in data["candidates"]["attention"]], ["0583"])

    def test_a_household_the_copy_does_not_hold_yet_is_named_from_avni(self):
        self.api.routes[paths.subject("ch-1")]["observations"]["Households served"] = ["hh-1", "hh-new"]
        listing = paths.subjects(register.SUBJECT_TYPE, live.EVERYTHING, support.LOCATION, size=live.PAGE_SIZE)
        self.api.routes[listing] = support.page([support.challan(households=("hh-1", "hh-new"))])
        self.api.routes.update(support.household_routes("hh-new", "0999"))
        self.login(self.reader)
        data = self.client.get(self.url("challan_json", self.slum.id, "ch-1"), **AJAX).json()
        self.assertEqual(data["challan"]["households"][1], {"uuid": "hh-new", "number": "0999", "known": True})

    def test_pasted_numbers_are_resolved(self):
        self.login(self.reader)
        data = self.post("resolve_json", {"text": "583 999"}, self.slum.id).json()
        self.assertEqual(([row["uuid"] for row in data["found"]], data["missing"]), (["hh-3"], ["999"]))

    def test_preview_then_confirm_saves_and_logs_the_change(self):
        self.login(self.writer)
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        self.assertTrue(preview["token"])
        self.assertEqual(preview["records"][0]["fields"][0]["new"], {"uuid": "hh-3", "number": "0583"})
        result = self.post("confirm", {"token": preview["token"], "acknowledged": [], "category": "missed_household",
                                       "reason": "Photo shows two more houses.", "note": "From the photo."}).json()
        self.assertEqual((result["status"], result["records"][0]["status"]), ("done", "verified"))
        self.assertEqual(self.api.writes[0][2]["observations"], {"Households served": ["hh-1", "hh-3"]})
        self.assertEqual(HouseholdNote.objects.get().household_number, "0583")

        log = self.client.get(self.url("changes") + "?slum={}".format(self.slum.id)).content.decode()
        self.assertIn("Photo shows two more houses.", log)
        detail = self.client.get(self.url("change_detail", result["id"])).content.decode()
        self.assertIn("0583", detail)
        self.assertIn("Saved and checked", detail)

    def test_a_refused_confirm_says_why_and_writes_nothing(self):
        self.login(self.writer)
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        response = self.post("confirm", {"token": preview["token"], "category": "other", "reason": "short"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("at least 10 characters", response.json()["error"])
        self.assertEqual(self.api.writes, [])

    def test_a_change_of_another_city_is_not_shown(self):
        self.login(self.writer)
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        result = self.post("confirm", {"token": preview["token"], "category": "other", "reason": "A long enough reason."}).json()
        self.login(self.user("pune", "Data team", "ulb:Pune"))
        self.assertEqual(self.client.get(self.url("change_detail", result["id"])).status_code, 403)
        self.assertNotIn("A long enough reason.", self.client.get(self.url("changes")).content.decode())

    @override_settings(SANITATION_DESK_CALLS_PER_MINUTE=0)
    def test_a_spent_call_budget_is_reported_as_busy(self):
        self.login(self.reader)
        response = self.client.get(self.url("challan_json", self.slum.id, "ch-1"), **AJAX)
        self.assertEqual(response.status_code, 429)
        self.assertIn("busy", response.json()["error"])


class ListDetailTests(ViewCase):
    def test_the_change_log_house_filter_matches_whole_numbers(self):
        from sanitation_desk.models import RecordChange
        for numbers in ("0042", "142, 420", "7, 42"):
            change_set = ChangeSet.objects.create(user=self.writer, slum=self.slum, city=self.city, source="challan", status="done",
                                                  reason="A long enough reason.", reason_category="other", token="t" + numbers)
            RecordChange.objects.create(change_set=change_set, kind="subject", record_uuid="r", form_uuid="f", label=numbers,
                                        slum=self.slum, household_numbers=numbers)
        self.login(self.writer)
        page = self.client.get(self.url("changes") + "?house=42").content.decode()
        self.assertIn("t0042", "".join("t" + n for n in ("0042",)))        # sanity
        listed = ChangeSet.objects.filter(pk__in=[int(i) for i in __import__("re").findall(r'/sanitation-desk/changes/(\d+)/', page)])
        self.assertEqual(sorted(listed.values_list("token", flat=True)), ["t0042", "t7, 42"])

    def test_notes_list_open_ones_first_and_say_how_many_are_open(self):
        from sanitation_desk.models import HouseholdNote
        HouseholdNote.objects.create(slum=self.slum, household_uuid="hh-1", household_number="0578", author=self.reader, text="old", status="done")
        HouseholdNote.objects.create(slum=self.slum, household_uuid="hh-1", household_number="0578", author=self.reader, text="new")
        self.login(self.reader)
        data = self.client.get(self.url("notes_json", self.slum.id), **AJAX).json()
        self.assertEqual(([n["text"] for n in data["notes"]], data["open"]), (["new", "old"], 1))

    def test_times_are_shown_day_month_year(self):
        from sanitation_desk import views
        self.assertRegex(views.stamp(timezone.now()), r"^\d\d-\d\d-\d{4} \d\d:\d\d$")

    def test_a_save_that_must_be_reviewed_again_says_so(self):
        self.login(self.writer)
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        ChangeSet.objects.filter(token=preview["token"]).update(created_on=timezone.now() - timezone.timedelta(hours=1))
        answer = self.post("confirm", {"token": preview["token"], "category": "other", "reason": "A long enough reason."})
        self.assertEqual((answer.status_code, answer.json()["redo"]), (400, True))
        fresh = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        answer = self.post("confirm", {"token": fresh["token"], "category": "other", "reason": "short"})
        self.assertEqual((answer.status_code, answer.json().get("redo")), (400, False))


class NoteTests(ViewCase):
    def test_a_note_is_written_listed_and_closed(self):
        self.login(self.reader)
        added = self.post("note_add", {"household_uuid": "hh-3", "household_number": "0583", "text": "Check the photo."},
                          self.slum.id)
        self.assertEqual(added.status_code, 200)
        notes = self.client.get(self.url("notes_json", self.slum.id) + "?household=hh-3", **AJAX).json()["notes"]
        self.assertEqual([(n["text"], n["author"], n["status"]) for n in notes], [("Check the photo.", "reader", "open")])
        self.assertEqual(self.post("note_done", {}, notes[0]["id"]).status_code, 200)
        self.assertEqual(HouseholdNote.objects.get().status, "done")

    def test_an_empty_note_is_refused(self):
        self.login(self.reader)
        self.assertEqual(self.post("note_add", {"household_uuid": "hh-3", "text": "  "}, self.slum.id).status_code, 400)


class ReviewFindingViewTests(ViewCase):
    def test_a_malformed_request_is_refused_not_crashed(self):
        self.login(self.writer)
        for wanted in ({"add": "hh-3"}, {"materials": [{"a": 1}]}, {"add": ["hh-3?x=1"]}, {"number": ["0367"]}):
            response = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": wanted}]}, self.slum.id)
            self.assertEqual(response.status_code, 400, wanted)
        self.assertEqual(self.post("preview", {"items": [{"uuid": "ch-1?x", "wanted": {}}]}, self.slum.id).status_code, 400)

    def test_the_result_names_each_record_by_its_uuid(self):
        self.login(self.writer)
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        result = self.post("confirm", {"token": preview["token"], "category": "other", "reason": "A long enough reason."}).json()
        self.assertEqual(result["records"][0]["record_uuid"], "ch-1")

    def test_a_note_whose_slum_is_gone_does_not_break_the_home_page(self):
        HouseholdNote.objects.create(household_uuid="hh-9", household_number="0999", author=self.reader, text="Orphan")
        self.login(self.user("root2"))
        from django.contrib.auth.models import User as U
        U.objects.filter(username="root2").update(is_superuser=True)
        self.assertEqual(self.client.get(self.url("home")).status_code, 200)

    def test_the_csv_cannot_start_a_cell_with_a_formula(self):
        self.login(self.writer)
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id).json()
        self.post("confirm", {"token": preview["token"], "category": "other", "reason": "=HYPERLINK(\"http://x\")"})
        text = self.client.get(self.url("changes") + "?format=csv").content.decode()
        self.assertIn("'=HYPERLINK", text)

    def log_file(self, **query):
        response = self.client.get(self.url("changes"), dict(query, format="xlsx"))
        self.assertIn("spreadsheetml", response["Content-Type"])
        book = load_workbook(io.BytesIO(response.content))
        return ([list(row) for row in book.worksheets[0].iter_rows(min_row=2, values_only=True)],
                dict(row for row in book["Filters used"].iter_rows(min_row=2, values_only=True)))

    def test_the_excel_of_the_log_holds_every_page_and_follows_the_filters(self):
        self.login(self.writer)
        for number in range(views.PAGE_SIZE + 2):
            ChangeSet.objects.create(token="done-{}".format(number), user=self.writer, slum=self.slum, status="done", reason="=1+1", reason_category="other")
        ChangeSet.objects.create(token="failed", user=self.writer, slum=self.slum, status="failed", reason="Broken", reason_category="other")
        ChangeSet.objects.create(token="draft", user=self.writer, slum=self.slum, status="draft", reason="Never saved", reason_category="other")
        rows, used = self.log_file()
        self.assertEqual((len(rows), used["Rows"], used["Slum"]), (views.PAGE_SIZE + 3, views.PAGE_SIZE + 3, "All slums"))
        self.assertEqual(rows[1][7], "'=1+1")
        rows, used = self.log_file(status="failed", slum=self.slum.id, page=2)
        self.assertEqual([row[7] for row in rows], ["Broken"])
        self.assertEqual((used["Slum"], used["Result"]), (self.slum.name, dict(ChangeSet._meta.get_field("status").choices)["failed"]))
        self.assertEqual(self.log_file(cycle="custom", to="2020-01-01")[0], [])
        self.assertContains(self.client.get(self.url("changes") + "?status=failed"), "?status=failed&amp;format=xlsx")

    def test_the_excel_of_the_log_keeps_to_the_users_cities(self):
        other = self.other_slum
        ChangeSet.objects.create(user=self.writer, slum=other, status="done", reason="Not yours", reason_category="other")
        self.login(self.reader)
        rows, used = self.log_file(slum=other.id)
        self.assertEqual((rows, used["Slum"]), ([], str(other.id)), "the name of a slum outside the user's cities is not told")
        self.client.logout()
        self.assertEqual(self.client.get(self.url("changes") + "?format=xlsx").status_code, 302)

    def test_every_desk_page_can_search_slums(self):
        self.login(self.writer)
        self.assertIn("Lokmanya Nagar", self.client.get(self.url("rules")).content.decode())

    def test_a_lost_connection_to_avni_is_said_plainly_not_as_a_server_error(self):
        import requests

        def unreachable(path, timeout=None):
            raise requests.exceptions.ConnectionError("Temporary failure in name resolution")

        self.api.get_json = unreachable
        self.login(self.writer)
        response = self.client.get(self.url("challan_json", self.slum.id, "ch-1"), **AJAX)
        self.assertEqual(response.status_code, 502)
        self.assertIn("could not be reached", response.json()["error"])
        response = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(ChangeSet.objects.count(), 0)


class TrackingViewTests(ViewCase):
    def setUp(self):
        super().setUp()
        from sanitation_desk.tests.test_safe_write import PutApi
        support.make_tracking_form()
        entry = Record.objects.create(provider="avni", kind="program_encounter", external_id="trk-1", subject_external_id="hh-1",
                                      subject_type="Household", encounter_type=register.TRACKING, slum=self.slum, city=self.city,
                                      record_datetime=timezone.now(), last_modified_at=timezone.now())
        self.api = PutApi({paths.program_encounter("trk-1"): support.tracking_entry(),
                           paths.subject("hh-1"): support.household("hh-1", "0578")})
        use_client(self.api)
        self.entry = entry

    def test_the_households_tab_lists_each_household_with_its_entry_and_the_forms_questions(self):
        HouseholdNote.objects.create(slum=self.slum, household_uuid="hh-1", household_number="0578", author=self.reader, text="Check")
        self.login(self.reader)
        data = self.client.get(self.url("households_json", self.slum.id), **AJAX).json()
        first = data["rows"][0]
        self.assertEqual((first["number"], first["entry"], first["notes"]), ("0578", "trk-1", 1))
        self.assertEqual([row["number"] for row in data["rows"]], ["0578", "0583"])
        editable = {row["name"]: row["editable"] for row in data["questions"]}
        self.assertTrue(editable["Phase 1 delivery date (latest)"])
        self.assertFalse(editable["Saved dates (locked) - Phase 1"] or editable["Photo of Agreement - Front"])

    def test_one_entry_is_read_live_with_days_ready_for_the_editor(self):
        self.login(self.reader)
        data = self.client.get(self.url("entry_json", self.slum.id, "tracking", "trk-1"), **AJAX).json()
        self.assertEqual(data["household"], {"uuid": "hh-1", "number": "0578"})
        self.assertEqual(data["values"]["Phase 1 delivery date (latest)"], {"value": "2026-11-10", "shown": "10-11-2026"})
        self.assertEqual(data["values"]["Number of bricks given"]["value"], 180)
        self.assertEqual(data["hidden"], [])       # the test form's rules state no visibility condition
        self.assertEqual(data["values"]["Photo of Agreement - Front"], {"value": True, "shown": "on record"})

    def test_an_entry_of_another_slum_cannot_be_read(self):
        self.api.routes[paths.subject("hh-1")] = support.household("hh-1", "0578", location="loc-elsewhere")
        self.login(self.reader)
        self.assertEqual(self.client.get(self.url("entry_json", self.slum.id, "tracking", "trk-1"), **AJAX).status_code, 403)

    def test_several_entries_are_corrected_in_one_reviewed_save(self):
        self.login(self.writer)
        body = {"source": "tracking", "items": [{"uuid": "trk-1", "wanted": {"set": {"Number of bricks given": 180,
                "Comments - Page 5 (Construction)": "Bill checked."}, "clear": []}}]}
        preview = self.post("preview", body, self.slum.id).json()
        self.assertEqual([field["concept"] for field in preview["records"][0]["fields"]], ["Comments - Page 5 (Construction)"])
        result = self.post("confirm", {"token": preview["token"], "category": "other", "reason": "Vendor bill checked."}).json()
        self.assertEqual((result["status"], result["records"][0]["status"], result["source"]), ("done", "verified", "Tracking editor"))
        self.assertEqual(self.api.writes[0][0], "PUT")

    def test_a_tracking_request_in_the_wrong_shape_is_refused(self):
        self.login(self.writer)
        for wanted in ({"set": ["x"]}, {"set": {"A": {"b": 1}}}, {"clear": "A"}, {"add": ["hh-1"]}):
            body = {"source": "tracking", "items": [{"uuid": "trk-1", "wanted": wanted}]}
            self.assertEqual(self.post("preview", body, self.slum.id).status_code, 400, wanted)
        self.assertEqual(self.post("preview", {"source": "other", "items": []}, self.slum.id).status_code, 400)

    def test_the_breadcrumb_leads_back_through_the_avni_sync_console(self):
        self.login(self.writer)
        console = 'href="{}"'.format(reverse("avni_console:index"))
        desk = 'href="{}"'.format(self.url("home"))
        home = self.client.get(self.url("home")).content.decode()
        self.assertIn(console, home)
        self.assertIn('<span class="crumb-current">Sanitation desk</span>', home)
        self.assertIn('<span class="page-head-title">Sanitation desk</span>', home)
        self.assertIn("<span>Tools</span>", home)
        for url, current in ((self.url("slum", self.slum.id), "Lokmanya Nagar"), (self.url("changes"), "Change log"),
                             (self.url("rules"), "Form rules")):
            html = self.client.get(url).content.decode()
            self.assertIn(console, html)
            self.assertIn(desk, html)
            self.assertIn('<span class="crumb-current">{}</span>'.format(current), html)
            self.assertIn('<span class="page-head-title">{}</span>'.format(current), html)


class DailyAndFactsheetViewTests(ViewCase):
    def setUp(self):
        super().setUp()
        from sanitation_desk.tests.test_safe_write import PutApi
        support.make_tracking_form()
        support.make_daily_form()
        when = timezone.now()
        for uuid, kind in (("trk-1", register.TRACKING), ("day-1", "Daily Reporting")):
            household = "hh-1" if kind == register.TRACKING else "hh-3"
            Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid, subject_external_id=household,
                                  subject_type="Household", encounter_type=kind, slum=self.slum, city=self.city,
                                  record_datetime=when, last_modified_at=when)
        self.api = PutApi({paths.program_encounter("day-1"): support.daily_entry(household="hh-3"),
                           paths.subject("hh-3"): support.household("hh-3", "0583")})
        use_client(self.api)

    def test_each_household_lists_the_forms_it_has_and_the_page_gets_every_forms_questions(self):
        self.login(self.reader)
        data = self.client.get(self.url("households_json", self.slum.id), **AJAX).json()
        forms = {row["number"]: row["forms"] for row in data["rows"]}
        self.assertEqual(forms, {"0578": {"tracking": "trk-1"}, "0583": {"daily": "day-1"}})
        self.assertEqual(data["order"], ["tracking", "daily"])
        self.assertEqual(data["forms"]["daily"]["label"], "Daily reporting")
        self.assertEqual(data["forms"]["daily"]["phases"][0]["materials"][0]["date"], "Date on which bricks are given")
        self.assertEqual(data["forms"]["tracking"]["phases"], [])

    def test_a_daily_entry_is_read_and_corrected_like_any_other(self):
        self.login(self.writer)
        data = self.client.get(self.url("entry_json", self.slum.id, "daily", "day-1"), **AJAX).json()
        self.assertEqual((data["kind"], data["values"]["Date on which bricks are given"]["value"]), ("daily", "2026-07-10"))
        body = {"source": "daily", "items": [{"uuid": "day-1", "seen": data["modified"],
                                              "wanted": {"set": {"Date on which bricks are given": "2026-07-12"}, "clear": []}}]}
        preview = self.post("preview", body, self.slum.id).json()
        result = self.post("confirm", {"token": preview["token"], "category": "wrong_date", "reason": "Challan shows the 12th."}).json()
        self.assertEqual((result["records"][0]["status"], result["source"]), ("verified", "Daily reporting editor"))
        self.assertEqual(self.api.writes[0][2]["observations"]["Saved dates (locked)"], '{"bricks":"2026-07-12"}')

    def test_an_entry_asked_for_as_the_wrong_form_or_an_unknown_one_is_refused(self):
        self.login(self.reader)
        self.assertEqual(self.client.get(self.url("entry_json", self.slum.id, "tracking", "day-1"), **AJAX).status_code, 403)
        self.assertEqual(self.client.get(self.url("entry_json", self.slum.id, "nonsense", "day-1"), **AJAX).status_code, 404)


class UndoAndVoidViewTests(ViewCase):
    def save(self, wanted):
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": wanted}]}, self.slum.id).json()
        ticks = [w["key"] for record in preview["records"] for w in record["warnings"]]
        return self.post("confirm", {"token": preview["token"], "acknowledged": ticks, "category": "other",
                                     "reason": "A long enough reason."}).json()

    def test_undo_gives_a_review_of_the_opposite_change(self):
        self.login(self.writer)
        result = self.save({"add": ["hh-3"]})
        data = self.post("revert", {}, result["records"][0]["id"]).json()
        self.assertEqual((data["source"], data["undo_of"], bool(data["token"])), ("challan", result["id"], True))
        self.assertEqual([(f["action"], f["old"]["number"]) for f in data["records"][0]["fields"]], [("remove", "0583")])
        self.assertEqual(len(self.api.writes), 1)       # the review itself writes nothing

    def test_a_reader_cannot_undo_and_another_citys_change_cannot_be_undone(self):
        self.login(self.writer)
        record_id = self.save({"add": ["hh-3"]})["records"][0]["id"]
        self.login(self.reader)
        self.assertEqual(self.post("revert", {}, record_id).status_code, 403)
        self.login(self.user("pune", "Sanitation desk editors", "ulb:Pune"))      # may save, but not in Thane
        self.assertEqual(self.post("revert", {}, record_id).status_code, 403)

    def test_void_is_asked_for_with_a_plain_true_and_nothing_else(self):
        self.login(self.writer)
        preview = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"void": True}}]}, self.slum.id).json()
        self.assertEqual(preview["records"][0]["warnings"][0]["code"], "V1")
        self.assertEqual(self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"void": "yes"}}]}, self.slum.id).status_code, 400)

    def test_the_dry_run_notice_follows_the_one_switch_for_everyone(self):
        for user in (self.writer, self.reader):
            self.login(user)
            with override_settings(SANITATION_DESK_WRITES_ENABLED=False):
                self.assertIn("Dry run on this server", self.client.get(self.url("home")).content.decode())
            self.assertNotIn("Dry run on this server", self.client.get(self.url("home")).content.decode())

    def test_the_console_write_group_alone_cannot_save_from_the_desk(self):
        self.login(self.user("console", "Data team", "ulb:Thane"))
        answer = self.post("preview", {"items": [{"uuid": "ch-1", "wanted": {"add": ["hh-3"]}}]}, self.slum.id)
        self.assertEqual(answer.status_code, 403)
        self.assertIn("Sanitation desk editors", answer.json()["error"])


class DataEdgeViewTests(ViewCase):
    def test_an_impossible_date_in_the_change_log_filter_is_said_not_crashed(self):       # finding 16
        self.login(self.writer)
        page = self.client.get(self.url("changes") + "?from=2026-02-30")
        self.assertEqual(page.status_code, 200)
        self.assertIn("is not a date", page.content.decode())

    def test_the_change_log_by_cycle_and_by_old_links(self):
        for token, day in (("early", 2), ("late", 9)):
            row = ChangeSet.objects.create(user=self.writer, slum=self.slum, city=self.city, source="challan", status="done",
                                           reason="A long enough reason.", reason_category="other", token=token)
            ChangeSet.objects.filter(pk=row.pk).update(confirmed_on=timezone.make_aware(datetime.datetime(2026, 12, day, 12)))
        self.login(self.writer)

        def listed(query):
            page = self.client.get(self.url("changes") + query)
            return [ChangeSet.objects.get(pk=row["id"]).token for row in page.context["rows"]]
        self.assertEqual(sorted(listed("")), ["early", "late"])
        self.assertEqual(listed("?cycle=2026-12-06"), ["late"])
        self.assertEqual(listed("?cycle=custom&to=2026-12-05"), ["early"])
        self.assertEqual(listed("?from=2026-12-03"), ["late"], "links saved before the cycles")
        self.assertContains(self.client.get(self.url("changes") + "?cycle=2026-12-06"), "?cycle=2026-12-06&amp;format=csv")

    def test_the_slum_is_marked_synced_only_after_every_step_in_order(self):               # finding 12
        from sanitation_desk.models import SlumSync
        self.login(self.reader)
        with mock.patch("sanitation_desk.views.copy_sync.run_step", return_value={"read": 0, "failed": 0, "failed_records": []}):
            self.assertEqual(self.post("sync", {"step": "factsheet"}, self.slum.id).status_code, 400)
        self.assertFalse(SlumSync.objects.exists())

    def test_a_household_on_a_challan_that_is_voided_or_of_another_slum_is_not_shown_as_known(self):  # finding 4
        self.api.routes[paths.subject("ch-1")]["observations"]["Households served"] = ["hh-1", "hh-gone"]
        self.api.routes.update(support.household_routes("hh-gone", "0578"))
        self.api.routes[paths.subject("hh-gone")]["Voided"] = True
        self.login(self.reader)
        data = self.client.get(self.url("challan_json", self.slum.id, "ch-1"), **AJAX).json()
        gone = data["challan"]["households"][1]
        self.assertEqual((gone["known"], gone["reason"]), (False, "voided in AVNI"))

    def test_suggestions_with_the_date_cleared_wait_for_a_date(self):                     # finding 22
        self.login(self.reader)
        data = self.client.get(self.url("candidates_json", self.slum.id, "ch-1") + "?phase=Phase%201&date=", **AJAX).json()
        self.assertFalse(data["ready"])

    def test_a_missing_form_cache_says_what_to_do(self):                                   # finding 23
        from avni.models import AvniForm
        AvniForm.objects.filter(uuid=register.FORM_UUID).delete()
        self.login(self.reader)
        page = self.client.get(self.url("slum", self.slum.id))
        self.assertEqual(page.status_code, 200)
        self.assertIn("form cache refresh", page.content.decode())

    def test_a_challan_moved_to_another_slum_says_so_and_leaves_this_list(self):          # finding 21
        Record.objects.create(provider="avni", kind="subject", external_id="ch-1", subject_external_id="ch-1",
                              subject_type=register.SUBJECT_TYPE, slum=self.slum, city=self.city)
        self.api.routes[paths.subject("ch-1")]["Location ID"] = "loc-elsewhere"
        self.login(self.reader)
        answer = self.post("latest", {}, self.slum.id, "challan", "ch-1")
        self.assertEqual(answer.status_code, 409)
        self.assertIn("another slum", answer.json()["error"])
