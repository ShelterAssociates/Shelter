"""Moving Volunteer Encounters between registrations, against a fake AVNI."""

import csv
import json
import shutil
import tempfile
from urllib.parse import parse_qs

from django.contrib.auth.models import Group, User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from avni.client import AvniError, reset_client, use_client
from avni.models import AvniForm, AvniFormMapping, AvniFormQuestion
from avni.tests.support import FakeApi, FakeResponse, page
from avni_console.services import encounter_move
from notification.models import EmailContact, EmailPurpose, EmailRecipient, JobRequest
from notification.services import email as job_email
from notification.services import queue, reporting

OLD = "11111111-1111-4111-8111-111111111111"
RIGHT = "22222222-2222-4222-8222-222222222222"
OTHER = "33333333-3333-4333-8333-333333333333"
GONE = "44444444-4444-4444-8444-444444444444"
THIRD = "55555555-5555-4555-8555-555555555555"
MEN = "c-men"
WRITE_GROUP = "AVNI Writers"


def encounter_uuid(number):
    return "aaaaaaaa-aaaa-4aaa-8aaa-{:012d}".format(number)


def make_volunteer_form():
    form = AvniForm.objects.create(uuid="f-volunteer", name="Volunteer Activity", form_type="Encounter")
    AvniFormMapping.objects.create(uuid="m-volunteer", form=form, subject_type="Volunteer Reporting", encounter_type="Volunteer Encounter")
    specs = [
        ("e1", "Community/Slum Name", "Text", None, False, "", "c-slum"),
        ("e2", "Type of Work", "Coded", ["OHOT", "SWM"], True, "", "c-work"),
        ("e3", "Number of People Reached", "QuestionGroup", None, False, "", "c-reached"),
        ("e4", "Total number of Men", "Numeric", None, False, "e3", MEN),
    ]
    for uuid, name, data_type, answers, multi, parent, concept_uuid in specs:
        AvniFormQuestion.objects.create(form=form, uuid=uuid, question_name=name, concept_name=name, concept_uuid=concept_uuid,
                                        data_type=data_type, answers=answers, is_multi_select=multi, parent_uuid=parent)
    return form


def volunteer(uuid, name, slum="Slum A", voided=False):
    return {"ID": uuid, "Voided": voided, "External ID": None, "Registration date": "2026-04-01",
            "location": {"Slum": slum, "City": "Pune"}, "observations": {"First name": name, "Choose City ?": "Pune"}}


def visit(number, owner, voided=False, group=None):
    return {"ID": encounter_uuid(number), "Voided": voided, "External ID": None, "Encounter type": "Volunteer Encounter",
            "Subject type": "Volunteer Reporting", "Subject ID": owner, "Subject external ID": None,
            "Encounter date time": "2026-08-{:02d}T11:55:08.000Z".format(number), "Earliest scheduled date": None,
            "Max scheduled date": None, "Cancel date time": None, "cancelObservations": {},
            "observations": {"Community/Slum Name": "Slum A", "Type of Work": ["OHOT"],
                             "Number of People Reached": group if group is not None else {MEN: number}},
            "audit": {"Created at": "2026-08-01T00:00:00.000Z"}}


