"""The one-day switch and change requests: off by default, judged by the server, and written nowhere but in our own tables."""

import io
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import Polygon
from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook

from avni.models import AvniForm, AvniFormQuestion
from avni.tests.support import make_city, make_slum
from mastersheet.models import ToiletConstruction
from qgis_link import busy, changes, usage, workbook
from qgis_link.answers import Refused
from qgis_link.models import Activity, ChangeAccess, ChangeRequest, Download
from qgis_link.tests.support import make_person, make_profile, only_own_tables, signed_in
from qgis_link.tests.test_gaps import register
from qgis_link.tests.test_shapes import draw

CHANGES = "/qgis/api/changes/"
OWNERSHIP = "group_el9cl08/Ownership_status_of_the_house"
MEMBERS = "group_el9cl08/Number_of_household_members"
SURVEYED_ON = "Date_of_survey"
WHICH_TOILET = "group_oi8ts04/Which_Community_Toil_r_family_members_use"
DEFECATION = "current place of defecation"
HEAD = "group_og5bx85/Full_name_of_the_head_of_the_household"
PARENT = "Parent_household_number"
SURVEYOR = "Name_s_of_the_surveyor_s"
COLUMNS = [OWNERSHIP, MEMBERS, SURVEYED_ON, WHICH_TOILET, DEFECATION, PARENT, SURVEYOR, "OnfieldFactsheet", "p1_amount"]


def ask_avni(concept, data_type, answers=None, many=False):
    form, _ = AvniForm.objects.get_or_create(uuid="form", defaults={"name": "Household", "form_type": "IndividualProfile"})
    AvniFormQuestion.objects.create(form=form, uuid=concept[:90], question_name=concept, concept_name=concept,
                                    data_type=data_type, answers=answers, is_multi_select=many)


@override_settings(QGIS_ENABLED=True, QGIS_CHANGE_HOURS=24, QGIS_CHANGES_A_DAY=200)
class ChangeCase(TestCase):
    def setUp(self):
        self.city = make_city("Thane")
        self.slum = make_slum(self.city)
        self.profile = make_profile(name="GIS", groups=["rhs", "followup", "factsheet"], columns=COLUMNS, personal=[HEAD])
        self.asha = make_person("asha.gis", profile=self.profile)
        self.developer = make_person("dev", cities=(), profile=False, permissions=("qgis_link.can_manage_qgis",))
        self.reviewer = make_person("data.team", profile=False, permissions=("qgis_link.can_review_qgis_data",))
        self.sign_in, self.headers = signed_in(self.asha)
        ask_avni("Ownership status of the house_1", "Coded", ["Own house/Shop", "Own house", "Rented"])
        ask_avni("Number of household members", "Numeric")
        ask_avni("Date of Survey", "Date")
        ask_avni("Which CTB do your family members use ?", "Text")
        ask_avni("Current place of defecation", "Coded", ["Own toilet", "Use CTB"])
        self.now = timezone.now()
        self.downloaded(self.sign_in, self.now)
        reader = mock.patch("qgis_link.rows.value_of", return_value=(True, "Rented"))
        self.value_of = reader.start()
        self.addCleanup(reader.stop)

    def downloaded(self, sign_in, when, slum=None, kind="data"):
        slum = slum or self.slum
        return Download.objects.create(sign_in=sign_in, slum=slum, slum_name=slum.name, kind=kind, created_on=when)

    def allow(self):
        return changes.allow(self.asha, self.developer, self.now)

    def ask(self, new="Own house", old="Rented", column=OWNERSHIP, now=None, sign_in=None, slum=None, house="35"):
        return changes.ask(sign_in or self.sign_in, slum or self.slum, house, column, old, new, "Seen on site", now or self.now)

    def refusal(self, *args, **kwargs):
        with self.assertRaises(Refused) as caught:
            self.ask(*args, **kwargs)
        return caught.exception.status_code, caught.exception.kind

    def body(self, **fields):
        return dict({"slum_id": self.slum.pk, "house_no": "0035", "column_key": OWNERSHIP, "old_value": "Rented",
                     "new_value": "Own house", "reason": "Seen on site"}, **fields)

    def post(self, headers=None, **fields):
        return self.client.post(CHANGES, self.body(**fields), content_type="application/json", **(headers or self.headers))

    def lines(self, kind="change"):
        return [line.detail for line in Activity.objects.filter(kind=kind).order_by("pk")]


