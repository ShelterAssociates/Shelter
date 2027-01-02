"""Monitoring: every phase given needs a visit, before Accounts and before a donor."""

import json

from django.urls import reverse
from django.test import override_settings

from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, MONITORING, VERIFIED, CitySetting, Gap, MonitoringLink,
)
from verification.models import Step
from verification import views
from verification.services import decide, monitoring, readiness
from verification.tests.support import DAY, Case, monitoring_visit


class MonitoringCase(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.entry = self.toilet(p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9), completed=DAY(2026, 12, 14), st=DAY(2026, 12, 6))
        self.challan("ch-1", "351", DAY(2026, 12, 5), "Phase 1")
        self.challan("ch-2", "352", DAY(2026, 12, 9), "Phase 2")
        self.factsheet()

    def verify(self, item, user=None):
        decide.verify(user or self.data, item.pk, item.fingerprint, item.step_order,
                      seen=[finding["code"] for finding in item.findings])

    def states(self):
        return {key: entry["state"] for key, entry in monitoring.by_household(self.slum.id, DAY(2026, 12, 1))["hh-42"].items()}


class CoverageTests(MonitoringCase):
    def test_each_phase_given_needs_its_own_visit_and_the_septic_tank_is_not_asked(self):
        self.refresh()
        self.assertEqual(self.states(), {"p1": "missing", "p2": "missing"})
        self.assertEqual(sorted(Gap.objects.filter(kind="no_monitoring").values_list("phase", flat=True)), ["p1", "p2"])

    def test_one_visit_can_cover_two_phases(self):
        monitoring_visit(self, day=DAY(2026, 12, 12), phases=("1st phase", "2nd phase"))
        self.refresh()
        self.assertEqual(self.states(), {"p1": "waiting", "p2": "waiting"})
        self.assertFalse(Gap.objects.filter(kind="no_monitoring", closed_on__isnull=True).exists())

    def test_a_visit_before_the_material_was_given_does_not_count(self):
        monitoring_visit(self, day=DAY(2026, 12, 7), phases=("1st phase", "2nd phase"))
        self.refresh()
        self.assertEqual(self.states(), {"p1": "waiting", "p2": "missing"})
        self.assertIn("S43", {finding["code"] for finding in self.item(MONITORING).findings})

    def test_a_cup_visit_is_not_a_toilet_visit(self):
        monitoring_visit(self, project="MHM")
        self.refresh()
        self.assertFalse(self.item_exists(MONITORING))

    def item_exists(self, kind):
        from verification.models import Item
        return Item.objects.filter(kind=kind).exists()

    def test_a_verified_visit_counts_for_the_donor_and_a_rejected_one_does_not(self):
        monitoring_visit(self, phases=("1st phase", "2nd phase"))
        self.refresh()
        visit = self.item(MONITORING)
        self.verify(visit)
        self.assertEqual(self.states(), {"p1": "ok", "p2": "ok"})
        decide.reopen(self.data, visit.pk, "Looking at the photo again")
        visit = self.item(MONITORING)
        decide.reject(self.data, visit.pk, visit.fingerprint, 1, comment="The photo is of another toilet")
        self.assertEqual(self.states(), {"p1": "rejected", "p2": "rejected"})

    def test_visit_checks(self):
        monitoring_visit(self, photo=False, phases=(), **{"Is_any_repair_required?": "Yes", "Toilet_in_Use_?": "No"})
        self.refresh()
        codes = {finding["code"]: finding["stop"] for finding in self.item(MONITORING).findings}
        self.assertEqual(codes, {"S40": True, "S41": False, "S44": False, "S45": False})


