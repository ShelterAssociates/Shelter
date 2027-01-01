"""The new mastersheet on shifted, extra and written-off houses: columns, badge, checks, tiles, search and downloads."""

import datetime
import io
import json
from unittest import mock

from django.test import SimpleTestCase
from django.utils import timezone
from openpyxl import load_workbook

from mastersheet.models import ToiletConstruction
from mastersheet.sheet import build, legacy, select
from mastersheet.tests.test_not_given import DAY, TRACKING, NotGivenCase
from survey.models import Answer

MOMENT = lambda *day: timezone.make_aware(datetime.datetime(*day, 12))
BRICKS, CEMENT = "Number of bricks given", "Number of cement bags given"


def came_from(*givers, day="2026-10-05", phase="Phase 1", shifted_on="2026-10-20"):
    return json.dumps({"v": 1, "ph": {phase: {"d": day, "src": [{"u": "hh-" + n, "n": n, "sd": shifted_on} for n in givers]}}})


def extra(*listed):
    return json.dumps({"v": 1, "list": [{"on": day, "d": day, "items": items, "qty": qty, "vendors": vendors}
                                        for day, items, qty, vendors in listed]})


class SearchTests(SimpleTestCase):
    rows = [{"Household_number": number, "mobile": mobile} for number, mobile in (
        ("43", "9800000001"), ("143", "9843000000"), ("430", "1"), ("43A", "2"), ("12", "98431"))]
    keys = ["Household_number", "mobile"]

    def found(self, **params):
        return [row["Household_number"] for row in select.ordered(self.rows, params, self.keys)]

    def test_a_house_number_finds_only_that_house(self):
        for typed in ("43", "043", " 43 ", "0043"):
            self.assertEqual(self.found(search=typed), ["43"], typed)
            self.assertEqual(self.found(filters={"Household_number": typed}), ["43"], typed)
        self.assertEqual(self.found(search="43a"), ["43A"])
        self.assertEqual(self.found(filters={"Household_number": "43, 12"}), ["43", "12"])
        self.assertEqual(self.found(filters={"Household_number": "4"}), [])

    def test_digits_that_are_no_house_are_looked_for_in_the_other_columns(self):
        self.assertEqual(self.found(search="984"), ["143", "12"])
        self.assertEqual(self.found(search="14"), [], "143 is another house")

    def test_a_list_of_houses_is_searched_whole_too(self):
        rows = [{"houses": "43, 12", "comment": ""}, {"houses": "143, 430", "comment": ""}, {"houses": "9", "comment": "for 43"}]
        self.assertEqual(select.ordered(rows, {"search": "43"}, ["houses", "comment"]), rows[:1])
        self.assertEqual(select.ordered(rows, {"filters": {"houses": "430"}}, ["houses", "comment"]), rows[1:2])


class ExtraSheetCase(NotGivenCase):
    def setUp(self):
        super().setUp()
        self.toilet("161", completion_date=None, status="5", phase_two_material_date=None, phase_three_material_date=None,
                    source_form=TRACKING)
        self.visit = self.tracking_visit("161", ["Bricks", "Cement"])
        self.count(BRICKS, 130)
        self.answer(self.visit, "Shifted material (locked)", came_from("43"))

    def count(self, question, number):
        self.answer(self.visit, question, "")
        Answer.objects.filter(record=self.visit, question__name=question).update(value_number=number)

    def gives(self, number, *houses, where="Yes, Within the Slum"):
        """A house whose Tracking entry says its Phase 1 went to these houses; the sync leaves the toilet row's columns empty."""
        self.toilet(number, completion_date=None, status="5", phase_one_material_date=DAY(2026, 10, 5), phase_two_material_date=None,
                    phase_three_material_date=None, source_form=TRACKING)
        entry = self.tracking_visit(number, ["Bricks", "Cement"])
        self.answer(entry, "Is the material is shifted ?", where)
        self.answer(entry, "Phase 1 delivery date (latest)", "x", moment=MOMENT(2026, 10, 5))
        self.answer(entry, "Date material shifted", "x", moment=MOMENT(2026, 10, 20))
        for house in houses:
            self.record("subject", "hh-" + house, number=house)
            self.answer(entry, "Phase 1 material shifted to", "hh-" + house)
        return entry

    def add_extra(self):
        self.answer(self.visit, "Phase 1 extra deliveries", extra(
            ("2026-12-09", ["Bricks", "Cement"], {BRICKS: 40, CEMENT: 2}, ["Krupa"]),
            ("2026-12-12", ["Bricks", "Sanala"], {BRICKS: 25}, ["Navkar", "Omkar"])))

    def sheet(self):
        self.data = build.sheet(self.slum.id, fresh=True)
        return {row["Household_number"]: row for row in self.data["rows"]}