class SwitchTests(ChangeCase):
    def test_everyone_is_read_only_at_the_start(self):
        answer = self.post()
        self.assertEqual((answer.status_code, answer.json()), (403, {"error": "read_only"}))
        self.assertEqual(ChangeRequest.objects.count(), 0)
        self.value_of.assert_not_called()

    def test_switch_ends_after_24_hours(self):
        given = self.allow()
        self.assertEqual(given.ends_on, self.now + timedelta(hours=24))
        self.ask(now=self.now + timedelta(hours=23, minutes=59))
        self.assertEqual(self.refusal(now=self.now + timedelta(hours=24, seconds=1)), (403, "read_only"))
        self.assertEqual(self.refusal(now=self.now + timedelta(hours=24)), (403, "read_only"))

    def test_only_the_developer_can_switch_on(self):
        for person in (self.asha, self.reviewer):
            with self.assertRaises(Refused):
                changes.allow(self.asha, person, self.now)
        self.assertEqual(ChangeAccess.objects.count(), 0)

    def test_ending_early_works_at_once(self):
        given = self.allow()
        ended = changes.end(given, self.developer, self.now + timedelta(minutes=5))
        self.assertEqual((ended.ended_by, ended.ended_on), (self.developer, self.now + timedelta(minutes=5)))
        self.assertEqual(self.refusal(now=self.now + timedelta(minutes=5)), (403, "read_only"))
        self.assertEqual([bool(line.get("ended")) for line in self.lines("access")], [False, True])

    def test_switch_that_ends_while_the_value_is_read_stops_the_change(self):
        given = self.allow()

        def slow(*args):
            changes.end(given, self.developer, self.now)
            return True, "Rented"
        self.value_of.side_effect = slow
        self.assertEqual(self.refusal(), (403, "read_only"))
        self.assertEqual(ChangeRequest.objects.count(), 0)

    def test_pressing_again_gives_another_day_and_leaves_one_live_switch(self):
        self.allow()
        later = self.now + timedelta(hours=20)
        second = changes.allow(self.asha, self.developer, later)
        self.assertEqual(changes.access_of(self.asha, later), second)
        self.assertEqual(ChangeAccess.objects.filter(ended_on__isnull=True).count(), 1)
        changes.end(second, self.developer, later)
        self.assertIsNone(changes.access_of(self.asha, later))

    def test_may_change_tells_until_when_and_which_columns(self):
        groups = ["rhs", "followup", "factsheet"]
        self.assertEqual(changes.for_data(self.asha, self.profile, groups, self.now), {"until": None, "columns": []})
        self.allow()
        found = changes.for_data(self.asha, self.profile, groups, self.now)
        self.assertTrue(found["until"].endswith("+05:30"))
        self.assertEqual(found["columns"], sorted([OWNERSHIP, MEMBERS, SURVEYED_ON, DEFECATION]))
        self.assertEqual(changes.for_data(self.asha, self.profile, ["followup"], self.now)["columns"], [DEFECATION])
        self.assertEqual(changes.for_data(self.asha, self.profile, [], self.now)["columns"], [])


