"""Completed houses whose material was not given: the rule, the city list, and the new mastersheet's check and column."""

from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from mastersheet.models import Invoice, InvoiceItems, MaterialType, ToiletConstruction, Vendor
from mastersheet.sheet import build, checks, not_given
from mastersheet.tests.test_sheet import DAY, SheetCase
from survey.models import Record

TRACKING = ToiletConstruction.FORM_TRACKING
ALL = {"p1", "p2", "p3"}
FULL = {"p1": ["Bricks", "Cement", "River sand"], "p2": ["Pan", "Tiles", "Other hardware items"]}


def missing(given=ALL, completed=DAY(2026, 12, 1), cancelled=False, written_off=False, shifted_to=None, items=None):
    return not_given.missing(completed, cancelled, written_off, given, shifted_to or {}, items)


class RuleTests(SimpleTestCase):
    def test_everything_given_is_nothing_missing(self):
        self.assertEqual(missing(), [])
        self.assertEqual(missing(items=FULL), [])

    def test_whole_phases_in_order(self):
        self.assertEqual(missing(given=set()), ["Phase 1", "Phase 2", "Phase 3 (door)"])
        self.assertEqual(missing(given={"p1", "p2"}), ["Phase 3 (door)"])

    def test_not_completed_cancelled_or_written_off_is_never_listed(self):
        self.assertEqual(missing(given=set(), completed=None), [])
        self.assertEqual(missing(given=set(), cancelled=True), [])
        self.assertEqual(missing(given=set(), written_off=True), [])

    def test_a_shifted_away_phase_is_left_out(self):
        self.assertEqual(missing(given=set(), shifted_to={"p1": "43"}), ["Phase 2", "Phase 3 (door)"])
        self.assertEqual(missing(items={"p1": ["Cement"]}, shifted_to={"p1": "43"}), [])

    def test_septic_tank_is_never_named(self):
        self.assertFalse([label for label in missing(given=set(), items={}) if "eptic" in label])

    def test_single_items_of_a_tracking_house(self):
        self.assertEqual(missing(items={"p1": ["Cement", "River sand"], "p2": ["Tiles"]}), ["Bricks", "Pan"])
        self.assertEqual(missing(items={"p1": ["Bricks"], "p2": ["Pan"]}), ["Cement", "Sand", "Tiles"])

    def test_any_kind_of_sand_counts(self):
        for kind in ("River sand", "Crush sand", "Fine sand", "Sand"):
            self.assertEqual(missing(items={"p1": ["Bricks", "Cement", kind], "p2": FULL["p2"]}), [], kind)
        self.assertEqual(missing(items={"p1": ["Bricks", "Cement", "Sanala"], "p2": FULL["p2"]}), ["Sand"])

    def test_a_missing_phase_does_not_also_name_its_items(self):
        self.assertEqual(missing(given={"p2", "p3"}, items={"p1": ["Cement"], "p2": FULL["p2"]}), ["Phase 1"])

    def test_a_phase_with_nothing_ticked_says_nothing_about_items(self):
        self.assertEqual(missing(items={"p1": [], "p2": FULL["p2"]}), [])


    def test_everything_on_one_day_is_not_a_missing_phase_two(self):
        self.assertEqual(not_given.missing(DAY(2026, 12, 1), False, False, {"p1", "p3"}, {}, None, True), [])
        self.assertEqual(not_given.missing(DAY(2026, 12, 1), False, False, {"p1"}, {}, None, True), ["Phase 3 (door)"])

    def test_tiles_by_their_size(self):
        self.assertEqual(missing(items={"p1": FULL["p1"], "p2": ["Pan", "12x18 Tiles"]}), [])


