"""The household table of one slum."""

import datetime
import threading

from django.db import connection
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings

from avni.tests.support import make_city, make_slum
from mastersheet.models import SBMUpload, ToiletConstruction
from qgis_link import busy, columns, rows
from qgis_link.models import Activity, Download, ProblemReport
from qgis_link.tests.support import make_person, signed_in
from qgis_link.tests.test_gaps import register
from qgis_link.tests.test_shapes import draw

OCCUPANCY = "Type_of_structure_occupancy"
CONSENT = "Are you willing to share the household information ?"
DAY = datetime.date


class ValueTests(SimpleTestCase):
    def test_typed(self):
        for value, kind, expected in (
            ("2026-01-05 ", "date", "2026-01-05"), ("2026-01-05T18:30:00.000Z", "date", "2026-01-06"),
            ("2026-01-05 18:30:00+00:00", "date", "2026-01-06"), (" 3 ", "number", 3), ("1,20,000", "number", 120000),
            (2.5, "number", 2.5), (False, "yes_no", False), ("Yes", "yes_no", True), ("घर", "text", "घर"),
            (["Brick", None, "Tin"], "text", "Brick, Tin"), ("  ", "number", None), ([], "text", None),
        ):
            self.assertEqual(rows.typed(value, kind), (expected, True), value)

    def test_what_does_not_fit_is_unreadable(self):
        for value, kind in (("05/01/2026", "date"), ("2026-02-31", "date"), ("0202-01-01", "date"), ("abt 3", "number"),
                            ("12,13", "number"), (float("nan"), "number"), (9876543210, "number"), (True, "number"),
                            ("maybe", "yes_no"), ({"a": "b"}, "text")):
            self.assertEqual(rows.typed(value, kind), (None, False), value)

    def test_survey_state_values(self):
        for row, city_id, expected in (
            ({OCCUPANCY: "Occupied house"}, 1, "Surveyed"), ({OCCUPANCY: "Locked house"}, 1, "Locked house"),
            ({OCCUPANCY: "Shop"}, 1, "Shop"), ({}, 1, "Not surveyed"),
            ({OCCUPANCY: "Occupied house", CONSENT: "No"}, 19, "Consent not given"),
            ({OCCUPANCY: "Occupied house", CONSENT: "No"}, 1, "Surveyed"),
        ):
            self.assertEqual(rows.survey_state(row, city_id), expected)

    def test_a_name_or_number_typed_in_another_way_is_hidden(self):
        own = rows.personal_values({"name": "Sunita Ramesh Patil", "phone_number": "020-2544 1234",
                                    "group_og5bx85/Full_name_of_the_head_of_the_household": "सुनीता पाटील"})
        for text in ("Sunita Patil", "ramesh", "987 654 3210", "98765.43210", "1234.5678.9012", "+91 98765-43210",
                     "00919876543210", "9 8 7 6 5 4 3 2 1 0", "9876 / 543210", "4321,8765,9012", "4321, 8765, 9012", "98765,43210", "02025441234", "सुनीता"):
            self.assertFalse(rows.masked(text, "comment", own).replace(rows.HIDDEN, "").strip(), text)
        self.assertEqual(rows.masked("सुनीताचा मुलगा", "comment", own), "[hidden]चा मुलगा")

    def test_ordinary_words_days_and_numbers_stay(self):
        own = rows.personal_values({"name": "Sunita Om Patil", "phone_number": "9876543210"})
        for text in ("Patilwada", "Om", "No space / 2 rooms / 300 sq ft", "2026-01-05, 2026-02-06", "8/1/2026 and 9/2/2026",
                     "1,20,000", "12, 13, 14, 15, 16, 17", "5000 20000"):
            self.assertEqual(rows.masked(text, "comment", own), text)

    def visited(self, *projects, **row):
        """The row after `projects`' monitoring visits, newest first, as the mastersheet and then the plugin's rule leave it."""
        made = [{"project": project, "date": DAY(2026, 2, 9 - number)} for number, project in enumerate(projects)]
        found = dict({"mon_visits": len(made), "mon_last": "2026-02-09", "mon_stage": "Completed", "mon_in_use": "Yes",
                      "mon_satisfied": "Yes", "mon_repair": "No", "in_use": "Yes", "visits_total": len(made) + 1,
                      "visit:Monitoring Form": "{} · 2026-02-09".format(len(made))}, **row)
        rows.toilet_visits_only(found, made)
        return found

    def test_only_toilet_visits_fill_the_monitoring_columns(self):
        self.assertEqual(self.visited("MHM"), {"visits_total": 1})
        self.assertEqual(self.visited("", tc_id=4), {"visits_total": 1, "tc_id": 4, "in_use": "Yes"})
        mixed = self.visited("MHM", "OHOT", "OHOT")
        self.assertEqual((mixed["mon_visits"], mixed["visit:Monitoring Form"], mixed["visits_total"], mixed["mon_stage"]),
                         (2, "2 · 2026-02-08", 3, "Completed"))
        self.assertEqual(self.visited("OHOT")["mon_visits"], 1)
        self.assertIsNone(self.visited("MHM", visits_total=1)["visits_total"])


