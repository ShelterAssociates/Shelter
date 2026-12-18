"""The city's donor rule at every place a household is given to a donor."""

import json

from django.contrib.auth.models import User
from django.urls import reverse

from sponsor.models import SponsorProjectDetails, SponsorProjectDetailsSubFields
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, MONITORING, Clearance
from verification.services import decide
from verification.tests.support import DAY, Case, monitoring_visit

AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}


class RuleCase(Case):
    def setUp(self):
        super().setUp()
        self.boss = User.objects.create_superuser("boss", "boss@shelter-associates.org", "pw")
        self.client.force_login(self.boss)
        self.funding = self.project()
        self.household()
        self.toilet(p1=DAY(2026, 12, 5), completed=DAY(2026, 12, 10))
        self.challan()
        self.factsheet()
        monitoring_visit(self)
        self.toilet_row("42", agreement_date=DAY(2026, 12, 2))
        self.refresh()

    def rule(self, value):
        self.city.verification_setting.donor_rule = value
        self.city.verification_setting.save()

    def verify_all(self):
        for kind, user in ((AGREEMENT, self.data), (CHALLAN_HOUSE, self.data), (FACTSHEET, self.data), (MONITORING, self.data),
                           (CHALLAN, self.data), (CHALLAN, self.accounts)):
            item = self.item(kind)
            decide.verify(user, item.pk, item.fingerprint, item.step_order,
                          seen=[finding["code"] for finding in item.findings])


class AllocateTests(RuleCase):
    def allocate(self, houses=("42",)):
        body = {"records": list(houses), "sponsor_id": self.funding.sponsor_id, "project_id": self.funding.pk,
                "quarter_id": "1", "slum": self.slum.id}
        return self.client.post("/mastersheet/addSponsor/", json.dumps(body), content_type="application/json", **AJAX)

    def test_off_allocates_as_before_and_keeps_a_record(self):
        response = self.allocate()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("not_ready", json.loads(response.content.decode("utf-8")))
        self.assertEqual(SponsorProjectDetails.objects.get().household_code, ["42"])
        line = Clearance.objects.get()
        self.assertEqual((line.rule, line.ready, line.user), ("off", False, self.boss))

    def test_warn_allocates_and_says_what_is_missing(self):
        self.rule("warn")
        data = json.loads(self.allocate().content.decode("utf-8"))
        self.assertIn("Agreement: waiting", data["not_ready"]["42"])
        self.assertTrue(SponsorProjectDetails.objects.exists())

    def test_block_refuses_and_writes_nothing(self):
        self.rule("block")
        response = self.allocate()
        self.assertEqual(response.status_code, 400)
        self.assertIn("House 42", json.loads(response.content.decode("utf-8"))["error"])
        self.assertFalse(SponsorProjectDetails.objects.exists())
        self.assertFalse(Clearance.objects.exists())

    def test_block_lets_a_fully_verified_household_through(self):
        self.rule("block")
        self.verify_all()
        self.assertEqual(self.allocate().status_code, 200)
        self.assertTrue(Clearance.objects.get().ready)

    def test_block_lets_an_older_household_through(self):
        self.rule("block")
        self.toilet_row("90", agreement_date=DAY(2026, 6, 1))
        self.assertEqual(self.allocate(["90"]).status_code, 200)
        self.assertIsNone(Clearance.objects.get().ready)

    def test_only_a_superuser_allocates(self):
        self.client.force_login(self.data)
        self.assertEqual(self.allocate().status_code, 403)
        self.assertFalse(SponsorProjectDetails.objects.exists())


class AdminTests(RuleCase):
    def save(self, codes, quarter_codes=None):
        prefix = "sponsorprojectdetailssubfields_set"
        data = {
            "sponsor": self.funding.sponsor_id, "sponsor_project": self.funding.pk, "slum": self.slum.id,
            "household_code": json.dumps(codes),
            prefix + "-TOTAL_FORMS": "1", prefix + "-INITIAL_FORMS": "0", prefix + "-MIN_NUM_FORMS": "1",
            prefix + "-MAX_NUM_FORMS": "1000", prefix + "-0-household_code": json.dumps(quarter_codes or codes),
            prefix + "-0-quarter": "1", prefix + "-0-status": "1", prefix + "-0-count": "1",
        }
        return self.client.post(reverse("admin:sponsor_sponsorprojectdetails_add"), data)

    def test_block_refuses_the_form(self):
        self.rule("block")
        response = self.save(["42"])
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "not fully verified")
        self.assertFalse(SponsorProjectDetails.objects.exists())

    def test_block_also_reads_the_quarter_rows(self):
        self.rule("block")
        self.toilet_row("90", agreement_date=DAY(2026, 6, 1))
        self.assertContains(self.save(["90"], ["42"]), "not fully verified")
        self.assertFalse(SponsorProjectDetailsSubFields.objects.exists())

    def test_warn_saves_and_records(self):
        self.rule("warn")
        self.assertEqual(self.save(["42"]).status_code, 302)
        self.assertTrue(SponsorProjectDetails.objects.exists())
        self.assertEqual(set(Clearance.objects.values_list("rule", "household_number")), {("warn", "42")})

    def test_a_household_already_there_is_not_asked_about_again(self):
        self.save(["42"])
        self.rule("block")
        row = SponsorProjectDetails.objects.get()
        from sponsor.forms import SponsorProjectDetailsForm
        form = SponsorProjectDetailsForm({"sponsor": row.sponsor_id, "sponsor_project": row.sponsor_project_id,
                                          "slum": row.slum_id, "household_code": json.dumps(["42"])}, instance=row)
        self.assertTrue(form.is_valid(), form.errors)