class AskTests(ChangeCase):
    def setUp(self):
        super().setUp()
        self.allow()

    def test_a_change_waits_for_the_data_team(self):
        answer = self.post()
        self.assertEqual(answer.status_code, 201)
        request = ChangeRequest.objects.get()
        self.assertEqual(answer.json(), {"id": request.pk, "state": "waiting"})
        self.assertEqual((request.house_no, request.old_value, request.new_value, request.group, request.username,
                          request.laptop_name), ("35", "Rented", "Own house", "rhs", "asha.gis", "GIS-PC-1"))

    def test_old_value_must_match(self):
        self.value_of.return_value = (True, "Own house")
        answer = self.post(new_value="Rented", old_value="Rented")
        self.assertEqual((answer.status_code, answer.json()), (409, {"error": "value_changed", "now": "Own house"}))
        self.value_of.return_value = (True, "4")
        self.assertEqual(self.ask(column=MEMBERS, old="4.0", new="5").new_value, "5")

    def test_unknown_house_is_not_found(self):
        self.value_of.return_value = (False, "")
        self.assertEqual(self.refusal(), (404, "not_found"))

    def test_wrong_type_or_answer_is_refused(self):
        for column, value in ((OWNERSHIP, "Castle"), (OWNERSHIP, ""), (OWNERSHIP, "Rented"), (OWNERSHIP, "Own house, Rented"),
                              (MEMBERS, "five"), (MEMBERS, "-2"), (MEMBERS, "NaN"), (SURVEYED_ON, "31/12/2025"),
                              (SURVEYED_ON, "2025-02-30"), (SURVEYED_ON, "2999-01-01")):
            self.assertEqual(self.refusal(column=column, new=value), (422, "wrong_value"), (column, value))
        self.assertEqual(self.ask(new="own HOUSE").new_value, "Own house")

    def test_several_answers_only_where_the_form_lets_people_tick_several(self):
        AvniFormQuestion.objects.filter(concept_name="Current place of defecation").update(is_multi_select=True)
        self.assertEqual(self.ask(column=DEFECATION, new="Use CTB,Own toilet").new_value, "Use CTB, Own toilet")

    def test_personal_and_worked_out_columns_are_refused(self):
        hidden = (HEAD, PARENT, SURVEYOR, WHICH_TOILET, "OnfieldFactsheet", "p1_amount", "house_no", "status",
                  "completion_date_str", "no such column")
        for column in hidden:
            self.assertEqual(self.refusal(column=column, new="1"), (422, "not_changeable"), column)
        self.value_of.assert_not_called()

    def test_a_column_that_is_not_shared_is_refused(self):
        self.profile.columns = [MEMBERS]
        self.profile.save()
        self.assertEqual(self.refusal(), (422, "not_changeable"))

    def test_an_answer_the_sheet_leaves_out_of_a_shop_is_refused(self):
        """It would never arrive, so the request could never close."""
        self.allow()
        house = register(self.slum, "0035", Type_of_structure_occupancy="Shop")
        self.assertEqual(self.refusal(), (422, "not_changeable"))
        self.assertEqual(self.ask(column=SURVEYED_ON, old="Rented", new="2026-01-05").state, "waiting")
        house.rhs_data = {"Type_of_structure_occupancy": "Occupied house"}
        house.save()
        self.assertEqual(self.ask().state, "waiting")

    def test_place_of_defecation_of_a_completed_toilet_is_set_by_the_server(self):
        ToiletConstruction.objects.create(slum=self.slum, household_number="0035", status="6",
                                          completion_date="2026-12-01")
        self.assertEqual(self.refusal(column=DEFECATION, new="Own toilet"), (422, "not_changeable"))
        self.assertEqual(self.ask(column=DEFECATION, new="Own toilet", house="36").state, "waiting")

    def test_other_city_is_refused(self):
        pune = make_slum(make_city("Pune"), name="Janata Nagar", code="JN1")
        answer = self.post(slum_id=pune.pk)
        self.assertEqual((answer.status_code, answer.json()), (403, {"error": "not_allowed"}))

    def test_without_the_mastersheet_permission_nothing_is_read(self):
        self.asha.user_permissions.clear()
        answer = self.post()
        self.assertEqual((answer.status_code, answer.json()), (403, {"error": "not_allowed"}))
        self.value_of.assert_not_called()

    @override_settings(QGIS_CHANGES_A_DAY=2)
    def test_day_limit_of_changes(self):
        self.ask(house="1")
        self.ask(house="2")
        self.assertEqual(self.refusal(house="3"), (429, "enough_changes"))

    @override_settings(QGIS_CHANGES_A_DAY=2)
    def test_replacing_a_change_does_not_get_round_the_day_limit(self):
        self.ask(new="Own house")
        self.ask(new="Own house")
        self.assertEqual(self.refusal(new="Own house"), (429, "enough_changes"))

    @override_settings(QGIS_CHANGES_A_DAY=3)
    def test_every_try_counts_and_leaves_a_line(self):
        """A wrong old value is answered with the present one, so asking on and on must not read a whole slum."""
        self.assertEqual(self.refusal(old="Guess"), (409, "value_changed"))
        self.assertEqual(self.refusal(new="Castle"), (422, "wrong_value"))
        self.assertEqual(self.lines("change_try"), [{"why": "value_changed"}, {"why": "wrong_value"}])
        self.ask()
        self.value_of.reset_mock()
        self.assertEqual(self.refusal(house="36"), (429, "enough_changes"))
        self.value_of.assert_not_called()
        self.assertEqual(len(self.lines("change_try")), 2)
        self.assertEqual(changes.day_count(self.asha, self.now + timedelta(days=1)), 0)

    def test_a_busy_server_is_no_try(self):
        self.value_of.side_effect = busy.Busy()
        self.assertEqual(self.refusal(), (429, "busy"))
        self.assertEqual(self.lines("change_try"), [])

    def test_only_for_a_slum_whose_data_was_downloaded(self):
        second = make_slum(self.city, name="Second", code="S2")
        self.downloaded(self.sign_in, self.now, second, kind="houses")
        self.assertEqual(self.refusal(slum=second), (403, "not_allowed"))
        self.downloaded(self.sign_in, self.now - timedelta(days=5), second)
        self.assertEqual(self.ask(slum=second).slum, second)
        third = make_slum(self.city, name="Third", code="S3")
        self.downloaded(self.sign_in, self.now, third)
        with override_settings(QGIS_SLUMS_A_DAY=2):     # today: the first and the third slum
            self.assertEqual(self.refusal(slum=second, house="36"), (429, "enough_today"))
            self.assertEqual(self.ask(slum=third).slum, third)

    def test_second_change_to_the_same_answer_replaces_the_first(self):
        first = self.ask(column=MEMBERS, new="5")
        second = self.ask(column=MEMBERS, new="6")
        first.refresh_from_db()
        self.assertEqual((first.state, first.note, second.state), ("withdrawn", changes.REPLACED, "waiting"))

    def test_wrong_bodies_are_bad_requests(self):
        for fields in ({"slum_id": "x"}, {"slum_id": True}, {"slum_id": 2 ** 40}, {"house_no": 35}, {"reason": ""},
                       {"reason": "x" * 501}, {"column_key": None}, {"new_value": 5}):
            answer = self.post(**fields)
            self.assertEqual((answer.status_code, answer.json()), (400, {"error": "bad_request"}), fields)
        answer = self.client.post(CHANGES, self.body(), **self.headers)
        self.assertEqual(answer.status_code, 400)


