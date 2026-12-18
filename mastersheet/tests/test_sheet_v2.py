"""Mastersheet v2 rework: MHM and mobilisation sections, AVNI form sections, one-click downloads."""

import datetime
import io

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import SimpleTestCase
from django.utils import timezone
from openpyxl import load_workbook

from mastersheet.models import ToiletConstruction
from mastersheet.sheet import build, checks, columns, forms, mhm, select
from mastersheet.tests.test_sheet import AJAX, SheetCase
from survey.models import Answer, Concept, Record

DAY = datetime.date


def moment(day):
    return timezone.make_aware(datetime.datetime(day.year, day.month, day.day, 10))


class CupRuleTests(SimpleTestCase):
    rule = mhm.Rule()

    def test_two_yes_in_a_row_finish_and_three_no_take_the_cup_back(self):
        self.assertEqual(mhm.verdict(["Yes", "Yes"], self.rule), "done")
        self.assertIsNone(mhm.verdict(["Yes", "No", "Yes"], self.rule))
        self.assertEqual(mhm.verdict(["No", "Yes", "No", "No"], self.rule), "stop")
        self.assertEqual(mhm.verdict([None, "", "Yes", "Yes"], self.rule), "done", "blank answers are skipped")

    def test_member_status(self):
        today = DAY(2026, 6, 1)
        self.assertEqual(mhm.member_status(None, [], self.rule, today), "")
        self.assertEqual(mhm.member_status(DAY(2026, 5, 20), [], self.rule, today), mhm.NEEDED)
        self.assertEqual(mhm.member_status(DAY(2026, 3, 1), [], self.rule, today), mhm.OVERDUE)
        self.assertEqual(mhm.member_status(DAY(2026, 3, 1), [(DAY(2026, 4, 1), "No")] * 3, self.rule, today),
                         mhm.TAKE_BACK)

    def test_a_house_shows_its_most_urgent_member(self):
        self.assertEqual(mhm.most_urgent([mhm.DONE, mhm.OVERDUE, ""], self.rule), mhm.OVERDUE)
        self.assertEqual(mhm.most_urgent(["", ""], self.rule), "")


class FormCellTests(SimpleTestCase):
    def test_photos_are_counted_not_linked(self):
        self.assertEqual(forms.shown(["Yes", "https://x/1.jpg", DAY(2026, 1, 2)]), "Yes, 2026-01-02; 1 photo")
        self.assertEqual(forms.shown(["https://x/1.jpg", "https://x/2.jpg"]), "2 photos")

    def test_member_forms_name_their_subject(self):
        self.assertEqual(forms.form_name("Family Member", "Menstrual hygiene", "", "enrolment"),
                         "Menstrual hygiene enrolment (Family Member)")
        self.assertEqual(forms.form_name("Household", "", "Monitoring Form", "encounter"), "Monitoring Form")


class LayoutTests(SimpleTestCase):
    def test_every_check_belongs_to_a_section(self):
        self.assertEqual({key for key, _, _ in checks.CHECKS}, set(checks.SECTION_OF))

    def test_priority_tabs_come_first(self):
        self.assertEqual([key for key, _, _ in columns.TABS][:5], ["overview", "rhs", "toilet", "mhm", "mobilisation"])

    def test_overview_shows_the_data_verification_column(self):
        self.assertIn("verification", [col["data"] for col in columns.OVERVIEW_COLUMNS])

    def test_all_rows_on_one_screen(self):
        self.assertEqual(select.window({"length": "-1"}), (0, select.MAX_PAGE))
        self.assertEqual(select.window({}), (0, 100))