class FakeAvni(FakeApi):
    """AVNI as its server code behaves: PATCH keeps an External ID, POST reuses the encounter that has it.

    The reply to a POST names a group's children; a GET gives them by concept uuid.
    """

    reuses_external_id = True
    drops_answer = ""
    miscounts_men_by = 0

    def __init__(self, volunteers, visits):
        super().__init__()
        self.volunteers = {row["ID"]: row for row in volunteers}
        self.visits = {row["ID"]: row for row in visits}

    def subject(self, uuid):
        row = dict(self.volunteers[uuid])
        row["encounters"] = [visit_uuid for visit_uuid, record in self.visits.items() if record["Subject ID"] == uuid]
        return row

    def get_json(self, path, timeout=None):
        self.calls.append(path)
        if path.startswith("api/subjects?"):
            return page([self.subject(uuid) for uuid in self.volunteers])
        if path.startswith("api/encounters?"):
            owner = parse_qs(path.split("?", 1)[1])["subjectId"][0]
            return page([record for record in self.visits.values() if record["Subject ID"] == owner])
        kind, uuid = path.rsplit("/", 1)
        found = self.subject(uuid) if kind == "api/subject" and uuid in self.volunteers else self.visits.get(uuid)
        if found is None:
            raise AvniError(404, path, "not found")
        return json.loads(json.dumps(found))

    def patch(self, path, body, timeout=None):
        self.writes.append(("PATCH", path, body))
        kind, uuid = path.rsplit("/", 1)
        record = self.volunteers[uuid] if kind == "api/subject" else self.visits[uuid]
        record.update({key: body[key] for key in ("External ID", "Voided") if key in body})
        return FakeResponse(200, json.loads(json.dumps(record)))

    def post(self, path, body, timeout=None):
        self.writes.append(("POST", path, body))
        matches = [record for record in self.visits.values() if record["External ID"] == body["External ID"]]
        if self.reuses_external_id and matches:
            record = matches[0]
        else:
            record = {"ID": "copy-of-" + body["External ID"]}
            self.visits[record["ID"]] = record
        record.update({key: value for key, value in body.items() if key != "observations"})
        record["Subject type"] = "Volunteer Reporting"
        kept = {name: value for name, value in body["observations"].items() if name != self.drops_answer}
        men = {name: value["Total number of Men"] + self.miscounts_men_by for name, value in kept.items() if isinstance(value, dict)}
        record["observations"] = {name: {MEN: men[name]} if name in men else value for name, value in kept.items()}
        answer = dict(record, observations={name: {"Total number of Men": men[name]} if name in men else value for name, value in kept.items()})
        return FakeResponse(200, json.loads(json.dumps(answer)))


class CopyingAvni(FakeAvni):
    reuses_external_id = False


class ForgetfulAvni(FakeAvni):
    drops_answer = "Community/Slum Name"


class MiscountingAvni(FakeAvni):
    miscounts_men_by = 1


class MoveTestCase(TestCase):
    api_class = FakeAvni

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.settings_override = override_settings(MEDIA_ROOT=self.media, AVNI_WRITE_GROUPS=[WRITE_GROUP], AVNI_SYNC_GROUPS=[])
        self.settings_override.enable()
        make_volunteer_form()
        self.api = self.api_class(
            [volunteer(OLD, "Asha Pawar"), volunteer(RIGHT, "Asha Pawar", slum="Slum B"), volunteer(OTHER, "Meena"),
             volunteer(GONE, "Rekha", voided=True), volunteer(THIRD, "Asha Pawar", slum="Slum C")],
            [visit(1, OLD), visit(2, OLD), visit(3, OLD, voided=True), visit(4, OTHER), visit(5, THIRD)],
        )
        use_client(self.api)

    def tearDown(self):
        reset_client()
        self.settings_override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def move(self, numbers=(1, 2, 3), dry_run=False, sources=(OLD,), target=RIGHT, void_source=False):
        recorder = reporting.start(encounter_move.JOB_KEY, trigger="manual")
        encounter_move.run(recorder, {"sources": list(sources), "target": target, "dry_run": dry_run, "void_source": void_source,
                                      "encounters": [encounter_uuid(number) for number in numbers]})
        run = recorder.finish()
        try:
            with open(encounter_move.changes_path(run.pk)) as handle:
                lines = list(csv.DictReader(handle))
        except IOError:
            lines = []
        return run, lines

    def owners(self):
        return {number: self.api.visits[encounter_uuid(number)]["Subject ID"] for number in (1, 2, 3, 4, 5)}


