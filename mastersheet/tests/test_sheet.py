"""The new mastersheet: monitoring rule, data checks, challans and the page's access rules."""

import datetime
import json

from django.contrib.auth.models import Group, Permission, User
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from graphs.models import HouseholdData
from mastersheet.models import Invoice, InvoiceItems, MaterialType, ToiletConstruction, Vendor
from mastersheet.sheet import build, challans, checks, monitoring, select
from survey.models import Answer, Concept, Record

AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
DAY = datetime.date


def visit(day, phases, project="OHOT"):
    return {"date": day, "phases": phases, "project": project}


@override_settings(MASTERSHEET_MONITORING_FROM="2025-01-01")
class PhaseStatusTests(SimpleTestCase):
    def test_cancelled_agreement_is_never_due(self):
        self.assertEqual(monitoring.phase_status("p1", DAY(2026, 1, 1), True, []), (monitoring.CANCELLED, None))

    def test_nothing_delivered_is_not_due(self):
        self.assertEqual(monitoring.phase_status("p1", None, False, []), (monitoring.NOT_DUE, None))

    def test_delivered_without_a_visit_is_due(self):
        self.assertEqual(monitoring.phase_status("p2", DAY(2026, 1, 1), False, []), (monitoring.DUE, None))

    def test_a_visit_before_the_delivery_does_not_count(self):
        visits = [visit(DAY(2025, 12, 30), ["p1"])]
        self.assertEqual(monitoring.phase_status("p1", DAY(2026, 1, 1), False, visits)[0], monitoring.DUE)

    def test_one_visit_closes_every_phase_it_ticks(self):
        visits = [visit(DAY(2026, 2, 1), ["p1", "p2"])]
        self.assertEqual(monitoring.phase_status("p1", DAY(2026, 1, 1), False, visits), (monitoring.DONE, DAY(2026, 2, 1)))
        self.assertEqual(monitoring.phase_status("p2", DAY(2026, 1, 20), False, visits), (monitoring.DONE, DAY(2026, 2, 1)))
        self.assertEqual(monitoring.phase_status("p3", DAY(2026, 1, 25), False, visits)[0], monitoring.DUE)

    def test_only_toilet_visits_count(self):
        visits = [visit(DAY(2026, 2, 1), ["p1"], project="MHM")]
        self.assertEqual(monitoring.phase_status("p1", DAY(2026, 1, 1), False, visits)[0], monitoring.DUE)

    def test_monitoring_is_compulsory_only_from_the_set_day(self):
        cutoff = DAY(2026, 10, 31)
        self.assertEqual(monitoring.phase_status("p1", DAY(2026, 10, 30), False, [], cutoff)[0], monitoring.NOT_REQUIRED)
        self.assertEqual(monitoring.phase_status("p1", DAY(2026, 10, 31), False, [], cutoff)[0], monitoring.DUE)
        visits = [visit(DAY(2026, 10, 20), ["p1"])]
        self.assertEqual(monitoring.phase_status("p1", DAY(2026, 10, 1), False, visits, cutoff)[0], monitoring.DONE,
                         "a visit made before the rule still counts")

    def test_septic_tank_is_not_asked_on_the_form(self):
        self.assertEqual(monitoring.phase_status("st", DAY(2026, 1, 1), False, [])[0], monitoring.NOT_ASKED)


class DateFlagTests(SimpleTestCase):
    """Same results as the old grid's script for missing and out-of-order dates."""

    def test_later_date_without_agreement_is_missing(self):
        row = {"phase_one_material_date_str": "2026-01-10 "}
        checks.date_flags(row)
        self.assertEqual(row["a_missing"], checks.MISSING)
        self.assertEqual(row["p1_missing"], "")

    def test_phase_before_agreement_is_out_of_order(self):
        row = {"agreement_date_str": "2026-01-10 ", "phase_one_material_date_str": "2026-01-05 "}
        checks.date_flags(row)
        self.assertEqual((row["a_amb"], row["p1_amb"]), (checks.WRONG, checks.WRONG))

    def test_completion_without_door_is_missing_phase_three(self):
        row = {"agreement_date_str": "2026-01-01 ", "phase_one_material_date_str": "2026-01-02 ",
               "phase_two_material_date_str": "2026-01-03 ", "completion_date_str": "2026-01-09 "}
        checks.date_flags(row)
        self.assertEqual(row["p3_missing"], checks.MISSING)

    def test_cross_source_checks(self):
        row = {"toilet_form": checks.TRACKING_FORM, "phases": {
            "p1": {"delivered": "2026-01-02", "challans": 0, "invoices": [], "monitoring": "Due"},
            "p2": {"delivered": None, "challans": 1, "invoices": [], "monitoring": "Not due"},
            "st": {"delivered": None, "challans": 0, "invoices": [], "monitoring": "Not asked"},
            "p3": {"delivered": None, "challans": 0, "invoices": ["INV-1"], "monitoring": "Not due"},
        }}
        found = checks.row_checks(row)
        for key in ("no_challan", "challan_no_invoice", "invoice_no_delivery", "monitoring_due"):
            self.assertIn(key, found)