@override_settings(QGIS_ENABLED=True)
class HealthInSumsTests(SimpleTestCase):
    def left(self, **row):
        rows.leave_out_health(row)
        return row

    def test_what_is_not_shared_is_not_counted(self):
        found = self.left(mob_attended="Cup Distribution, Maze, Street play", activities=3, mob_last="2026-09-09", Maze="2026-03-01 00:00:00+05:30",
                          **{"Street play": "2026-02-01 ", "Cup Distribution": "2026-09-09", "visit:MHM follow-up": "2 · 2026-09-09",
                             "visit:Water": "1 · 2026-01-01", "visits_total": 3})
        self.assertEqual((found["activities"], found["mob_last"], found["visits_total"]), (2, "2026-03-01", 1))
        found = self.left(mob_attended="MHM Board Game", activities=1, mob_last="2026-09-09", visits_total=2, **{"visit:MHM": "2 · 2026-09-09"})
        self.assertEqual((found["activities"], found["mob_last"], found["visits_total"]), (None, None, None))

    def test_other_houses_stay_as_they_are(self):
        row = dict(mob_attended="Maze", activities=1, mob_last="2026-03-01", visits_total=4, **{"visit:Water": "4 · 2026-01-01"})
        self.assertEqual(self.left(**row), row)


class SlumCase(TestCase):
    """One slum, one GIS member with the starting profile. `data()` answers the route as rows of {column key: value}."""

    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)
        self.profile = columns.starting_profile()
        self.person = make_person("asha.gis", profile=False)
        self.profile.users.add(self.person)
        self.sign_in, self.headers = signed_in(self.person)

    def get(self, address):
        return self.client.get("/qgis/api/" + address, **self.headers)

    def answer(self, query="", slum=None):
        response = self.get("slums/{}/data/{}".format((slum or self.slum).pk, query))
        self.assertEqual(response.status_code, 200, response.content[:300])
        return response.json()

    def data(self, query=""):
        answer = self.answer(query)
        keys = [column["key"] for column in answer["columns"]]
        return {row[0]: dict(zip(keys, row)) for row in answer["rows"]}


