"""Regressions found in review: mobilisation dates, member forms, form columns, odd requests, Excel headings."""

import datetime
import io

from django.utils import timezone
from openpyxl import load_workbook

from mastersheet import sheet_views
from mastersheet.models import ActivityType, CommunityMobilization, CommunityMobilizationActivityAttendance
from mastersheet.sheet import build, forms
from mastersheet.tests.test_sheet import AJAX, SheetCase
from survey.models import Record


class MobilisationDateTests(SheetCase):
    def test_a_house_in_both_mobilisation_tables_builds_and_keeps_a_day(self):
        kind = ActivityType.objects.create(name="Meeting", key="m", display_flag=True, display_order=1)
        CommunityMobilization.objects.create(slum=self.slum, household_number=["42"], activity_type=kind,
                                             activity_date=datetime.date(2026, 1, 1))
        CommunityMobilizationActivityAttendance.objects.create(
            activity_type=kind, date_of_activity=timezone.now(), household_number="42", slum=self.slum, city=self.city,
            males_attended_activity=1, females_attended_activity=1, other_gender_attended_activity=0,
            girls_attended_activity=0, boys_attended_activity=0)
        details = build.activity_details(self.slum.id)
        self.assertEqual(details["42"]["last"], timezone.localtime(timezone.now()).date())


class MemberFormTests(SheetCase):
    def setUp(self):
        super().setUp()
        record = Record.objects.create(
            provider="avni", kind="program_encounter", external_id="mf-1", subject_external_id="member-1",
            subject_type="Family Member", program="Menstrual hygiene", encounter_type="Menstrual hygiene Follow-up",
            slum=self.slum, city=self.city, household_number="42", record_datetime=timezone.now())
        self.answer(record, "Member mobile number", "9876543210")
        self.key = [item for item in forms.catalog(self.slum.id) if "Menstrual" in item["name"]][0]["key"]

    def offered(self):
        data = self.client.get("/mastersheet/sheet/data/", {"slum": self.slum.id}, **AJAX).json()
        return [item["key"] for item in data["forms"]]

    def test_a_viewer_without_the_members_permission_never_gets_member_forms(self):
        viewer = self.user("viewer", "city:Thane", perms=("can_view_mastersheet", "can_export_mastersheet_report"))
        self.client.force_login(viewer)
        self.assertNotIn(self.key, self.offered())
        self.assertEqual(self.client.get("/mastersheet/sheet/form/", {"slum": self.slum.id, "key": self.key},
                                         **AJAX).status_code, 404)
        body = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "forms": [self.key], "start": 0,
                                                      "length": 10, "keys": ["Household_number"]}).json()
        self.assertFalse([key for row in body["data"] for key in row if key.startswith("form:")])
        response = self.client.post("/mastersheet/sheet/export/", {"slum": self.slum.id, "grid": "all", "forms": self.key})
        book = load_workbook(io.BytesIO(response.content), read_only=True)
        self.assertNotIn("9876543210", [value for row in book.active.iter_rows(values_only=True) for value in row])

    def test_a_members_reader_gets_them(self):
        reader = self.user("reader", "city:Thane", perms=("can_view_mastersheet", "can_view_mastersheet_members"))
        self.client.force_login(reader)
        self.assertIn(self.key, self.offered())


class FormColumnTests(SheetCase):
    def visit(self, uuid, house, answers, when):
        record = Record.objects.create(
            provider="avni", kind="encounter", external_id=uuid, subject_external_id="s-" + house,
            subject_type="Household", encounter_type="Survey X", slum=self.slum, city=self.city,
            household_number=house, record_datetime=when)
        for question, value in answers:
            self.answer(record, question, value)

    def test_an_answer_stays_under_its_question_when_newer_visits_change_the_order(self):
        now = timezone.now()
        self.visit("x1", "42", [("Water source", "Tap")], now - datetime.timedelta(days=3))
        self.visit("x2", "43", [("Has toilet", "No"), ("Water source", "Well")], now - datetime.timedelta(days=2))
        item = [found for found in forms.catalog(self.slum.id) if found["name"] == "Survey X"][0]
        before = forms.section(self.slum.id, item)
        self.visit("x3", "42", [("Has toilet", "Yes")], now)
        after = forms.section(self.slum.id, item)
        titles = lambda section: {column["data"]: column["title"] for column in section["group"]["columns"]}
        for key, title in titles(before).items():
            self.assertEqual(titles(after)[key], title)
        water = [key for key, title in titles(after).items() if title == "Water source"][0]
        self.assertEqual(after["values"]["43"][water], "Well")


class OddRequestTests(SheetCase):
    def test_odd_values_are_ignored_not_a_500(self):
        self.client.force_login(self.boss)
        for body in ({"monitor": 5}, {"monitor": True}, {"given_from": 5, "monitor": ["p1:open"]}, {"legend": 3},
                     {"draw": "x"}):
            body.update(slum=self.slum.id)
            self.assertEqual(self.post("/mastersheet/sheet/rows/", body).status_code, 200, body)


class ExcelHeadingTests(SheetCase):
    def test_a_heading_is_never_a_live_formula(self):
        out = sheet_views.workbook("x", [{"data": "a", "title": '=HYPERLINK("http://x","y")'}], [{"a": "=1+1"}])
        sheet = load_workbook(io.BytesIO(out)).active
        self.assertFalse(any(cell.data_type == "f" for row in sheet.iter_rows() for cell in row))