class ListTests(ChangeCase):
    def setUp(self):
        super().setUp()
        self.allow()
        self.ravi = make_person("ravi.gis", profile=self.profile)
        self.ravi_sign_in, self.ravi_headers = signed_in(self.ravi, "GIS-PC-2")
        self.request = self.ask()

    def seen(self, headers, query=""):
        answer = self.client.get(CHANGES + query, **headers)
        self.assertEqual(answer.status_code, 200)
        return answer.json()

    def test_only_own_requests_are_listed(self):
        row = self.seen(self.headers, "?slum={}".format(self.slum.pk))[0]
        self.assertEqual((row["id"], row["old_value"], row["new_value"]), (self.request.pk, "Rented", "Own house"))
        self.assertFalse({"mine", "by"}.intersection(row))
        self.assertEqual(self.seen(self.ravi_headers), [])
        self.assertEqual(self.seen(self.ravi_headers, "?slum={}".format(self.slum.pk)), [])

    def test_the_author_sees_the_answer(self):
        changes.answer(self.request, self.reviewer, "refused", "Not so", self.now)
        self.assertEqual([(row["state"], row["note"]) for row in self.seen(self.headers)], [("refused", "Not so")])
        self.assertEqual(self.seen(self.ravi_headers), [])

    def test_a_column_that_is_no_longer_shared_stays_hidden(self):
        self.profile.columns = [MEMBERS]
        self.profile.save()
        self.assertEqual(self.seen(self.headers), [])

    def test_without_the_mastersheet_permission_the_list_is_empty(self):
        self.asha.user_permissions.clear()
        self.assertEqual(self.seen(self.headers), [])

    def test_another_citys_slum_is_refused(self):
        pune = make_slum(make_city("Pune"), name="Janata Nagar", code="JN1")
        self.assertEqual(self.client.get(CHANGES + "?slum={}".format(pune.pk), **self.headers).status_code, 403)
        for wrong in ("abc", "", "0", "99999999999"):
            self.assertEqual(self.client.get(CHANGES + "?slum=" + wrong, **self.headers).status_code, 400, wrong)

    def test_answered_requests_stay_for_30_days(self):
        changes.answer(self.request, self.reviewer, "refused", "Not so", self.now - timedelta(days=29))
        self.assertEqual(len(self.seen(self.headers)), 1)
        ChangeRequest.objects.update(answered_on=self.now - timedelta(days=31))
        self.assertEqual(self.seen(self.headers), [])

    def withdraw(self, headers, pk=None):
        return self.client.post("{}{}/withdraw/".format(CHANGES, pk or self.request.pk), content_type="application/json", **headers)

    def test_withdraw_own_even_after_the_day_has_ended(self):
        self.assertEqual(self.withdraw(self.ravi_headers).status_code, 404)
        changes.end(changes.access_of(self.asha, self.now), self.developer, self.now)
        self.assertEqual(self.withdraw(self.headers).status_code, 204)
        self.request.refresh_from_db()
        self.assertEqual(self.request.state, "withdrawn")
        self.assertEqual(self.withdraw(self.headers).status_code, 204)
        self.assertEqual([line["state"] for line in self.lines()], ["waiting", "withdrawn"])

    def test_an_accepted_request_cannot_be_withdrawn(self):
        changes.answer(self.request, self.reviewer, "accepted", "", self.now)
        self.assertEqual(self.withdraw(self.headers).status_code, 422)