class DataRouteTests(SlumCase):
    def test_only_allowed_columns_are_sent(self):
        register(self.slum, "0035", Date_of_survey="2026-01-05")
        self.profile.columns = ["Date_of_survey", "status"]
        self.profile.save()
        answer = self.answer()
        fixed = [column for column in answer["columns"] if column["group"] not in columns.DYNAMIC_GROUPS]
        self.assertEqual([column["key"] for column in fixed],
                         ["house_no", "survey_state", "data_checks", "needs_care", "Date_of_survey", "status"])
        self.assertEqual(fixed[4], {"key": "Date_of_survey", "title": "Date of Survey", "group": "rhs", "kind": "date"})
        self.assertEqual(answer["rows"][0][:5], ["35", "Surveyed", None, False, "2026-01-05"])
        self.assertEqual((answer["households"], answer["unregistered"], answer["personal"]), (1, 0, False))

    def test_an_unoccupied_house_names_its_parent(self):
        register(self.slum, "35")
        register(self.slum, "36", Type_of_structure_occupancy="Unoccupied house", Parent_household_number="0035")
        register(self.slum, "37", Type_of_structure_occupancy="Locked house", Parent_household_number=0)
        self.assertEqual({number: row["Parent_household_number"] for number, row in self.data().items()}, {"35": None, "36": "35", "37": None})

    def test_only_the_wanted_groups(self):
        found = {column["group"] for column in self.answer("?groups=rhs,mhm,nonsense")["columns"]}
        self.assertEqual(found, {"", "rhs"})

    def test_no_registration_row_is_sent_and_needs_care(self):
        ToiletConstruction.objects.create(slum=self.slum, household_number="12", agreement_date=DAY(2026, 1, 1))
        register(self.slum, "7")
        answer = self.answer()
        row = self.data()["12"]
        self.assertEqual((row["survey_state"], row["needs_care"]), ("Not surveyed", True))
        self.assertIn("No registration", row["data_checks"])
        self.assertEqual((answer["households"], answer["unregistered"]), (1, 1))

    def test_no_mastersheet_permission_is_refused(self):
        person = make_person("ravi.gis", profile=False, mastersheet=False)
        self.profile.users.add(person)
        _, headers = signed_in(person)
        response = self.client.get("/qgis/api/slums/{}/data/".format(self.slum.pk), **headers)
        self.assertEqual((response.status_code, response.json()), (403, {"error": "not_allowed"}))

    def test_unreadable_value_is_kept_and_counted(self):
        register(self.slum, "7", **{"group_el9cl08/House_area_in_sq_ft": "abt 300"})
        answer = self.answer("?groups=rhs")
        self.assertEqual(answer["as_typed"], {"0": {"group_el9cl08/House_area_in_sq_ft": "abt 300"}})
        self.assertEqual(answer["unreadable"], 1)
        self.assertIsNone(self.data()["7"]["group_el9cl08/House_area_in_sq_ft"])

    def test_marathi_text_is_unchanged(self):
        register(self.slum, "7", **{"group_el9cl08/Type_of_structure_of_the_house": "पक्के घर"})
        self.assertEqual(self.data()["7"]["group_el9cl08/Type_of_structure_of_the_house"], "पक्के घर")

    def test_number_used_twice_and_open_report_need_care(self):
        for number in ("7", "8"):
            register(self.slum, number)
        draw(self.slum, "7")
        draw(self.slum, "07")
        ProblemReport.objects.create(slum=self.slum, house_number="008", kind="other", sent_on=self.sign_in.created_on)
        found = self.data()
        self.assertEqual([found[number]["data_checks"] for number in ("7", "8")],
                         ["House number used twice", "A problem report is open"])
        self.assertTrue(found["7"]["needs_care"] and found["8"]["needs_care"])

    def test_download_is_recorded_without_values(self):
        register(self.slum, "7")
        self.answer("?groups=rhs")
        download = Download.objects.get()
        self.assertEqual((download.kind, download.groups, download.rows, download.has_personal), ("data", ["rhs"], 1, False))
        self.assertEqual(Activity.objects.get(kind="download").detail,
                         {"what": "data", "groups": ["rhs"], "rows": 1, "personal": False})

    def test_value_of(self):
        register(self.slum, "0035", **{"group_el9cl08/Number_of_household_members": 4.0, "Date_of_survey": "2026-01-05"})
        SBMUpload.objects.create(slum=self.slum, household_number="35", name="MARKER", photo_uploaded=True)
        self.assertEqual(rows.value_of(self.slum, "35", "group_el9cl08/Number_of_household_members"), (True, "4"))
        self.assertEqual(rows.value_of(self.slum, "035", "Date_of_survey"), (True, "2026-01-05"))
        self.assertEqual(rows.value_of(self.slum, "35", "photo_uploaded"), (True, "Yes"))
        self.assertEqual(rows.value_of(self.slum, "35", "name"), (False, ""))
        self.assertEqual(rows.value_of(self.slum, "99", "Date_of_survey"), (False, ""))


@override_settings(QGIS_ENABLED=True)
class BusyTests(TransactionTestCase):
    def test_second_build_at_once_is_busy(self):
        self.assert_one_at_a_time(busy.HOUSEHOLDS, "slums/{slum}/data/", "cities/{city}/slums/")

    def test_second_comparison_of_a_city_at_once_is_busy(self):
        self.assert_one_at_a_time(busy.CITY_GAPS, "cities/{city}/slums/", "slums/{slum}/data/")

    def assert_one_at_a_time(self, place, address, other_address):
        city = make_city()
        slum = make_slum(city)
        address, other_address = ("/qgis/api/" + text.format(slum=slum.pk, city=city.pk) for text in (address, other_address))
        person = make_person("asha.gis")
        _, headers = signed_in(person)
        held, done = threading.Event(), threading.Event()

        def hold():
            with busy.building(place):
                held.set()
                done.wait(20)
            connection.close()

        other = threading.Thread(target=hold)
        other.start()
        try:
            self.assertTrue(held.wait(20))
            response = self.client.get(address, **headers)
            self.assertEqual((response.status_code, response.json()), (429, {"error": "busy", "retry_after": 3}))
            self.assertEqual(self.client.get(other_address, **headers).status_code, 200)
        finally:
            done.set()
            other.join()
        self.assertEqual(self.client.get(address, **headers).status_code, 200)