class MhmSheetTests(SheetCase):
    def setUp(self):
        super().setUp()
        enrolment = self.member_record("enrolment", "enr-1", when=moment(DAY(2026, 1, 1)))
        given = Concept.objects.create(key="cup-given", name=mhm.CUP_GIVEN)
        Answer.objects.create(record=enrolment, question=given, value_date=moment(DAY(2026, 1, 1)))
        used = Concept.objects.create(key="cup-used", name=mhm.CUP_QUESTION)
        for number, day in enumerate((DAY(2026, 2, 1), DAY(2026, 3, 1), DAY(2026, 4, 1))):
            visit = self.member_record("program_encounter", "fu-%d" % number, encounter_type=mhm.FOLLOW_UP,
                                       when=moment(day))
            Answer.objects.create(record=visit, question=used, value_text="No")

    def member_record(self, kind, uuid, encounter_type="", when=None):
        return Record.objects.create(
            provider="avni", kind=kind, external_id=uuid, subject_external_id="member-1", subject_type=mhm.MEMBER,
            program=mhm.PROGRAM, encounter_type=encounter_type, slum=self.slum, city=self.city,
            household_number="42", record_datetime=when,
        )

    def test_three_no_answers_put_the_cup_back_on_the_row_and_in_the_checks(self):
        members = mhm.members_of(self.slum.id, today=DAY(2026, 4, 10))
        self.assertEqual(members["member-1"]["status"], mhm.TAKE_BACK)
        self.assertEqual(len(members["member-1"]["followups"]), 3)
        row = build.build(self.slum.id)["rows"][0]
        self.assertEqual(row["mhm_cup_status"], mhm.TAKE_BACK)
        self.assertEqual(row["mhm_last_answers"], "0 Yes, 1 No")
        self.assertIn("cup_take_back", row["checks"])
        self.assertIn("Cup to take back", row["check_titles"])

    def test_form_catalog_lists_the_follow_up_and_its_section_carries_the_answers(self):
        catalog = forms.catalog(self.slum.id)
        follow_up = [item for item in catalog if item["encounter_type"] == mhm.FOLLOW_UP][0]
        self.assertEqual((follow_up["visits"], follow_up["houses"]), (3, 1))
        section = forms.section(self.slum.id, follow_up)
        cells = section["values"]["42"]
        prefix = "form:" + follow_up["key"] + ":"
        self.assertEqual(cells[prefix + "visits"], 3)
        self.assertEqual(cells[prefix + "last"], "2026-04-01")
        self.assertIn("No", cells.values())

    def test_form_section_endpoint_and_grid(self):
        self.client.force_login(self.boss)
        data = self.client.get("/mastersheet/sheet/data/", {"slum": self.slum.id}, **AJAX).json()
        key = [item["key"] for item in data["forms"] if item["name"].startswith(mhm.FOLLOW_UP)][0]
        found = self.client.get("/mastersheet/sheet/form/", {"slum": self.slum.id, "key": key}, **AJAX)
        self.assertEqual(found.status_code, 200)
        visits_key = "form:" + key + ":visits"
        self.assertIn(visits_key, [col["data"] for col in found.json()["group"]["columns"]])
        page = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "forms": [key],
                                                      "keys": ["Household_number", visits_key]}).json()
        self.assertEqual(page["data"][0][visits_key], 3)
        missing = self.client.get("/mastersheet/sheet/form/", {"slum": self.slum.id, "key": "nope"}, **AJAX)
        self.assertEqual(missing.status_code, 404)


class MobilisationCheckTests(SheetCase):
    def test_no_mobilisation_check_waits_for_the_slum_to_have_mobilisation_data(self):
        row = build.build(self.slum.id)["rows"][0]
        self.assertNotIn("no_mobilisation", row["checks"], "this slum has no mobilisation data at all")
        self.assertEqual(checks.row_checks(dict(row, activities=0)).count("no_mobilisation"), 1)


class DownloadTests(SheetCase):
    def export(self, **body):
        body.setdefault("slum", self.slum.id)
        return self.client.post("/mastersheet/sheet/export/", body)

    def book(self, response):
        self.assertEqual(response.status_code, 200)
        return load_workbook(io.BytesIO(response.content), read_only=True)

    def test_old_export_permission_still_downloads(self):
        content_type = ContentType.objects.get_for_model(ToiletConstruction)
        legacy, _ = Permission.objects.get_or_create(codename="can_export_mastersheet", content_type=content_type,
                                                     defaults={"name": "Can export mastersheet"})
        person = self.user("old-exporter", "city:Thane")
        person.user_permissions.add(legacy)
        self.client.force_login(person)
        self.assertEqual(self.export(grid="all").status_code, 200)

    def test_one_file_has_a_sheet_per_section(self):
        self.client.force_login(self.boss)
        names = self.book(self.export(grid="workbook")).sheetnames
        for name in ("About", "Overview", "RHS", "Toilet", "MHM", "Mobilisation", "Monitoring", "Data checks",
                     "Challans", "Accounts by phase", "Members"):
            self.assertIn(name, names)

    def test_flagged_download_names_the_checks_first(self):
        self.client.force_login(self.boss)
        sheet = self.book(self.export(grid="flagged")).active
        rows = list(sheet.iter_rows(values_only=True))
        self.assertEqual(rows[0][:2], ("House", "Needs a look"))
        self.assertEqual(rows[1][0], "42")
        self.assertIn("Monitoring due", rows[1][1])

    def test_all_download_has_every_household(self):
        self.client.force_login(self.boss)
        rows = list(self.book(self.export(grid="all")).active.iter_rows(values_only=True))
        self.assertEqual(len(rows), 2)

    def test_every_download_sits_in_the_one_menu_at_the_top(self):
        self.client.force_login(self.boss)
        html = self.client.get("/mastersheet/sheet/").content.decode("utf-8")
        menu = html[html.index('id="ms-download"'):html.index('id="ms-actions"')]
        for kind in ("view", "flagged", "all", "workbook", "accounts", "challans", "members", "gis"):
            self.assertIn('data-export="{}"'.format(kind), menu)
        self.assertEqual(html.count("data-export="), 8, "no download anywhere else on the page")
        self.assertNotIn('data-action="gis"', html)
        self.assertNotIn("ms-account-export", html)

    def test_the_view_download_keeps_the_monitoring_filter(self):
        self.client.force_login(self.boss)
        rows = lambda **extra: list(self.book(self.export(grid="households", **extra)).active.iter_rows(values_only=True))
        self.assertEqual(len(rows(monitor="p2:open")), 2, "house 42: phase 2 given, not monitored")
        self.assertEqual(len(rows(monitor="p1:open")), 1, "only the header")

    def test_typed_formulas_are_written_as_text(self):
        from mastersheet.sheet_views import cell
        self.assertEqual(cell("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(cell(["a", "b"]), "a, b")