class MarkTests(ChangeCase):
    """What the other members of the city get to know: the house number, and nothing else."""

    def setUp(self):
        super().setUp()
        self.allow()
        self.ravi = make_person("ravi.gis", profile=self.profile)
        _, self.ravi_headers = signed_in(self.ravi, "GIS-PC-2")
        self.value_of.return_value = (True, "Rented marker")
        question = AvniFormQuestion.objects.get(concept_name="Ownership status of the house_1")
        question.answers = ["Own marker", "Rented marker"]
        question.save()
        self.request = changes.ask(
            self.sign_in, self.slum, "0035/2", OWNERSHIP, "Rented marker", "Own marker", "Reason marker", self.now)

    def marks(self, headers=None, query=None):
        return self.client.get(CHANGES + "marks/" + ("?slum={}".format(self.slum.pk) if query is None else query),
                               **(headers or self.ravi_headers))

    def test_another_member_gets_only_the_house_number(self):
        answer = self.marks()
        self.assertEqual(answer.status_code, 200)
        code = changes.mark_codes([self.slum.pk])[self.slum.pk]
        self.assertTrue(code)
        self.assertEqual(answer.json(), {"slum_id": self.slum.pk, "marked": ["35/2"], "marks": code})

    def test_no_answer_to_another_member_holds_the_change(self):
        """Neither its values, nor its reason, column or note, nor who made or answered it."""
        changes.answer(self.request, self.reviewer, "accepted", "Note marker", self.now)
        told = [self.marks()]
        for address in ("changes/", "changes/?slum={}".format(self.slum.pk), "cities/{}/slums/".format(self.city.pk), "reports/",
                        "slums/{}/health/".format(self.slum.pk), "slums/{}/data/".format(self.slum.pk)):
            told.append(self.client.get("/qgis/api/" + address, **self.ravi_headers))
        for answer in told:
            self.assertEqual(answer.status_code, 200, answer.request["PATH_INFO"])
            for secret in ("Own marker", "Rented marker", "Reason marker", "Note marker", "asha", "data.team", "accepted"):
                self.assertNotIn(secret, answer.content.decode("utf-8"), answer.request["PATH_INFO"])
        for answer in told:
            if "/slums/" in answer.request["PATH_INFO"] and "/health/" not in answer.request["PATH_INFO"]:
                continue    # the slum list and the table name their shared columns
            self.assertNotIn("Ownership", answer.content.decode("utf-8"), answer.request["PATH_INFO"])

    def test_another_member_cannot_reach_the_request_by_its_number(self):
        answer = self.client.post("{}{}/withdraw/".format(CHANGES, self.request.pk), content_type="application/json", **self.ravi_headers)
        self.assertEqual((answer.status_code, answer.json()), (404, {"error": "not_found"}))
        answer = self.post(headers=self.ravi_headers, house_no="35/2", old_value="Rented marker", new_value="Own marker")
        self.assertEqual((answer.status_code, answer.json()), (403, {"error": "read_only"}))

    def test_a_mark_stays_while_a_request_is_open(self):
        for state in ("accepted", "data_changed"):
            ChangeRequest.objects.update(state=state)
            self.assertEqual(changes.marks(self.slum), ["35/2"], state)
        for state in ("done", "refused", "withdrawn"):
            ChangeRequest.objects.update(state=state)
            self.assertEqual(self.marks().json(), {"slum_id": self.slum.pk, "marked": [], "marks": ""}, state)

    def test_house_numbers_are_in_order_and_listed_once(self):
        self.ask(house="112", old="Rented marker", new="Own marker")
        self.ask(house="112", column=MEMBERS, old="Rented marker", new="5")
        self.assertEqual(changes.marks(self.slum), ["35/2", "112"])

    def test_who_may_ask(self):
        pune = make_slum(make_city("Pune"), name="Janata Nagar", code="JN1")
        self.assertEqual(self.marks(query="?slum={}".format(pune.pk)).json(), {"error": "not_allowed"})
        for wrong in ("", "?slum=", "?slum=abc", "?slum=0", "?slum=99999999999"):
            self.assertEqual(self.marks(query=wrong).status_code, 400, wrong)
        self.assertEqual(self.marks(query="?slum=999999").status_code, 404)
        self.ravi.user_permissions.clear()
        answer = self.marks()
        self.assertEqual((answer.status_code, answer.json()), (403, {"error": "not_allowed"}))