class LinkTests(MonitoringCase):
    def test_the_data_team_links_a_visit_that_forgot_a_phase(self):
        visit = monitoring_visit(self, phases=("1st phase",))
        self.refresh()
        decide.link_visit(self.data, self.slum, "hh-42", visit.external_id, ["p2"], "Phase 2 was seen on the same visit")
        self.assertEqual(self.states(), {"p1": "waiting", "p2": "waiting"})
        self.refresh()
        self.assertFalse(Gap.objects.filter(kind="no_monitoring", closed_on__isnull=True).exists())
        self.assertEqual(self.item(MONITORING).events.last().kind, "linked")

    def test_a_visit_entered_under_another_house_can_be_linked(self):
        self.household("hh-43", "43")
        self.toilet("hh-43", p1=DAY(2026, 12, 5))
        other = monitoring_visit(self, house="hh-43", phases=("1st phase", "2nd phase"))
        self.refresh()
        decide.link_visit(self.data, self.slum, "hh-42", other.external_id, ["p1", "p2"], "Entered under the neighbour by mistake")
        self.assertEqual(self.states(), {"p1": "waiting", "p2": "waiting"})

    def test_linking_needs_phases_a_reason_and_the_right_level(self):
        visit = monitoring_visit(self)
        self.refresh()
        for user, phases, comment, status in ((self.data, [], "A reason that is long", 400),
                                              (self.data, ["p2"], "short", 400),
                                              (self.accounts, ["p2"], "A reason that is long", 403),
                                              (self.data, ["st"], "A reason that is long", 400)):
            with self.assertRaises(decide.Refused) as caught:
                decide.link_visit(user, self.slum, "hh-42", visit.external_id, phases, comment)
            self.assertEqual(caught.exception.status, status)

    def test_a_removed_link_stops_counting_and_stays_in_the_history(self):
        visit = monitoring_visit(self, phases=("1st phase",))
        self.refresh()
        link = decide.link_visit(self.data, self.slum, "hh-42", visit.external_id, ["p2"], "Phase 2 was seen on the same visit")
        decide.unlink_visit(self.data, link.pk, "The visit was before phase 2 came")
        self.assertEqual(self.states()["p2"], "missing")
        link = MonitoringLink.objects.get()
        self.assertEqual((link.removed_by, link.removed_reason), (self.data, "The visit was before phase 2 came"))

    def test_a_note_without_a_visit_is_an_exception(self):
        self.refresh()
        gap = Gap.objects.get(kind="no_monitoring", phase="p1")
        with self.assertRaises(decide.Refused):
            decide.accept_gap(self.accounts, gap.pk, "other", "Seen by phone with the family")
        decide.accept_gap(self.data, gap.pk, "other", "Seen by phone with the family")
        self.assertEqual(self.states()["p1"], "exception")


class GateTests(MonitoringCase):
    def test_a_challan_verifies_without_monitoring_by_default(self):
        self.refresh()
        self.verify(self.item(CHALLAN, "ch-1"))
        self.verify(self.item(CHALLAN, "ch-1"), self.accounts)
        self.assertEqual(self.item(CHALLAN, "ch-1").status, VERIFIED)

    def test_accounts_wait_for_the_monitoring_visit_when_the_level_needs_it(self):
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=True)
        self.refresh()
        challan = self.item(CHALLAN, "ch-1")
        self.verify(challan)
        with self.assertRaises(decide.Refused) as caught:
            self.verify(self.item(CHALLAN, "ch-1"), self.accounts)
        self.assertIn("monitoring visit for Phase 1 of house 42", str(caught.exception))
        monitoring_visit(self, phases=("1st phase",))
        self.refresh()
        with self.assertRaises(decide.Refused) as caught:
            self.verify(self.item(CHALLAN, "ch-1"), self.accounts)
        self.assertIn("checked monitoring visit", str(caught.exception))
        self.verify(self.item(MONITORING))
        self.verify(self.item(CHALLAN, "ch-1"), self.accounts)
        self.assertEqual(self.item(CHALLAN, "ch-1").status, VERIFIED)

    def test_a_city_can_count_a_visit_before_it_is_checked(self):
        Step.objects.filter(kind=CHALLAN, order=2).update(needs_monitoring=True)
        CitySetting.objects.filter(city=self.city).update(monitoring_rule="visit")
        monitoring_visit(self, phases=("1st phase",))
        self.refresh()
        self.verify(self.item(CHALLAN, "ch-1"))
        self.verify(self.item(CHALLAN, "ch-1"), self.accounts)
        self.assertEqual(self.item(CHALLAN, "ch-1").status, VERIFIED)

    def test_an_exception_from_the_data_team_lets_accounts_go_on(self):
        self.refresh()
        self.verify(self.item(CHALLAN, "ch-1"))
        decide.accept_gap(self.data, Gap.objects.get(kind="no_monitoring", phase="p1").pk, "other", "Visited, form not filled")
        self.verify(self.item(CHALLAN, "ch-1"), self.accounts)
        self.assertEqual(self.item(CHALLAN, "ch-1").status, VERIFIED)

    def test_the_donor_needs_every_phase_monitored_but_not_the_septic_tank(self):
        monitoring_visit(self, phases=("1st phase", "2nd phase"))
        self.challan("ch-3", "353", DAY(2026, 12, 6), "Septic tank")
        self.refresh()
        for kind in (AGREEMENT, FACTSHEET):
            self.verify(self.item(kind))
        for uuid in ("ch-1", "ch-2", "ch-3"):
            self.verify(self.item(CHALLAN_HOUSE, uuid))
            self.verify(self.item(CHALLAN, uuid))
            self.verify(self.item(CHALLAN, uuid), self.accounts)
        entry = readiness.households(self.slum.id)["hh-42"]
        self.assertIn("Phase 1 monitoring: Visit of 12-12-2026", readiness.missing_of(entry))
        self.verify(self.item(MONITORING))
        self.assertTrue(readiness.households(self.slum.id)["hh-42"]["ready"])


