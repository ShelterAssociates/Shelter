from invoices import bills, compose
from invoices.models import CheckRequest
from invoices.tests.support import DAY
from invoices.tests.test_checks import CheckCase, TODAY
from mastersheet.models import ToiletConstruction
from verification.models import AGREEMENT, CHALLAN_HOUSE, Item, MONITORING
from verification.services import monitoring


class MonitoringHoldTests(CheckCase):
    """Challan 123 (Phase 1, houses 415 and 416) is verified; whether a visit covers each house is what is tested."""

    monitoring_done = False

    def setUp(self):
        super().setUp()
        for uuid, number in (("hh-1", "415"), ("hh-2", "416")):
            Item.objects.filter(kind=AGREEMENT, record_uuid=uuid).update(info={"phases": {"p1": "2026-12-05"}})

    def visit(self, house, uuid, phases=("p1",), day="2026-12-06", status="verified"):
        return Item.objects.create(kind=MONITORING, slum=self.slum, city=self.city, record_uuid=uuid, household_uuid=house,
                                   status=status, fingerprint="f", facts={"day": day, "phases": list(phases)})

    def group(self):
        return [g for g in compose.ready(self.city, self.vendor, TODAY) if g["challan"]["uuid"] == "ch-1"][0]

    def test_a_verified_challan_with_no_visits_waits_and_says_who_acts(self):
        group = self.group()
        self.assertEqual(group["state"], "waiting")
        self.assertEqual(group["waiting_codes"].count("A31"), 2)
        self.assertIn("House 415: no Phase 1 monitoring visit yet", group["waiting"][0])

    def test_it_is_ready_once_every_house_has_a_visit(self):
        self.visit("hh-1", "v-1")
        self.visit("hh-2", "v-2")
        self.assertEqual(self.group()["state"], "ready")

    def test_one_house_without_a_visit_holds_the_challan(self):
        self.visit("hh-1", "v-1")
        group = self.group()
        self.assertEqual((group["state"], group["waiting_codes"]), ("waiting", ["A31"]))
        self.assertIn("416", group["waiting"][0])

    def test_a_visit_waiting_for_its_own_check_is_enough(self):
        self.visit("hh-1", "v-1", status="waiting")
        self.visit("hh-2", "v-2", status="waiting")
        self.assertEqual(self.group()["state"], "ready")

    def test_a_visit_before_the_material_was_given_does_not_count(self):
        self.visit("hh-1", "v-1", day="2026-12-01")
        self.visit("hh-2", "v-2")
        self.assertEqual(self.group()["state"], "waiting")

    def test_a_visit_for_another_phase_does_not_count(self):
        self.visit("hh-1", "v-1", phases=("p2",))
        self.visit("hh-2", "v-2")
        self.assertEqual(self.group()["state"], "waiting")

    def test_a_written_off_house_needs_no_visit(self):
        Item.objects.filter(record_uuid="ch-1").update(phase="p1")
        for uuid, number in (("hh-1", "415"), ("hh-2", "416")):
            Item.objects.filter(kind=CHALLAN_HOUSE, record_uuid="ch-1", household_uuid=uuid).update(household_number=number)

        def houses(**rows):
            ToiletConstruction.objects.all().delete()
            for number, (status, uuid) in rows.items():
                ToiletConstruction.objects.create(slum=self.slum, household_number=number.strip("h"), status=status,
                                                  written_off_uuid=uuid, phase_one_material_date=DAY(2026, 12, 5))

        challan = Item.objects.get(kind="challan", record_uuid="ch-1")
        houses(h415=("4", "entry-1"))       # a new agreement after the write-off: monitored again
        self.assertEqual(self.group()["waiting_codes"].count("A31"), 2)
        houses(h415=("7", "entry-1"), h416=("7", "entry-2"))
        self.assertEqual((self.group()["state"], monitoring.unmonitored_on_challan(challan)), ("ready", []))
        self.assertNotIn("A31", {remark.code for remark in bills.build(self.form(), self.accounts_user(), today=TODAY)["remarks"]})
        houses(h0415=("7", None))           # an old write-off; it can not be deleted again
        self.assertEqual(self.group()["waiting_codes"], ["A31"], "only house 416 needs its visit")
        self.assertEqual(monitoring.unmonitored_on_challan(challan), ["416"])

    def test_the_bill_cannot_be_entered_with_an_unmonitored_house(self):
        draft = bills.build(self.form(), self.accounts_user(), today=TODAY)
        self.assertIn("A31", {remark.code for remark in draft["remarks"] if remark.kind == "stop"})

    def test_the_stop_names_the_houses_for_the_card(self):
        from invoices import api
        ids = {key: pk for key, pk in __import__("invoices.sources", fromlist=["x"]).paper_ids(self.slum.id).items()}
        data = api.group_json(self.group(), ids, {})
        self.assertEqual([p["kind"] for p in data["papers"]], ["monitoring", "monitoring"])
        self.assertIn("No monitoring visit for 2 houses", [b["text"] for b in data["blocks"]])

    def test_ask_the_data_team_makes_a_monitoring_request_that_closes_with_the_visit(self):
        from invoices import requests
        line = Item.objects.get(kind=CHALLAN_HOUSE, record_uuid="ch-1", household_uuid="hh-2")
        line.phase = "p1"
        line.save()
        asked = requests.ask_check(self.accounts_user(), line.pk, None, CheckRequest.MONITORING)
        self.assertEqual(asked.what, "Monitoring visit needed for Phase 1 of house 416")
        self.assertEqual(requests.ask_check(self.accounts_user(), line.pk, None, CheckRequest.MONITORING).pk, asked.pk)
        requests.close_checks()
        asked.refresh_from_db()
        self.assertIsNone(asked.closed_on)
        self.visit("hh-2", "v-2")
        requests.close_checks()
        asked.refresh_from_db()
        self.assertIsNotNone(asked.closed_on)

    def test_a_monitoring_request_is_only_for_a_house_line(self):
        from invoices import requests
        agreement = Item.objects.get(kind=AGREEMENT, record_uuid="hh-1")
        with self.assertRaises(bills.Refused):
            requests.ask_check(self.accounts_user(), agreement.pk, None, CheckRequest.MONITORING)