class MoveJobTests(MoveTestCase):
    def test_dry_run_reads_everything_and_writes_nothing(self):
        run, lines = self.move(dry_run=True)
        self.assertEqual([line["status"] for line in lines], ["would_move"] * 3)
        self.assertEqual(self.api.writes, [])
        self.assertEqual((run.status, run.records_ok), ("success", 3))

    def test_move_sets_external_id_then_posts_the_whole_encounter_to_the_new_registration(self):
        run, lines = self.move()
        self.assertEqual([line["status"] for line in lines], ["moved"] * 3)
        self.assertEqual(self.owners(), {1: RIGHT, 2: RIGHT, 3: RIGHT, 4: OTHER, 5: THIRD})
        first = encounter_uuid(1)
        self.assertEqual(self.api.writes[0], ("PATCH", "api/encounter/" + first, {"Encounter type": "Volunteer Encounter", "External ID": first}))
        method, path, body = self.api.writes[1]
        self.assertEqual((method, path), ("POST", "api/encounter"))
        self.assertEqual((body["Subject ID"], body["External ID"], body["Encounter date time"]), (RIGHT, first, "2026-08-01T11:55:08.000Z"))
        self.assertEqual(body["observations"]["Number of People Reached"], {"Total number of Men": 1}, "group children go back by name")
        self.assertNotIn("ID", body)
        self.assertNotIn("audit", body)
        self.assertTrue(self.api.visits[encounter_uuid(3)]["Voided"], "a voided encounter stays voided")
        self.assertEqual(len(self.api.writes), 6)
        self.assertEqual(run.status, "success")

    def test_originals_are_kept_before_anything_is_written(self):
        run, lines = self.move(numbers=(1,))
        with open(encounter_move.backup_path(run.pk)) as handle:
            kept = [json.loads(line) for line in handle]
        self.assertEqual([(row["ID"], row["Subject ID"], row["External ID"]) for row in kept], [(encounter_uuid(1), OLD, None)])

    def test_running_again_moves_nothing_twice(self):
        self.move()
        writes = len(self.api.writes)
        run, lines = self.move()
        self.assertEqual([line["status"] for line in lines], ["already_moved"] * 3)
        self.assertEqual(len(self.api.writes), writes)

    def test_someone_elses_encounter_fails_and_stops_the_rest(self):
        run, lines = self.move(numbers=(1, 4, 2))
        self.assertEqual([line["status"] for line in lines], ["moved", "failed", "not_attempted"])
        self.assertIn("belongs to another registration", lines[1]["error"])
        self.assertEqual(self.owners(), {1: RIGHT, 2: OLD, 3: OLD, 4: OTHER, 5: THIRD})
        self.assertIn(run.status, ("partial", "failed"))

    def test_move_is_checked_before_any_encounter_is_read(self):
        for sources, target, message in (((OLD,), OLD, "also ticked under Move FROM"), ((OLD,), GONE, "voided"),
                                         ((OLD,), encounter_uuid(9), "not a Volunteer Reporting"), ((), RIGHT, "Pick")):
            run, lines = self.move(sources=sources, target=target)
            self.assertEqual(lines, [])
            self.assertIn(message, run.steps.get(name="check").error)
        self.assertEqual(self.api.writes, [])

    def test_group_answer_the_form_cache_does_not_know_is_refused_before_writing(self):
        self.api.visits[encounter_uuid(1)]["observations"]["Number of People Reached"] = {"c-unknown": 4}
        run, lines = self.move(numbers=(1, 2))
        self.assertEqual([line["status"] for line in lines], ["failed", "not_attempted"])
        self.assertIn("Number of People Reached", lines[0]["error"])
        self.assertEqual(self.api.writes, [])

    def test_void_old_registration_only_when_it_is_empty(self):
        self.move(numbers=(1, 2), void_source=True)
        self.assertFalse(self.api.volunteers[OLD]["Voided"], "one encounter is still under it")
        run, lines = self.move(numbers=(3,), void_source=True)
        self.assertTrue(self.api.volunteers[OLD]["Voided"])
        self.assertEqual(self.api.writes[-1], ("PATCH", "api/subject/" + OLD, {"Subject type": "Volunteer Reporting", "Voided": True}))

    def test_void_only_voids_an_empty_registration_and_refuses_a_full_one(self):
        self.api.visits = {uuid: row for uuid, row in self.api.visits.items() if row["Subject ID"] != OTHER}
        for source, voided in ((OTHER, True), (OLD, False)):
            recorder = reporting.start(encounter_move.JOB_KEY, trigger="manual")
            encounter_move.run(recorder, {"sources": [source], "void_only": True, "dry_run": False})
            run = recorder.finish()
            self.assertEqual(self.api.volunteers[source]["Voided"], voided)
        self.assertIn("3 encounter(s) are still under it", run.steps.get(name="void registration").error)
        self.assertEqual([write[0:2] for write in self.api.writes], [("PATCH", "api/subject/" + OTHER)])

    def test_entries_from_two_registrations_move_into_one(self):
        run, lines = self.move(numbers=(1, 5), sources=(OLD, THIRD))
        self.assertEqual([line["status"] for line in lines], ["moved", "moved"])
        self.assertEqual([line["from_registration"] for line in lines], [OLD, THIRD])
        self.assertEqual((self.owners()[1], self.owners()[5]), (RIGHT, RIGHT))

    def test_entry_of_a_registration_not_ticked_fails(self):
        run, lines = self.move(numbers=(5,), sources=(OLD,))
        self.assertEqual([line["status"] for line in lines], ["failed"])
        self.assertIn("belongs to another registration", lines[0]["error"])
        self.assertEqual(self.api.writes, [])

    def test_void_voids_each_emptied_registration_and_refuses_one_still_holding_entries(self):
        run, lines = self.move(numbers=(1, 2, 5), sources=(OLD, THIRD), void_source=True)
        self.assertTrue(self.api.volunteers[THIRD]["Voided"])
        self.assertFalse(self.api.volunteers[OLD]["Voided"])
        self.assertIn("1 encounter(s) are still under it", run.steps.get(name="void old registrations").error)

    def test_params_saved_with_one_source_still_run(self):
        recorder = reporting.start(encounter_move.JOB_KEY, trigger="manual")
        encounter_move.run(recorder, {"source": OLD, "target": RIGHT, "encounters": [encounter_uuid(1)], "dry_run": False})
        recorder.finish()
        self.assertEqual(self.owners()[1], RIGHT)

    def test_void_only_takes_several_registrations(self):
        self.api.visits = {uuid: row for uuid, row in self.api.visits.items() if row["Subject ID"] not in (OTHER, THIRD)}
        recorder = reporting.start(encounter_move.JOB_KEY, trigger="manual")
        encounter_move.run(recorder, {"sources": [OTHER, THIRD], "void_only": True, "dry_run": False})
        recorder.finish()
        self.assertTrue(self.api.volunteers[OTHER]["Voided"])
        self.assertTrue(self.api.volunteers[THIRD]["Voided"])

    def test_sources_of_reads_old_and_new_params(self):
        self.assertEqual(encounter_move.sources_of({"sources": [OLD, THIRD]}), [OLD, THIRD])
        self.assertEqual(encounter_move.sources_of({"source": OLD}), [OLD])
        self.assertEqual(encounter_move.sources_of({}), [])

    def test_dry_run_never_voids(self):
        self.move(dry_run=True, void_source=True)
        self.assertEqual(self.api.writes, [])


