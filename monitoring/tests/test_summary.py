from monitoring import cycles
from monitoring.services import book, summary
from monitoring.tests.support import DAY, ListCase

FLOOR = DAY(2026, 11, 21)
CYCLE = cycles.cycle_of(DAY(2026, 12, 10))


class GroupingTests(ListCase):
    def houses(self, **kwargs):
        entries = summary.entries_for(kwargs.pop("cycle", CYCLE), FLOOR, kwargs.pop("ids", None), kwargs.pop("show_all", False))
        return summary.households(entries, kwargs.pop("cycle", CYCLE))

    def test_a_house_is_in_one_group_by_its_exact_phases(self):
        self.sample()
        self.put("hh-9", "p1", DAY(2026, 12, 12))
        self.put("hh-9", "p3", DAY(2026, 12, 13))
        combos = {house["number"]: house["combo"] for house in self.houses()}
        self.assertEqual(combos, {"12": "p1+p2", "14": "p1", "7": "p2", "9": "p1+p3"})
        self.assertEqual(summary.counts(self.houses()), {"p1": 1, "p2": 1, "p1+p2": 1, "p1+p3": 1})

    def test_an_earlier_cycle_is_carried_forward_and_marked_inside_the_combination(self):
        self.put("hh-5", "p1", DAY(2026, 12, 4))
        self.put("hh-5", "p2", DAY(2026, 12, 12))
        house = self.houses()[0]
        self.assertEqual((house["combo"], house["carried"]), ("p1+p2", ["p1"]))
        self.assertTrue(house["phases"][0]["carried"])
        self.assertFalse(house["phases"][1]["carried"])

    def test_a_later_cycle_is_not_listed_in_an_earlier_view(self):
        self.put("hh-5", "p1", DAY(2026, 12, 23))
        self.assertEqual(self.houses(), [])

    def test_done_entries_are_fetched_only_with_show_all(self):
        self.sample()
        self.assertEqual(len(self.houses()), 3)
        self.assertEqual({house["number"] for house in self.houses(show_all=True)}, {"12", "14", "7", "20"})

    def test_shown_splits_to_monitor_from_monitored(self):
        self.sample()
        houses = self.houses(show_all=True)
        self.assertEqual({h["number"] for h in summary.shown(houses)}, {"12", "14", "7", "20"})
        self.assertEqual({h["number"] for h in summary.shown(houses, "both")}, {"12", "14", "7", "20"})
        self.assertEqual({h["number"] for h in summary.shown(houses, "todo")}, {"12", "14", "7"})
        self.assertEqual({h["number"] for h in summary.shown(houses, "done")}, {"20"})

    def test_a_monitored_house_matches_the_phase_filter_by_its_phases(self):
        self.sample()
        houses = self.houses(show_all=True)
        self.assertEqual({h["number"] for h in summary.narrowed(houses, phase="p1")}, {"12", "14", "20"})
        self.assertEqual({h["number"] for h in summary.narrowed(houses, phase="p2")}, {"12", "7"})

    def test_phase_rows_say_their_status(self):
        self.put("hh-30", "p1", DAY(2026, 12, 8), state="ok", visit_day=DAY(2026, 12, 12))
        self.put("hh-30", "p2", DAY(2026, 12, 9))
        self.put("hh-30", "p3", DAY(2026, 12, 9), state="waiting")
        house = self.houses(show_all=True)[0]
        self.assertEqual([row["status"] for row in house["phases"]], ["Monitored 12 Dec", "Not monitored", "Visit waiting for check"])

    def test_cancelled_or_left_entries_are_not_listed(self):
        self.put("hh-5", "p1", DAY(2026, 12, 8), is_current=False)
        self.assertEqual(self.houses(), [])

    def test_changed_dates_come_first(self):
        self.sample()
        self.put("hh-99", "p1", DAY(2026, 12, 18), changed=True, previous_given=DAY(2026, 12, 8))
        self.assertEqual(self.houses()[0]["number"], "99")

    def test_filters(self):
        self.sample()
        houses = self.houses()
        self.assertEqual({h["number"] for h in summary.narrowed(houses, phase="p2")}, {"12", "7"})
        self.assertEqual({h["number"] for h in summary.narrowed(houses, carried=True)}, {"7"})
        self.assertEqual({h["number"] for h in summary.narrowed(houses, number="14")}, {"14"})
        self.assertEqual(summary.narrowed(houses, flagged=True), [])

    def test_houses_sort_naturally(self):
        for number in ("101", "12", "415A", "9"):
            self.put("hh-" + number, "p1", DAY(2026, 12, 8))
        self.assertEqual([house["number"] for house in self.houses()], ["9", "12", "101", "415A"])

    def test_city_rows_count_houses_not_phases(self):
        self.sample()
        self.put("hh-30", "p1", DAY(2026, 12, 8), state="ok")
        self.put("hh-30", "p2", DAY(2026, 12, 9), state="ok")
        row = summary.by_city(self.houses(show_all=True))[0]
        self.assertEqual((row["remaining"], row["monitored"], row["carried"]), (3, 2, 1))
        self.assertNotIn("done", row)

    def test_slum_rows_hold_both_lists_and_count_both_kinds(self):
        self.sample()
        slum = summary.by_slum(self.houses(show_all=True))[0]
        self.assertEqual((slum["remaining"], slum["monitored"]), (3, 1))
        self.assertEqual(([h["number"] for h in slum["houses"]], [h["number"] for h in slum["monitored_houses"]]), (["7", "12", "14"], ["20"]))
        self.assertEqual(summary.by_slum(self.houses(show_all=True), "done")[0]["houses"], [])
        self.assertEqual(summary.by_slum(self.houses(show_all=True), "todo")[0]["monitored_houses"], [])