class OverviewTests(ChangeCase):
    def setUp(self):
        super().setUp()
        self.allow()
        self.pune = make_slum(make_city("Pune"), name="Janata Nagar", code="JN1")
        self.first = self.ask()
        self.second = self.ask(house="36", now=self.now + timedelta(minutes=1))
        self.elsewhere = ChangeRequest.objects.create(
            user=None, username="left.gis", slum=self.pune, house_no="1", group="rhs", column_key=OWNERSHIP, column_title="Ownership",
            old_value="Rented", new_value="=1+1", reason="r", sent_on=self.now - timedelta(days=3), state="refused")

    def seen(self, person, **filters):
        return list(changes.overview(usage.Filters(**filters), person, self.now))

    def test_the_developer_sees_all_and_a_reviewer_the_own_cities(self):
        self.assertEqual(self.seen(self.developer), [self.second, self.first, self.elsewhere])
        self.assertEqual(self.seen(self.reviewer), [self.second, self.first])

    def test_nobody_else_sees_any(self):
        viewer = make_person("viewer", profile=False, permissions=("qgis_link.can_view_qgis_usage",))
        for person in (viewer, self.asha):
            self.assertEqual(self.seen(person), [])

    def test_filters(self):
        day = timezone.localtime(self.elsewhere.sent_on).date()
        pune_city = self.pune.electoral_ward.administrative_ward.city_id
        self.assertEqual(self.seen(self.developer, city_id=pune_city), [self.elsewhere])
        self.assertEqual(self.seen(self.reviewer, city_id=pune_city), [])
        self.assertEqual(self.seen(self.developer, user_id=self.asha.pk), [self.second, self.first])
        self.assertEqual(self.seen(self.developer, start=day, end=day), [self.elsewhere])
        self.assertEqual(self.seen(self.developer, kind="refused"), [self.elsewhere])

    def test_a_row_needs_no_further_query(self):
        with self.assertNumQueries(1):
            for request in changes.overview(usage.Filters(), self.developer, self.now):
                workbook.change_row(request)

    def test_excel_holds_the_rows_and_runs_no_formula(self):
        name, content, _ = workbook.changes_workbook(changes.overview(usage.Filters(), self.developer, self.now), self.now)
        rows = list(load_workbook(io.BytesIO(content))["Changes"].iter_rows(min_row=2))
        self.assertEqual([row[1].value for row in rows], ["asha.gis", "asha.gis", "left.gis"])
        self.assertEqual([row[7].value for row in rows], ["Own house", "Own house", "'=1+1"])
        self.assertTrue(name.endswith(".xlsx"))

    def test_map_colours_only_changed_houses(self):
        for number, x in (("35", 0.1), ("36", 0.2), ("37", 0.3)):
            draw(self.slum, number, shape=Polygon(((x, 0.1), (x, 0.2), (x + 0.05, 0.2), (x, 0.1))))
        changes.answer(self.second, self.reviewer, "accepted", "", self.now)
        self.ask(column=MEMBERS, old="Rented", new="5")
        ChangeRequest.objects.filter(pk=self.first.pk).update(state="refused")
        found = changes.map_data(self.slum, changes.overview(usage.Filters(), self.developer, self.now))
        self.assertEqual({house["no"]: house["changed"] for house in found["houses"]}, {"35": "waiting", "36": "accepted", "37": ""})
        self.assertEqual((found["slum"], found["bounds"], found["outline"]["type"]), (self.slum.name, [0.0, 0.0, 1.0, 1.0], "Polygon"))
        self.assertEqual(found["houses"][0]["shape"][0], found["houses"][0]["shape"][-1])

    def test_map_ignores_another_slums_changes(self):
        draw(self.pune, "36")
        found = changes.map_data(self.pune, [self.first, self.second])
        self.assertEqual([house["changed"] for house in found["houses"]], [""])