class CopyingServerTests(MoveTestCase):
    api_class = CopyingAvni

    def test_a_copy_made_by_the_server_is_voided_and_the_run_stops(self):
        run, lines = self.move(numbers=(1, 2))
        self.assertEqual([line["status"] for line in lines], ["failed", "not_attempted"])
        self.assertIn("created a copy", lines[0]["error"])
        self.assertIn("it was voided", lines[0]["error"])
        self.assertTrue(self.api.visits["copy-of-" + encounter_uuid(1)]["Voided"])
        self.assertEqual(self.owners()[1], OLD, "the real encounter is where it was")


class ForgetfulServerTests(MoveTestCase):
    api_class = ForgetfulAvni

    def test_answers_that_come_back_different_are_reported_and_stop_the_run(self):
        run, lines = self.move(numbers=(1, 2))
        self.assertEqual([line["status"] for line in lines], ["moved_with_differences", "not_attempted"])
        self.assertIn("Community/Slum Name", lines[0]["error"])


class MiscountingServerTests(MoveTestCase):
    api_class = MiscountingAvni

    def test_a_group_answer_that_comes_back_changed_is_reported(self):
        run, lines = self.move(numbers=(1, 2))
        self.assertEqual([line["status"] for line in lines], ["moved_with_differences", "not_attempted"])
        self.assertIn("Number of People Reached", lines[0]["error"])