class WorkbookTests(ListCase):
    def test_excel_has_a_row_per_house_with_phases_remaining_and_a_guarded_formula(self):
        from io import BytesIO

        from openpyxl import load_workbook
        self.sample()
        self.put("hh-=1", "p1", DAY(2026, 12, 8), number="=1+1")
        entries = summary.entries_for(CYCLE, FLOOR)
        houses = summary.households(entries, CYCLE)
        name, content, mime = book.workbook("Thane", CYCLE, houses, DAY(2026, 12, 22))
        self.assertEqual(name, "monitoring-thane-6-20-dec-2026.xlsx")
        sheet = load_workbook(BytesIO(content))["Remaining"]
        rows = [[cell.value for cell in row] for row in sheet.iter_rows()]
        self.assertEqual(rows[0][3], "Phases remaining")
        by_number = {row[2]: row for row in rows[1:]}
        self.assertEqual(by_number["12"][3], "P1+P2")
        self.assertEqual(by_number["7"][5], "P2")
        self.assertEqual(by_number["'=1+1"][3], "P1")
        self.assertNotIn("20", by_number)
        summary_sheet = load_workbook(BytesIO(content))["Summary"]
        self.assertEqual(summary_sheet["D1"].value, "P1")
        self.assertNotIn("done", [cell.value for cell in summary_sheet[1]])

    def test_the_view_workbook_lists_monitored_houses_with_a_status(self):
        from io import BytesIO

        from openpyxl import load_workbook
        self.sample()
        houses = summary.households(summary.entries_for(CYCLE, FLOOR, None, True), CYCLE)
        name, content, mime = book.workbook("Thane", CYCLE, houses, DAY(2026, 12, 22), everything=True)
        rows = [[cell.value for cell in row] for row in load_workbook(BytesIO(content))["This view"].iter_rows()]
        self.assertEqual(rows[0][-1], "Status per phase")
        by_number = {row[2]: row for row in rows[1:]}
        self.assertEqual(by_number["20"][-1], "P1 Monitored")
        self.assertEqual(by_number["20"][4], "P1 11 Dec")
        self.assertEqual(by_number["12"][-1], "P1 Not monitored; P2 Not monitored")

    def test_an_empty_list_still_gives_a_workbook(self):
        from io import BytesIO

        from openpyxl import load_workbook
        name, content, mime = book.workbook("Thane", CYCLE, [], DAY(2026, 12, 22))
        self.assertEqual(load_workbook(BytesIO(content))["Summary"]["A2"].value, "Nothing remaining")