class MonitoringFixTests(MonitoringHoldTests):
    def test_a_phase_given_before_the_start_day_is_not_held(self):
        Item.objects.filter(kind=AGREEMENT, record_uuid="hh-1").update(info={"phases": {"p1": "2026-11-30"}})
        self.visit("hh-2", "v-2")
        self.assertEqual(self.group()["state"], "ready")

    def test_a_sent_back_visit_says_so(self):
        self.visit("hh-1", "v-1", status="rejected")
        self.visit("hh-2", "v-2")
        group = self.group()
        self.assertIn("its Phase 1 visit was sent back", group["waiting"][0])

    def test_an_entered_bill_can_still_be_changed_when_a_visit_goes_missing_later(self):
        self.visit("hh-1", "v-1")
        visit = self.visit("hh-2", "v-2")
        draft = bills.build(self.form(), self.accounts_user(), today=TODAY)
        bill, _ = bills.save(self.form(bill_total=str(draft["figures"].system_total)), self.accounts_user(), finish=True, today=TODAY)
        Item.objects.filter(pk=visit.pk).update(status="rejected")
        found = bills.build(self.form(version=bill.version, bill_total=str(draft["figures"].system_total)),
                            self.accounts_user(), bill, TODAY)["remarks"]
        a31 = [r for r in found if r.code == "A31"]
        self.assertEqual([r.kind for r in a31], ["remark"])
        bills.save(self.form(version=bill.version, bill_total=str(draft["figures"].system_total)), self.accounts_user(), bill,
                   today=TODAY)

    def test_a_house_on_another_bill_does_not_hold_the_rest(self):
        from decimal import Decimal as D
        from invoices.models import Invoice, InvoiceHouse, InvoiceLine
        self.visit("hh-2", "v-2")
        bill = Invoice.objects.create(vendor=self.vendor, bill_number="OLD/1", bill_date=DAY(2026, 12, 6), created_by=self.admin,
                                      modified_by=self.admin, status="entered")
        for material in (self.bricks, self.cement):
            line = InvoiceLine.objects.create(invoice=bill, material=material, slum=self.slum, phase="p1", source="challan",
                                              rate=D("1"), gst_percent=D("0"))
            InvoiceHouse.objects.create(line=line, slum=self.slum, household_number="415", material=material, phase="p1",
                                        quantity=D("1"), qty_source="avni")
        group = self.group()
        self.assertEqual(group["state"], "ready", group["waiting"])

    def test_a_monitoring_request_on_a_withdrawn_line_closes(self):
        from invoices import requests
        line = Item.objects.get(kind=CHALLAN_HOUSE, record_uuid="ch-1", household_uuid="hh-2")
        Item.objects.filter(pk=line.pk).update(phase="p1")
        asked = requests.ask_check(self.accounts_user(), line.pk, None, CheckRequest.MONITORING)
        Item.objects.filter(pk=line.pk).update(status="withdrawn")
        requests.close_checks()
        asked.refresh_from_db()
        self.assertIsNotNone(asked.closed_on)

    def test_a_monitoring_request_closes_when_the_tasks_list_is_read(self):
        from invoices import requests
        line = Item.objects.get(kind=CHALLAN_HOUSE, record_uuid="ch-1", household_uuid="hh-2")
        Item.objects.filter(pk=line.pk).update(phase="p1")
        asked = requests.ask_check(self.accounts_user(), line.pk, None, CheckRequest.MONITORING)
        self.visit("hh-2", "v-2")
        self.assertEqual(requests.open_checks_for(self.admin), [])
        asked.refresh_from_db()
        self.assertIsNotNone(asked.closed_on)

    def test_a_septic_tank_line_cannot_ask_for_a_visit(self):
        from invoices import requests
        line = Item.objects.get(kind=CHALLAN_HOUSE, record_uuid="ch-1", household_uuid="hh-2")
        Item.objects.filter(pk=line.pk).update(phase="st")
        with self.assertRaises(bills.Refused):
            requests.ask_check(self.accounts_user(), line.pk, None, CheckRequest.MONITORING)


class CheckNowFlagTests(CheckCase):
    def test_check_now_is_offered_to_the_accounts_level_group_only(self):
        from django.contrib.auth.models import Group
        from invoices.views import can_check_challans
        from verification.management.commands.seed_verification import seed
        seed()
        accounts = self.accounts_user()
        accounts.groups.add(Group.objects.get(name="Account"))
        self.assertTrue(can_check_challans(accounts, self.city.id))
        self.assertFalse(can_check_challans(self.admin, self.city.id), "a superuser outside Accounts")