class MoveViewTests(MoveTestCase):
    def setUp(self):
        super().setUp()
        self.writer = User.objects.create_user("writer", password="x")
        self.writer.groups.add(Group.objects.create(name=WRITE_GROUP))
        self.client.force_login(self.writer)
        self.pick, self.queue_url = reverse("avni_console:encounter_move"), reverse("avni_console:encounter_move_queue")

    def test_only_writers_get_in(self):
        self.client.force_login(User.objects.create_user("outsider", password="x"))
        self.assertEqual(self.client.get(self.pick).status_code, 403)
        self.assertEqual(self.client.post(self.queue_url, {}).status_code, 403)

    def test_pick_page_lists_registrations_and_flags_shared_names(self):
        response = self.client.get(self.pick)
        shown = {item["row"].uuid: item["same_name"] for item in response.context["rows"]}
        self.assertEqual(shown, {OLD: True, RIGHT: True, OTHER: False, THIRD: True}, "a voided registration with no encounters is left out")
        self.assertEqual(response.context["voided_count"], 0)

    def test_review_lists_the_old_registrations_encounters(self):
        response = self.client.post(self.pick, {"source": OLD, "target": RIGHT})
        self.assertTemplateUsed(response, "avni_console/encounter_move_review.html")
        entries = response.context["groups"][0]["encounters"]
        self.assertEqual([row["uuid"] for row in entries], [encounter_uuid(n) for n in (1, 2, 3)])
        self.assertEqual(entries[0]["day"], "01 Aug 2026")
        self.assertEqual(self.api.writes, [])

    def test_review_flags_a_date_the_correct_registration_already_has(self):
        self.api.visits["there"] = dict(visit(2, RIGHT), ID="there")
        response = self.client.post(self.pick, {"source": OLD, "target": RIGHT})
        self.assertEqual([row["repeat"] for row in response.context["groups"][0]["encounters"]], [False, True, False])
        self.assertEqual(response.context["repeat_count"], 1)
        self.assertContains(response, "date already on the right")

    def test_bad_pair_goes_back_to_the_pick_page(self):
        response = self.client.post(self.pick, {"source": [OLD, RIGHT], "target": RIGHT})
        self.assertTemplateUsed(response, "avni_console/encounter_move.html")
        self.assertContains(response, "also ticked under Move FROM")

    def test_queue_records_who_what_and_whether_it_is_a_dry_run(self):
        chosen = [encounter_uuid(1), encounter_uuid(2)]
        response = self.client.post(self.queue_url, {"source": OLD, "target": RIGHT, "encounters": chosen, "action": "dry_run", "void_source": "1"})
        request = JobRequest.objects.get()
        self.assertRedirects(response, reverse("avni_console:run_detail", args=[request.pk]), fetch_redirect_response=False)
        self.assertEqual(request.params, {"sources": [OLD], "target": RIGHT, "encounters": chosen, "dry_run": True, "void_source": False})
        self.assertEqual((request.job_key, request.requested_by), (encounter_move.JOB_KEY, self.writer))

        busy = self.client.post(self.queue_url, {"source": OLD, "target": RIGHT, "encounters": chosen, "action": "apply"})
        self.assertEqual(busy.status_code, 409)
        self.assertEqual(JobRequest.objects.count(), 1)

    def test_void_is_queued_only_for_a_live_registration_without_entries(self):
        void_url = reverse("avni_console:encounter_move_void")
        for source, message in ((OLD, "still holds 3 entries"), (GONE, "already voided"), ("nope", "Pick the registration")):
            response = self.client.post(void_url, {"source": source})
            self.assertContains(response, message, status_code=400)
        self.assertEqual(JobRequest.objects.count(), 0)

        self.api.visits.pop(encounter_uuid(4))
        response = self.client.post(void_url, {"source": OTHER})
        request = JobRequest.objects.get()
        self.assertRedirects(response, reverse("avni_console:run_detail", args=[request.pk]), fetch_redirect_response=False)
        self.assertEqual(request.params, {"sources": [OTHER], "void_only": True, "dry_run": False})
        queue.run(queue.claim_next())
        self.assertTrue(self.api.volunteers[OTHER]["Voided"])

    def test_run_page_offers_to_void_the_old_registration_after_a_real_move(self):
        self.client.post(self.queue_url, {"source": OLD, "target": RIGHT, "encounters": [encounter_uuid(1)], "action": "apply"})
        request = queue.run(queue.claim_next())
        response = self.client.get(reverse("avni_console:run_detail", args=[request.pk]))
        self.assertEqual(response.context["void_sources"], [OLD])
        self.assertContains(response, "Void the old registration")

    def test_review_groups_entries_by_registration(self):
        response = self.client.post(self.pick, {"source": [OLD, THIRD], "target": RIGHT})
        groups = response.context["groups"]
        self.assertEqual([group["registration"].uuid for group in groups], [OLD, THIRD])
        self.assertEqual([[row["uuid"] for row in group["encounters"]] for group in groups],
                         [[encounter_uuid(n) for n in (1, 2, 3)], [encounter_uuid(5)]])
        self.assertContains(response, 'name="source" value="{}"'.format(THIRD))

    def test_review_flags_a_date_shared_by_two_registrations_on_the_left(self):
        self.api.visits["also"] = dict(visit(2, THIRD), ID="also")
        response = self.client.post(self.pick, {"source": [OLD, THIRD], "target": RIGHT})
        flagged = [row["uuid"] for group in response.context["groups"] for row in group["encounters"] if row["repeat"]]
        self.assertEqual(flagged, ["also"])
        self.assertEqual(response.context["repeat_count"], 1)
        self.assertContains(response, "same date as another entry being moved")

    def test_queue_records_every_registration(self):
        chosen = [encounter_uuid(1), encounter_uuid(5)]
        self.client.post(self.queue_url, {"source": [OLD, THIRD], "target": RIGHT, "encounters": chosen, "action": "dry_run"})
        self.assertEqual(JobRequest.objects.get().params["sources"], [OLD, THIRD])
        busy = self.client.post(self.queue_url, {"source": [THIRD], "target": OTHER, "encounters": [encounter_uuid(5)], "action": "dry_run"})
        self.assertEqual(busy.status_code, 409)

    def test_pending_old_style_run_blocks_a_new_one(self):
        queue.enqueue(encounter_move.JOB_KEY, {"source": OLD, "target": RIGHT, "encounters": [encounter_uuid(1)], "dry_run": True}, self.writer)
        busy = self.client.post(self.queue_url, {"source": [OLD], "target": OTHER, "encounters": [encounter_uuid(1)], "action": "dry_run"})
        self.assertEqual(busy.status_code, 409)

    def test_void_is_queued_for_several_empty_registrations(self):
        void_url = reverse("avni_console:encounter_move_void")
        self.api.visits = {uuid: row for uuid, row in self.api.visits.items() if row["Subject ID"] not in (OTHER, THIRD)}
        self.client.post(void_url, {"source": [OTHER, THIRD]})
        self.assertEqual(JobRequest.objects.get().params, {"sources": [OTHER, THIRD], "void_only": True, "dry_run": False})

    def test_void_of_several_leaves_one_still_holding_entries_and_voids_the_rest(self):
        void_url = reverse("avni_console:encounter_move_void")
        self.api.visits = {uuid: row for uuid, row in self.api.visits.items() if row["Subject ID"] != THIRD}
        self.client.post(void_url, {"source": [OLD, THIRD, GONE]})
        self.assertEqual(JobRequest.objects.get().params["sources"], [OLD, THIRD], "an already voided one is dropped")
        request = queue.run(queue.claim_next())
        self.assertTrue(self.api.volunteers[THIRD]["Voided"])
        self.assertFalse(self.api.volunteers[OLD]["Voided"])
        self.assertIn("still under it", request.job_run.steps.get(name="void registration").error)

    def test_void_is_refused_when_nothing_could_be_voided(self):
        void_url = reverse("avni_console:encounter_move_void")
        refused = self.client.post(void_url, {"source": [OLD, GONE]})
        self.assertContains(refused, "still holds 3 entries", status_code=400)
        refused = self.client.post(void_url, {"source": [OLD, "nope"]})
        self.assertContains(refused, "Pick the registration", status_code=400)
        self.assertEqual(JobRequest.objects.count(), 0)

    def test_run_page_offers_to_void_every_old_registration(self):
        chosen = [encounter_uuid(1), encounter_uuid(5)]
        self.client.post(self.queue_url, {"source": [OLD, THIRD], "target": RIGHT, "encounters": chosen, "action": "apply"})
        request = queue.run(queue.claim_next())
        response = self.client.get(reverse("avni_console:run_detail", args=[request.pk]))
        self.assertEqual(response.context["void_sources"], [OLD, THIRD])
        self.assertContains(response, 'name="source" value="{}"'.format(THIRD))
        self.assertContains(response, "Void the old registrations")
        self.assertIn("from 2 registration(s)", response.context["describe"])

    def test_queue_refuses_nothing_ticked_and_bad_ids(self):
        for encounters in ([], ["../subject/x"]):
            response = self.client.post(self.queue_url, {"source": OLD, "target": RIGHT, "encounters": encounters, "action": "apply"})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(JobRequest.objects.count(), 0)

    @override_settings(DEBUG=False, BASE_APP_URL="https://app.test")
    def test_run_page_and_email_show_every_encounter(self):
        to = EmailContact.objects.create(name="developer", email="developer@example.org")
        EmailRecipient.objects.create(purpose=EmailPurpose.objects.create(key="avni_bulk_update", display_name="bulk"), contact=to, kind="to")
        self.client.post(self.queue_url, {"source": OLD, "target": RIGHT, "encounters": [encounter_uuid(1)], "action": "apply"})
        request = queue.run(queue.claim_next())
        self.assertEqual(request.status, "done")
        self.assertEqual(self.owners()[1], RIGHT)

        page_response = self.client.get(reverse("avni_console:run_detail", args=[request.pk]))
        self.assertEqual([(line["encounter"], line["status"]) for line in page_response.context["move_lines"]], [(encounter_uuid(1), "moved")])
        self.assertContains(page_response, "Move Volunteer encounters")
        download = self.client.get(reverse("avni_console:run_changes_csv", args=[request.pk]))
        self.assertEqual(download.status_code, 200)

        self.assertEqual(mail.outbox, [], "a successful move waits for the 9 AM email")
        from notification.services import morning_digest, reporting

        recorder = reporting.start(morning_digest.JOB_KEY, trigger="cron")
        morning_digest.run(recorder)
        recorder.finish()
        message = mail.outbox[-1]
        self.assertEqual(message.to, [to.email])
        self.assertIn("1 AVNI update", message.subject)
        self.assertIn("Move Volunteer encounters", message.alternatives[0][0])
        self.assertIn("avni_encounter_move-request{}.csv".format(request.pk), [name for name, content, kind in message.attachments])
        self.assertEqual(job_email.changes_file_for(request), encounter_move.changes_path(request.job_run_id))