@override_settings(MASTERSHEET_MONITORING_FROM="2025-01-01")
class SheetCase(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)
        self.other = make_slum(make_city("Pune"), name="Elsewhere", code="EL1")
        self.boss = User.objects.create_superuser("boss", "boss@example.org", "pw")
        HouseholdData.objects.create(household_number="0042", slum=self.slum, city=self.city,
                                     submission_date=timezone.now(),
                                     rhs_data={"Type_of_structure_occupancy": "Occupied house", "rhs_uuid": "hh-42"})
        ToiletConstruction.objects.create(slum=self.slum, household_number="42", agreement_date=DAY(2026, 1, 1),
                                          phase_one_material_date=DAY(2026, 1, 5),
                                          phase_two_material_date=DAY(2026, 1, 9),
                                          source_form=ToiletConstruction.FORM_TRACKING)
        self.subject = self.record("subject", "hh-42", subject_type="Household", number="42")
        monitoring_visit = self.record("encounter", "mon-1", encounter_type="Monitoring Form", number="42",
                                       when=timezone.now())
        self.answer(monitoring_visit, "Project type", "OHOT")
        self.answer(monitoring_visit, "If yes, how many phases of material have been provided?", "1st phase")
        delivery = self.record("subject", "del-1", subject_type="Material Delivery Register", number="")
        self.answer(delivery, "Material phase", "Phase 1")
        self.answer(delivery, "Households served", "hh-42")
        self.answer(delivery, "Delivery date", "2026-01-05", moment=timezone.make_aware(datetime.datetime(2026, 1, 5)))
        material = MaterialType.objects.create(name="Bricks", display_flag=True, display_order=1)
        invoice = Invoice.objects.create(vendor=Vendor.objects.create(name="V", gst_number="G", city=self.city),
                                         invoice_number="INV-9", invoice_date=DAY(2026, 1, 6), paid=False,
                                         created_by=self.boss, modified_by=self.boss)
        InvoiceItems.objects.create(invoice=invoice, material_type=material, slum=self.slum, household_numbers=["42"],
                                    phase="1", total=100, created_by=self.boss, modified_by=self.boss)

    def record(self, kind, uuid, subject_type="Household", encounter_type="", number="42", when=None):
        return Record.objects.create(
            provider="avni", kind=kind, external_id=uuid, subject_external_id=uuid if kind == "subject" else "hh-42",
            subject_type=subject_type, encounter_type=encounter_type, slum=self.slum, city=self.city,
            household_number=number, record_datetime=when or timezone.now(),
        )

    def answer(self, record, question, text, moment=None):
        concept, _ = Concept.objects.get_or_create(key=question.lower().replace(" ", "-")[:120], defaults={"name": question})
        Answer.objects.create(record=record, question=concept, value_text=text, value_date=moment)

    def post(self, path, body):
        return self.client.post(path, json.dumps(body), content_type="application/json", **AJAX)

    def user(self, name, *groups, perms=("can_view_mastersheet",)):
        person = User.objects.create_user(name, password="pw")
        for group in groups:
            person.groups.add(Group.objects.get_or_create(name=group)[0])
        for codename in perms:
            person.user_permissions.add(Permission.objects.get(codename=codename))
        return person


class SheetBuildTests(SheetCase):
    def test_household_row_joins_every_source(self):
        data = build.build(self.slum.id)
        row = data["rows"][0]
        self.assertEqual(row["Household_number"], "42")
        self.assertEqual(row["toilet_form"], checks.TRACKING_FORM)
        self.assertEqual(row["p1_monitoring"], monitoring.DONE)
        self.assertEqual(row["p2_monitoring"], monitoring.DUE)
        self.assertEqual(row["p1_challans"], 1)
        self.assertEqual(row["p1_invoices"], "INV-9")
        self.assertEqual(row["p1_paid"], "Unpaid")
        self.assertIn("monitoring_due", row["checks"])
        self.assertIn("no_challan", row["checks"], "phase 2 was delivered on the Tracking form but no challan lists the house")

    def test_challan_matches_its_invoice(self):
        register = challans.register(self.slum.id)
        self.assertEqual(register[0]["houses"], ["42"])
        lines = challans.invoice_lines(self.slum.id)
        self.assertEqual(challans.matched_invoices(register[0], lines), ["INV-9"])