@override_settings(DEBUG=False, BASE_APP_URL="https://app.test", VERIFICATION_MONITORING_DAYS=7)
class ScreenTests(MonitoringCase):
    def test_the_household_page_shows_monitoring_and_the_link_endpoints_work(self):
        visit = monitoring_visit(self, phases=("1st phase",))
        self.refresh()
        self.client.force_login(self.data)
        html = self.client.get(reverse("verification:household", args=[self.slum.id, "42"])).content.decode("utf-8")
        self.assertIn("Monitoring by phase", html)
        self.assertIn("Link a monitoring visit", html)
        visits = json.loads(self.client.get(reverse("verification:visits_json", args=[self.slum.id]), {"house": "42"}).content.decode("utf-8"))
        self.assertTrue(visits["visits"][0]["this_house"])
        response = self.client.post(reverse("verification:link_json", args=[self.slum.id]), json.dumps(
            {"household": "hh-42", "visit": visit.external_id, "phases": ["p2"], "comment": "Phase 2 was seen too"}),
            content_type="application/json")
        self.assertEqual(response.status_code, 200)
        link = MonitoringLink.objects.get()
        response = self.client.post(reverse("verification:unlink_json", args=[link.pk]), json.dumps({"reason": "Linked by mistake"}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200)

    def test_the_slum_register_shows_monitoring_for_each_phase(self):
        monitoring_visit(self, phases=("1st phase",))
        self.refresh()
        self.client.force_login(self.data)
        url = reverse("verification:slum", args=[self.slum.id])
        html = self.client.get(url).content.decode("utf-8")
        for name in ("Phase 1 monitoring", "Phase 2 monitoring", "Door monitoring"):
            self.assertIn(name, html)
        row = views.register_rows(self.slum)[0]
        states = {cell["key"]: cell["state"] for cell in row["cells"] if cell and cell["key"].startswith("m_")}
        self.assertEqual((states["m_p1"], states["m_p2"]), ("waiting", "missing"))
        self.assertIn("42", self.client.get(url, {"show": "monitoring"}).content.decode("utf-8"))
        self.assertIn("Phase 2 monitoring", self.client.get(url, {"format": "csv"}).content.decode("utf-8"))

    def test_the_monitoring_tab_lists_visits(self):
        monitoring_visit(self)
        self.refresh()
        self.client.force_login(self.data)
        data = json.loads(self.client.get(reverse("verification:queue_json"), {"tab": "monitoring"}).content.decode("utf-8"))
        self.assertEqual(data["rows"][0]["label"], "Monitoring, house 42, 12-12-2026")
        self.assertEqual(data["tabs"]["monitoring"], 1)

    def test_the_team_hears_about_a_missing_visit_only_after_the_grace_days(self):
        from django.core import mail
        from django.core.management import call_command
        from notification.models import EmailPurpose
        from notification.services import reporting
        from verification.services import jobs
        call_command("seed_notification_config", stdout=open("/dev/null", "w"))
        EmailPurpose.objects.filter(key__in=("verification-team-thane", "routine_emails")).update(is_active=True)
        self.refresh()
        jobs.team_corrections(reporting.start("verification_daily"))
        html = mail.outbox[0].alternatives[0][0] if mail.outbox else ""
        self.assertIn("no monitoring visit yet", html)
        self.assertIn("05-12-2026", html, "phase 1 was given more than 7 days ago")