class ColumnTests(ExtraSheetCase):
    def test_a_receiver_says_from_where_and_what_came_on_top(self):
        self.add_extra()
        row = self.sheet()["161"]
        self.assertEqual(row["received_from"], "43 (Phase 1)")
        self.assertEqual(row["extra_material"], "09 Dec 2026: Bricks 40, Cement 2 (Krupa); 12 Dec 2026: Bricks 25, Sanala (Navkar, Omkar)")
        self.assertEqual(row["material_total"], "Bricks 130 + 40 + 25 = 195, Cement 2")

    def test_only_one_delivery(self):
        self.answer(self.visit, "Phase 1 extra deliveries", extra(("2026-12-09", ["Bricks"], {BRICKS: 40}, ["Krupa"])))
        self.assertEqual(self.sheet()["161"]["material_total"], "Bricks 130 + 40 = 170")

    def test_text_that_cannot_be_read_shows_nothing(self):
        self.answer(self.visit, "Phase 1 extra deliveries", "{broken")
        row = self.sheet()["161"]
        self.assertFalse({"extra_material", "material_total"} & set(row))

    def test_a_shift_known_only_from_the_toilet_row(self):
        Answer.objects.filter(record=self.visit, question__name="Shifted material (locked)").delete()
        self.toilet("43", completion_date=None, p1_material_shifted_to="0161", p2_material_shifted_to="161")
        rows = self.sheet()
        self.assertEqual(rows["161"]["received_from"], "43 (Phase 1, Phase 2)")
        self.assertEqual(rows["43"]["shifted_to"], "161 (Phase 1, Phase 2)")

    def test_a_shift_on_the_giving_houses_tracking_form(self):
        Answer.objects.filter(record=self.visit, question__name="Shifted material (locked)").delete()
        self.gives("43", "161")
        rows = self.sheet()
        self.assertEqual((rows["43"]["shifted_to"], rows["161"]["received_from"]), ("161 (Phase 1)", "43 (Phase 1)"))
        self.assertNotIn("no_challan", rows["43"]["checks"])
        self.assertNotIn("no_challan", rows["161"]["checks"])

    def test_material_that_left_the_slum(self):
        self.gives("43", where="Yes, Outside the Slum")
        self.assertEqual(self.sheet()["43"]["shifted_to"], "outside the slum (Phase 1)")

    def test_new_material_after_the_shift_is_the_houses_own(self):
        entry = self.gives("43", "161")
        Answer.objects.filter(record=entry, question__name="Phase 1 delivery date (latest)").delete()
        self.answer(entry, "Phase 1 delivery date (latest)", "x", moment=MOMENT(2026, 10, 25))
        self.assertFalse(self.sheet()["43"].get("shifted_to"))

    def test_a_house_without_any_of_it_has_none_of_the_columns_filled(self):
        self.toilet("51")
        self.assertFalse({"received_from", "shifted_to", "extra_material", "material_total", "received_phases"}
                         & (set(self.sheet()["51"]) | set(self.sheet()["42"])))

    def test_the_columns_are_on_the_toilet_and_accounts_tabs_and_in_the_downloads(self):
        self.add_extra()
        self.sheet()
        titles = ("Shifted to", "Received from", "Extra material", "Material total")
        group, = [g for g in self.data["groups"] if g["key"] == "progress"]
        self.assertTrue(set(titles) <= {col["title"] for col in group["columns"]})
        self.client.force_login(self.boss)
        accounts = self.post("/mastersheet/sheet/accounts/", {"slum": self.slum.id, "grid": "accounts"}).json()
        self.assertTrue(set(titles) <= {col["title"] for col in accounts["columns"]})
        row, = [row for row in accounts["data"] if row["Household_number"] == "161"]
        self.assertEqual((row["received_from"], row["material_total"]), ("43 (Phase 1)", "Bricks 130 + 40 + 25 = 195, Cement 2"))
        response = self.client.post("/mastersheet/sheet/export/", {"slum": self.slum.id, "grid": "workbook"})
        book = load_workbook(io.BytesIO(response.content))
        for name in ("Toilet", "Accounts by phase"):
            header, *rows = book[name].iter_rows(values_only=True)
            self.assertTrue(set(titles) <= set(header), name)
            line, = [row for row in rows if row[0] == "161"]
            self.assertEqual(line[header.index("Material total")], "Bricks 130 + 40 + 25 = 195, Cement 2", name)

    def test_the_drawer_knows_which_phase_came_from_another_house(self):
        self.sheet()
        self.client.force_login(self.boss)
        found = self.client.get("/mastersheet/sheet/household/", {"slum": self.slum.id, "house": "161"},
                                HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        self.assertEqual((found["phases"]["p1"]["received"], found["phases"]["p2"]["received"]), (True, False))
        self.assertEqual(found["row"]["received_from"], "43 (Phase 1)")


class CheckTests(ExtraSheetCase):
    def test_a_completed_house_with_its_dates_only_on_the_form_is_not_late(self):
        self.toilet("50", phase_one_material_date=None, phase_two_material_date=None, phase_three_material_date=None)
        entry = self.record("program_encounter", "dr-50", number="50", encounter_type="Daily Reporting")
        for question in ("Date on which bricks are given", "Date on which Tiles are given", "Date on which door is given"):
            self.answer(entry, question, "2026-10-05", moment=timezone.now())
        row = self.sheet()["50"]
        self.assertFalse(row.get("late") or row.get("not_given"), row.get("not_given"))

    def checks_of(self, number):
        return self.sheet()[number]["checks"]

    def test_a_receiver_is_not_missing_a_challan(self):
        self.assertNotIn("no_challan", self.checks_of("161"))
        Answer.objects.filter(record=self.visit, question__name="Shifted material (locked)").delete()
        self.assertIn("no_challan", self.checks_of("161"))

    def test_another_phase_of_a_receiver_still_is(self):
        ToiletConstruction.objects.filter(household_number="161").update(phase_two_material_date=DAY(2026, 10, 9))
        self.assertIn("no_challan", self.checks_of("161"))

    def test_the_giving_house_is_not_missing_the_challan_that_moved_with_the_material(self):
        self.gives("43", "161")
        self.assertNotIn("no_challan", self.checks_of("43"))

    def test_late_is_counted_from_the_day_of_the_shift(self):
        today = datetime.date.today()
        ToiletConstruction.objects.filter(household_number="161").update(phase_one_material_date=today - datetime.timedelta(days=40))
        for days, late in ((3, False), (20, True)):
            Answer.objects.filter(record=self.visit, question__name="Shifted material (locked)").delete()
            self.answer(self.visit, "Shifted material (locked)", came_from("43", shifted_on=str(today - datetime.timedelta(days=days))))
            row = self.sheet()["161"]
            self.assertEqual(("late_p2" in row["checks"], bool(row.get("late"))), (late, late), days)

    def test_the_original_date_before_the_agreement_is_no_mistake(self):
        ToiletConstruction.objects.filter(household_number="161").update(agreement_date=DAY(2026, 10, 18))
        self.assertNotIn("date_order", self.checks_of("161"))
        Answer.objects.filter(record=self.visit, question__name="Shifted material (locked)").delete()
        self.assertIn("date_order", self.checks_of("161"))


class WrittenOffTests(ExtraSheetCase):
    def setUp(self):
        super().setUp()
        given = datetime.date.today() - datetime.timedelta(days=30)
        for number, uuid in (("77", None), ("78", "entry-78")):         # an old write-off, and one from Avni
            self.toilet(number, completion_date=None, phase_one_material_date=given, phase_two_material_date=None,
                        phase_three_material_date=None, source_form=TRACKING, status="7", written_off_uuid=uuid)

    def test_no_late_no_challan_and_no_visit_asked(self):
        rows = self.sheet()
        for number in ("77", "78"):
            row = rows[number]
            self.assertEqual(row["status"], "Written-off")
            self.assertIn("written_off", row["checks"])
            self.assertFalse({"no_challan", "late_p2", "monitoring_due"} & set(row["checks"]), number)
            self.assertFalse(row.get("late") or row.get("delay_flag"), number)
            self.assertEqual(row["p1_monitoring"], "Not required")

    def test_written_off_houses_old_and_new_are_not_in_the_agreements_tile_nor_in_its_list(self):
        rows = self.sheet()
        stage, = [stage for stage in select.summary(self.data["rows"], [])["stages"] if stage["key"] == "agreement"]
        self.assertEqual((stage["count"], self.data["impact"]["agreement"]), (len(rows) - 2, len(rows) - 2))
        self.client.force_login(self.boss)
        listed = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "view": "reached:agreement"}).json()
        self.assertEqual((listed["recordsFiltered"], {"77", "78"} & set(listed["houses"])), (stage["count"], set()))
        self.assertEqual(self.data["impact"]["p1"], len(rows), "what it got still counts as given")

    def test_the_old_page_colours_only_the_old_write_off(self):
        rows = legacy.toilet_rows(self.slum.id)
        self.assertEqual((rows["77"]["delay_flag"], rows["78"]["delay_flag"]), ("#f2f29f", ""))

    def test_the_old_page_works_before_the_column_is_there(self):
        with mock.patch("mastersheet.sheet.legacy.has_column", return_value=False):
            self.assertEqual(legacy.toilet_rows(self.slum.id)["77"]["delay_flag"], "#f2f29f")