class NotGivenCase(SheetCase):
    def toilet(self, number, slum=None, **fields):
        values = dict(agreement_date=DAY(2026, 10, 1), phase_one_material_date=DAY(2026, 10, 5),
                      phase_two_material_date=DAY(2026, 10, 9), phase_three_material_date=DAY(2026, 10, 12),
                      completion_date=DAY(2026, 11, 1), status="6", agreement_cancelled=False)
        values.update(fields)
        return ToiletConstruction.objects.create(slum=slum or self.slum, household_number=number, **values)

    def tracking_visit(self, number, phase_one=(), phase_two=(), uuid=None, when=None, **fields):
        visit = self.record("program_encounter", uuid or "tr-" + number, number=number, when=when,
                            encounter_type="Toilet Material & Construction Tracking")
        for name in phase_one:
            self.answer(visit, "Phase 1 items given", name)
        for name in phase_two:
            self.answer(visit, "Phase 2 items given", name)
        return visit

    def challan(self, uuid, number, phase):
        self.record("subject", "hh-" + number, number=number)
        entry = self.record("subject", uuid, subject_type="Material Delivery Register", number="")
        self.answer(entry, "Material phase", phase)
        self.answer(entry, "Households served", "hh-" + number)

    def bill(self, number, houses, phase="3", material="Door Phase-3"):
        kind = MaterialType.objects.get_or_create(name=material, defaults={"display_flag": True, "display_order": 9})[0]
        bill = Invoice.objects.create(vendor=Vendor.objects.first(), invoice_number=number, invoice_date=DAY(2026, 11, 2),
                                      paid=False, created_by=self.boss, modified_by=self.boss)
        InvoiceItems.objects.create(invoice=bill, material_type=kind, slum=self.slum, household_numbers=houses, phase=phase,
                                    total=100, created_by=self.boss, modified_by=self.boss)

    def city_rows(self, since=None):
        return not_given.for_city(self.city, since)

    def found(self, since=None):
        return {row["house"]: row["not_given"] for row in self.city_rows(since)}