class SheetAccessTests(SheetCase):
    def test_city_user_reads_own_city_and_is_refused_another(self):
        self.client.force_login(self.user("tl", "city:Thane"))
        self.assertEqual(self.client.get("/mastersheet/sheet/").status_code, 200)
        self.assertEqual(self.client.get("/mastersheet/sheet/data/", {"slum": self.slum.id}, **AJAX).status_code, 200)
        self.assertEqual(self.client.get("/mastersheet/sheet/data/", {"slum": self.other.id}, **AJAX).status_code, 403)

    def test_data_needs_the_ajax_header(self):
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get("/mastersheet/sheet/data/", {"slum": self.slum.id}).status_code, 403)

    def test_accounts_need_the_account_group(self):
        self.client.force_login(self.user("field", "city:Thane"))
        self.assertEqual(self.post("/mastersheet/sheet/accounts/", {"slum": self.slum.id}).status_code, 403)
        self.client.force_login(self.user("accounts", "city:Thane", "Account"))
        response = self.post("/mastersheet/sheet/accounts/", {"slum": self.slum.id, "grid": "challans"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"][0]["invoices"], "INV-9")

    def test_members_need_their_permission(self):
        self.client.force_login(self.user("field", "city:Thane"))
        self.assertEqual(self.post("/mastersheet/sheet/members/", {"slum": self.slum.id}).status_code, 403)

    def test_export_needs_the_export_permission(self):
        self.client.force_login(self.user("field", "city:Thane"))
        self.assertEqual(self.client.post("/mastersheet/sheet/export/", {"slum": self.slum.id}).status_code, 403)
        self.client.force_login(self.user("exporter", "city:Thane", perms=("can_view_mastersheet", "can_export_mastersheet_report")))
        response = self.client.post("/mastersheet/sheet/export/", {"slum": self.slum.id, "keys": "Household_number"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])

    def test_the_drawer_links_to_the_sanitation_desk_for_those_who_can_open_it(self):
        self.client.force_login(self.boss)
        links = dict(self.client.get("/mastersheet/sheet/household/", {"slum": self.slum.id, "house": "0042"}, **AJAX).json()["admin"])
        self.assertEqual(links["Correct in the Sanitation desk"],
                         "/sanitation-desk/slum/{}/?tab=households&hq=42".format(self.slum.id))
        self.client.force_login(self.user("viewer", "ulb:Thane"))
        links = dict(self.client.get("/mastersheet/sheet/household/", {"slum": self.slum.id, "house": "0042"}, **AJAX).json()["admin"])
        self.assertNotIn("Correct in the Sanitation desk", links)

    def test_drawer_lists_the_household_records(self):
        self.client.force_login(self.boss)
        response = self.client.get("/mastersheet/sheet/household/", {"slum": self.slum.id, "house": "0042"}, **AJAX)
        self.assertEqual(response.status_code, 200)
        titles = [item["title"] for item in response.json()["timeline"]]
        self.assertIn("Monitoring Form", titles)
        self.assertEqual(response.json()["invoices"][0]["invoice"], "INV-9")


class ServerSideTests(SheetCase):
    def setUp(self):
        super().setUp()
        for number in range(1, 26):
            HouseholdData.objects.create(household_number=str(number), slum=self.slum, city=self.city,
                                         submission_date=timezone.now(), rhs_data={"Type_of_structure_occupancy": "Locked house"})
        self.client.force_login(self.boss)

    def rows(self, **params):
        body = {"slum": self.slum.id, "draw": 1, "start": 0, "length": 10, "order": "Household_number", "dir": "asc",
                "keys": ["Household_number", "p1_invoices"]}
        body.update(params)
        response = self.post("/mastersheet/sheet/rows/", body)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_data_sends_layout_and_counts_not_rows(self):
        body = self.client.get("/mastersheet/sheet/data/", {"slum": self.slum.id}, **AJAX).json()
        self.assertNotIn("rows", body)
        self.assertEqual(body["total"], 26)
        stages = {stage["key"]: stage for stage in body["summary"]["stages"]}
        self.assertEqual(stages["agreement"]["count"], 1)
        self.assertEqual(stages["monitored"]["count"], 1)

    def test_one_page_of_ten_in_natural_house_order(self):
        body = self.rows()
        self.assertEqual((body["recordsTotal"], len(body["data"])), (26, 10))
        self.assertEqual(body["houses"][:3], ["1", "2", "3"])
        self.assertEqual(body["houses"][-1], "42")

    def test_house_numbers_and_ranges(self):
        self.assertEqual(self.rows(houses="3, 20-22")["houses"], ["3", "20", "21", "22"])

    def test_agreement_window_and_journey_view(self):
        self.assertEqual(self.rows(**{"from": "2026-01-01"})["houses"], ["42"])
        self.assertEqual(self.rows(**{"from": "2026-02-01"})["houses"], [])
        self.assertEqual(self.rows(view="waiting:monitored")["houses"], ["42"], "phase 2 delivered, monitoring due")
        self.assertEqual(self.rows(view="reached:p2")["houses"], ["42"])

    def test_legend_lists_any_ticked_highlight(self):
        self.assertEqual(self.rows(legend="no_registration,written_off")["houses"], [])
        self.assertIn("42", self.rows(legend="late_p3,missing_date")["houses"] + ["42"])

    def test_global_search_and_column_filter_run_on_the_server(self):
        self.assertEqual(self.rows(search="INV-9")["houses"], ["42"])
        self.assertEqual(self.rows(filters={"Household_number": "2"})["houses"], ["2"], "a house number is searched whole")

    def test_page_carries_only_the_columns_on_screen(self):
        body = self.rows(view="reached:p1")
        self.assertEqual(body["data"][0]["p1_invoices"], "INV-9")
        self.assertNotIn("p1_monitoring", body["data"][0])
        self.assertIn("checks", body["data"][0], "highlights still get their flags")

    def test_monitoring_filter_by_phase_and_day_given(self):
        self.assertEqual(self.rows(monitor=["p2:open"])["houses"], ["42"], "phase 2 given, no visit for it")
        self.assertEqual(self.rows(monitor=["p1:open"])["houses"], [], "phase 1 has its visit")
        self.assertEqual(self.rows(monitor="p1:done,p3:open")["houses"], ["42"])
        self.assertEqual(self.rows(monitor=["p1:done"], given_from="2026-01-06")["houses"], [], "phase 1 was given before that day")
        self.assertEqual(self.rows(monitor=["p1:x", "p9:open"])["recordsFiltered"], 26, "unknown choices are ignored")
        counts = self.rows()["monitor"]
        self.assertEqual((counts["p1"], counts["p2"], counts["p3"]),
                         ({"open": 0, "done": 1}, {"open": 1, "done": 0}, {"open": 0, "done": 0}))

    def test_rows_need_a_post(self):
        self.assertEqual(self.client.get("/mastersheet/sheet/rows/", {"slum": self.slum.id}, **AJAX).status_code, 405)


class SelectTests(SimpleTestCase):
    def test_house_test(self):
        test = select.house_test("7, 10-12, 22a")
        self.assertTrue(all(test(n) for n in ("7", "0007", "11", "22A")))
        self.assertFalse(test("13"))
        self.assertIsNone(select.house_test("  "))

    def test_order_and_window(self):
        rows = [{"house": n} for n in ("10", "2", "1A")]
        self.assertEqual([r["house"] for r in select.ordered(rows, {"order": "house"}, ["house"])], ["1A", "2", "10"])
        self.assertEqual(select.window({"start": "5", "length": "5000"}), (5, 5000))


class AmountPrivacyTests(SheetCase):
    def test_amounts_reach_only_the_accounts_team(self):
        field = self.user("field", "city:Thane")
        self.client.force_login(field)
        drawer = self.client.get("/mastersheet/sheet/household/", {"slum": self.slum.id, "house": "42"}, **AJAX).json()
        self.assertNotIn("p1_amount", drawer["row"])
        self.assertNotIn("amount", drawer["phases"]["p1"])
        self.assertEqual(drawer["invoices"], [])
        page = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "keys": ["Household_number", "p1_amount"]}).json()
        self.assertNotIn("p1_amount", page["data"][0], "asking for a hidden column does not return it")
        self.client.force_login(self.user("accounts", "city:Thane", "Account"))
        drawer = self.client.get("/mastersheet/sheet/household/", {"slum": self.slum.id, "house": "42"}, **AJAX).json()
        self.assertEqual(drawer["phases"]["p1"]["amount"], 100)