class AnswerTests(ChangeCase):
    def setUp(self):
        super().setUp()
        self.allow()
        self.request = self.ask()

    def settle(self, value):
        changes.settle(self.slum, {("35", OWNERSHIP): value})
        self.request.refresh_from_db()
        return self.request.state

    def test_value_from_sync_closes_the_request(self):
        changes.answer(self.request, self.reviewer, "accepted", "", self.now)
        self.assertEqual(changes.open_keys(self.slum), {("35", OWNERSHIP)})
        self.assertEqual(self.settle("Rented"), "accepted")
        self.assertEqual(self.settle("Own house"), "done")
        self.assertEqual(changes.open_keys(self.slum), set())
        self.assertEqual(self.lines()[-1]["state"], "done")

    def test_newer_field_value_marks_it(self):
        self.assertEqual(self.settle("Government quarters"), "data_changed")
        count = Activity.objects.count()
        self.assertEqual(self.settle("Government quarters"), "data_changed")
        self.assertEqual(Activity.objects.count(), count)
        self.assertEqual(self.settle("Own house"), "done")

    def test_a_house_missing_from_the_build_changes_nothing(self):
        changes.settle(self.slum, {("36", OWNERSHIP): "Own house"})
        self.request.refresh_from_db()
        self.assertEqual(self.request.state, "waiting")

    def test_accepting_writes_nothing_outside_qgis_link(self):
        with only_own_tables():
            other = self.ask(house="36")
            changes.answer(self.request, self.reviewer, "accepted", "", self.now)
            changes.answer(other, self.reviewer, "refused", "Not so", self.now)
            self.settle("Own house")

    def test_refusing_needs_a_reason_and_a_closed_request_stays_closed(self):
        with self.assertRaises(ValueError):
            changes.answer(self.request, self.reviewer, "refused", "  ", self.now)
        with self.assertRaises(ValueError):
            changes.answer(self.request, self.reviewer, "done", "", self.now)
        changes.answer(self.request, self.reviewer, "refused", "Not so", self.now)
        with self.assertRaises(ValueError):
            changes.answer(self.request, self.reviewer, "accepted", "", self.now)

    def test_only_a_reviewer_of_that_city_answers(self):
        elsewhere = make_person("data.pune", cities=("Pune",), profile=False, permissions=("qgis_link.can_review_qgis_data",))
        for person in (self.asha, elsewhere):
            with self.assertRaises(Refused):
                changes.answer(self.request, person, "accepted", "", self.now)

    def test_every_act_leaves_a_usage_line(self):
        changes.answer(self.request, self.reviewer, "accepted", "", self.now)
        self.settle("Own house")
        self.assertEqual([line["state"] for line in self.lines()], ["waiting", "accepted", "done"])
        self.assertEqual(Activity.objects.filter(kind="access").count(), 1)
        told = json.dumps([line.detail for line in Activity.objects.all()])
        for value in ("Own house", "Rented", "Seen on site", "Ownership"):
            self.assertNotIn(value, told)

    def test_a_deleted_account_leaves_its_requests(self):
        User.objects.filter(pk=self.asha.pk).delete()
        self.assertEqual(self.settle("Own house"), "done")
        self.assertEqual(self.request.username, "asha.gis")