class CityListTests(NotGivenCase):
    def test_a_row_carries_what_accounts_need(self):
        self.toilet("0142", phase_three_material_date=None, comment="Door bought by the family")
        self.bill("DR-7", ["142"])
        row, = self.city_rows()
        self.assertEqual({key: row[key] for key in ("slum", "house", "completed", "not_given", "phases", "bills", "comment")}, {
            "slum": self.slum.name, "house": "142", "completed": DAY(2026, 11, 1), "not_given": ["Phase 3 (door)"],
            "phases": ["p3"], "bills": ["DR-7"], "comment": "Door bought by the family"})

    def test_a_house_without_a_completion_date_is_never_listed(self):
        self.toilet("50", completion_date=None, phase_three_material_date=None)
        self.toilet("51", completion_date=None, phase_three_material_date=None, status="5")
        self.assertEqual(self.found(), {})

    def test_cancelled_written_off_and_shifted_are_left_out(self):
        self.toilet("50", phase_three_material_date=None, agreement_cancelled=True)
        cancelled = self.toilet("51", phase_three_material_date=None)
        ToiletConstruction.objects.filter(pk=cancelled.pk).update(status="2")     # saving works the status out again
        self.toilet("52", phase_three_material_date=None, status="7")
        self.toilet("53", phase_three_material_date=None, p3_material_shifted_to="60")
        self.toilet("54", phase_three_material_date=None, agreement_cancelled=None, status=None)
        self.assertEqual(self.found(), {"54": ["Phase 3 (door)"]})

    def test_a_blank_shifted_box_is_not_a_shift(self):
        self.toilet("50", phase_three_material_date=None, p3_material_shifted_to="")
        self.assertEqual(self.found(), {"50": ["Phase 3 (door)"]})

    def test_a_challan_without_a_date_on_the_toilet_counts_as_given(self):
        self.toilet("50", phase_three_material_date=None)
        self.toilet("51", phase_three_material_date=None)
        self.challan("door-50", "50", "Phase 3 (door)")
        self.challan("bricks-51", "51", "Phase 1")
        self.assertEqual(self.found(), {"51": ["Phase 3 (door)"]})

    def test_a_voided_challan_does_not_count(self):
        self.toilet("50", phase_three_material_date=None)
        self.challan("door-50", "50", "Phase 3 (door)")
        Record.objects.filter(external_id="door-50").update(is_voided=True)
        self.assertEqual(self.found(), {"50": ["Phase 3 (door)"]})

    def test_items_are_read_only_from_the_newest_tracking_visit_of_a_tracking_house(self):
        self.toilet("50", source_form=TRACKING)
        self.tracking_visit("50", ["Bricks", "Cement", "River sand"], ["Pan", "Tiles"], uuid="old",
                            when=timezone.now() - timezone.timedelta(days=9))
        self.tracking_visit("50", ["Cement", "Crush sand"], ["Pan", "Tiles"], uuid="new")
        self.toilet("51", source_form=ToiletConstruction.FORM_DAILY_REPORTING)
        self.tracking_visit("51", ["Cement"], ["Pan"])
        self.toilet("52")
        self.toilet("53", source_form=TRACKING)
        self.assertEqual(self.found(), {"50": ["Bricks"]})

    def test_since_counts_the_completion_day_itself(self):
        self.toilet("50", phase_three_material_date=None, completion_date=DAY(2026, 4, 1))
        self.toilet("51", phase_three_material_date=None, completion_date=DAY(2026, 3, 31))
        self.assertEqual(set(self.found(DAY(2026, 4, 1))), {"50"})
        self.assertEqual(set(self.found()), {"50", "51"})

    def test_only_this_city_in_slum_and_house_order(self):
        self.toilet("9", slum=self.other, phase_three_material_date=None)
        for number in ("101", "9", "12A", "12"):
            self.toilet(number, phase_three_material_date=None)
        self.assertEqual([row["house"] for row in self.city_rows()], ["9", "12", "12A", "101"])

    def test_the_same_number_in_two_slums_keeps_its_own_answers(self):
        from avni.tests.support import make_slum
        second = make_slum(self.city, name="Second", code="SE1")
        self.toilet("50", phase_three_material_date=None)
        self.toilet("50", slum=second, phase_three_material_date=None)
        self.bill("DR-7", ["50"])
        self.assertEqual({row["slum"]: row["bills"] for row in self.city_rows()}, {self.slum.name: ["DR-7"], "Second": []})

    def test_the_number_of_queries_does_not_grow_with_the_houses(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.toilet("50", phase_three_material_date=None)
        with CaptureQueriesContext(connection) as one:
            self.city_rows()
        for number in range(60, 80):
            self.toilet(str(number), phase_three_material_date=None)
        with CaptureQueriesContext(connection) as many:
            self.city_rows()
        self.assertEqual(len(one), len(many))


    def test_the_number_of_queries_does_not_grow_with_the_slums(self):
        from avni.tests.support import make_slum
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def queries():
            with CaptureQueriesContext(connection) as found:
                self.city_rows()
            return len(found)
        self.toilet("50", source_form=TRACKING)
        self.tracking_visit("50", ["Cement"], ["Pan"])
        self.challan("bricks-50", "50", "Phase 1")
        before = queries()
        for place in range(6):
            slum = make_slum(self.city, name="Slum {}".format(place), code="S{}".format(place))
            self.toilet("50", slum=slum, source_form=TRACKING)
            visit = self.tracking_visit("50", ["Bricks"], ["Pan"], uuid="tr-{}".format(place))
            Record.objects.filter(pk=visit.pk).update(slum=slum)
        self.assertEqual(len(self.city_rows()), 7)
        self.assertEqual(queries(), before)

    def test_a_date_only_on_the_newest_toilet_form_counts_as_given(self):
        for number in ("50", "51", "52", "53"):
            self.toilet(number, phase_two_material_date=None)
        moment = timezone.now()
        for number, form, question, voided in (
                ("50", "Daily Reporting", "Date on which pan is given", False),
                ("51", "Toilet Material & Construction Tracking", "Phase 2 delivery date (latest)", False),
                ("52", "Daily Reporting", "Date on which Tiles are given", True)):
            visit = self.record("program_encounter", "form-" + number, number="0" + number, encounter_type=form)
            self.answer(visit, question, "2026-10-09", moment=moment)
            Record.objects.filter(pk=visit.pk).update(is_voided=voided)
        old = self.record("program_encounter", "old-53", number="53", encounter_type="Daily Reporting",
                          when=moment - timezone.timedelta(days=5))
        self.answer(old, "Date on which pan is given", "2026-10-09", moment=moment)
        newer = self.record("program_encounter", "new-53", number="53", encounter_type="Daily Reporting")
        self.answer(newer, "Date on which bricks are given", "2026-10-05", moment=moment)
        self.assertEqual(self.found(), {"52": ["Phase 2"], "53": ["Phase 2"]})
        shown = build.sheet(self.slum.id, fresh=True)["rows"]
        self.assertEqual({row["Household_number"] for row in shown if row.get("not_given")}, {"52", "53"})

    def test_a_later_form_with_only_the_completion_takes_nothing_back(self):
        self.toilet("50", phase_one_material_date=None)
        moment = timezone.now()
        first = self.record("program_encounter", "a-50", number="50", encounter_type="Daily Reporting",
                            when=moment - timezone.timedelta(days=5))
        self.answer(first, "Date on which cement is given", "2026-10-05", moment=moment)
        last = self.record("program_encounter", "b-50", number="50", encounter_type="Daily Reporting")
        self.answer(last, "Date on which toilet construction is complete", "2026-11-01", moment=moment)
        self.assertEqual(self.found(), {})

    def test_phase_one_and_door_on_one_day_bring_phase_two(self):
        self.toilet("50", phase_two_material_date=None, phase_three_material_date=DAY(2026, 10, 5))
        self.toilet("51", phase_two_material_date=None)
        self.assertEqual(self.found(), {"51": ["Phase 2"]})

    def test_a_comment_nan_is_empty(self):
        self.toilet("50", phase_three_material_date=None, comment=" NaN ")
        self.toilet("51", phase_three_material_date=None, comment="nana came")
        self.assertEqual([row["comment"] for row in self.city_rows()], ["", "nana came"])

    def test_an_item_received_as_extra_counts_as_given(self):
        self.toilet("50", source_form=TRACKING)
        visit = self.tracking_visit("50", ["Cement", "River sand"], ["Pan", "Tiles"])
        self.assertEqual(self.found(), {"50": ["Bricks"]})
        self.answer(visit, "Phase 1 extra deliveries",
                    '{"v":1,"list":[{"on":"2026-10-20","d":"2026-10-20","items":["Bricks"],"qty":{"Number of bricks given":40},"vendors":["V"]}]}')
        self.assertEqual(self.found(), {})
        shown = build.sheet(self.slum.id, fresh=True)["rows"]
        self.assertFalse([row for row in shown if row.get("not_given")])


class BillTests(NotGivenCase):
    def bills(self):
        return {row["house"]: row["bills"] for row in self.city_rows()}

    def test_only_bills_of_the_missing_phase(self):
        self.toilet("42a", phase_three_material_date=None)
        self.bill("BR-1", ["42A"], phase="1", material="Bricks")
        self.assertEqual(self.bills(), {"42a": []})
        self.bill("DR-7", ["042A"])
        self.bill("DR-8", ["142", "420"])
        self.assertEqual(self.bills(), {"42a": ["DR-7"]})

    def test_an_item_is_matched_to_the_bills_of_that_item(self):
        self.toilet("50", source_form=TRACKING)
        self.tracking_visit("50", ["Cement", "River sand"], ["Pan", "Tiles"])
        self.bill("CE-1", ["50"], phase="1", material="Cement-4 Bags Phase-1")
        self.assertEqual(self.bills(), {"50": []})
        self.bill("BR-1", ["50"], phase="1", material="Bricks-230 Phase-1")
        self.assertEqual(self.bills(), {"50": ["BR-1"]})

    def test_an_old_septic_tank_bill_is_not_a_phase_one_bill(self):
        self.toilet("50", phase_one_material_date=None)
        self.bill("ST-1", ["50"], phase="1", material="2x6 Septic Tank - Small Phase-1")
        self.assertEqual(self.bills(), {"50": []})

    def test_a_placeholder_is_not_a_bill(self):
        for number in ("50", "51", "52"):
            self.toilet(number, phase_three_material_date=None)
        self.bill("no bill-3", ["50"])
        self.bill("DR-7", ["51"])
        Invoice.objects.filter(invoice_number="DR-7").update(vendor=Vendor.objects.create(name="No  Vendor", gst_number="", city=self.city))
        self.bill("DR-8", ["52"])
        self.assertEqual(self.bills(), {"50": [], "51": [], "52": ["DR-8"]})

    def test_a_bill_is_named_once(self):
        self.toilet("50", phase_two_material_date=None)
        self.bill("P-1", ["50"], phase="2", material="Pan Phase-2")
        InvoiceItems.objects.create(invoice=Invoice.objects.get(invoice_number="P-1"), slum=self.slum, phase="2", total=5,
                                    material_type=MaterialType.objects.create(name="Tiles Phase-2", display_flag=True, display_order=10),
                                    household_numbers=["50"], created_by=self.boss, modified_by=self.boss)
        self.assertEqual(self.bills(), {"50": ["P-1"]})


class SheetTests(NotGivenCase):
    def rows(self):
        self.data = build.sheet(self.slum.id, fresh=True)
        return {row["Household_number"]: row for row in self.data["rows"]}

    def test_check_column_and_no_late_flag(self):
        self.toilet("50", phase_three_material_date=None)
        row = self.rows()["50"]
        self.assertEqual(row["not_given"], "Phase 3 (door)")
        self.assertIn("completed_not_given", row["checks"])
        self.assertIn("Completed, material not given", row["check_titles"])
        self.assertFalse(set(row["checks"]) & set(checks.LATE.values()))
        self.assertFalse(row.get("late") or row.get("delay_flag"))
        self.assertEqual({c["key"]: c["count"] for c in self.data["checks"]}["completed_not_given"], 1)

    def test_no_phase_at_all_is_found_although_the_old_flags_skip_it(self):
        self.toilet("50", phase_one_material_date=None, phase_two_material_date=None, phase_three_material_date=None)
        self.assertEqual(self.rows()["50"]["not_given"], "Phase 1, Phase 2, Phase 3 (door)")

    def test_other_rows_are_as_before(self):
        self.toilet("50", completion_date=None, status="5", phase_three_material_date=None)
        self.toilet("51")
        rows = self.rows()
        self.assertIn("late_p3", rows["50"]["checks"])
        self.assertEqual(rows["50"]["late"], "Phase 3 late")
        for number in ("42", "50", "51"):
            self.assertNotIn("not_given", rows[number])
            self.assertNotIn("completed_not_given", rows[number]["checks"])

    def test_the_sheet_and_the_city_list_agree(self):
        self.toilet("50", phase_three_material_date=None)
        self.toilet("51", phase_three_material_date=None, status="7")
        self.toilet("52", phase_three_material_date=None, p3_material_shifted_to="60")
        self.toilet("53", phase_three_material_date=None)
        self.challan("door-53", "53", "Phase 3 (door)")
        self.toilet("54", source_form=TRACKING)
        self.tracking_visit("54", ["Bricks", "Cement"], ["Pan"])
        shown = {number: row["not_given"] for number, row in self.rows().items() if row.get("not_given")}
        self.assertEqual(shown, {"50": "Phase 3 (door)", "54": "Sand, Tiles"})
        self.assertEqual(shown, {number: ", ".join(labels) for number, labels in self.found().items()})

    def test_the_column_is_on_the_overview_the_toilet_tab_and_the_accounts_tab(self):
        self.rows()
        for key in ("overview", "progress"):
            group, = [g for g in self.data["groups"] if g["key"] == key]
            self.assertIn("Not given", [col["title"] for col in group["columns"] if col["data"] == "not_given"], key)

    def test_a_house_with_nothing_but_a_completion_date_is_on_the_accounts_tab(self):
        self.toilet("50", agreement_date=None, phase_one_material_date=None, phase_two_material_date=None,
                    phase_three_material_date=None)
        self.client.force_login(self.boss)
        accounts = self.post("/mastersheet/sheet/accounts/", {"slum": self.slum.id, "grid": "accounts"}).json()
        self.assertIn("50", [row["Household_number"] for row in accounts["data"]])

    def test_the_check_lists_the_houses_and_the_accounts_tab_names_the_material(self):
        self.toilet("50", phase_three_material_date=None)
        self.toilet("51")
        self.client.force_login(self.boss)
        found = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "view": "check:completed_not_given",
                                                       "keys": ["not_given"]}).json()
        self.assertEqual([(row["Household_number"], row["not_given"]) for row in found["data"]], [("50", "Phase 3 (door)")])
        accounts = self.post("/mastersheet/sheet/accounts/", {"slum": self.slum.id, "grid": "accounts"}).json()
        self.assertIn("Not given", [col["title"] for col in accounts["columns"]])
        row, = [row for row in accounts["data"] if row["Household_number"] == "50"]
        self.assertEqual(row["not_given"], "Phase 3 (door)")
        self.assertIn("completed_not_given", row["checks"])


@override_settings(INVOICES_READ_NEW=True)
class NewBillsTests(NotGivenCase):
    def test_old_bills_are_not_read_once_the_new_tables_are_the_source(self):
        self.toilet("50", phase_three_material_date=None)
        self.bill("DR-7", ["50"])
        self.assertEqual([row["bills"] for row in self.city_rows()], [[]])
