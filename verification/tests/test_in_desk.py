"""Data verification inside the Sanitation desk: the challan's photos, state and the review window."""

import json
import re

from django.contrib.auth.models import Group
from django.test import override_settings
from django.urls import reverse

from verification.models import CHALLAN
from verification.tests.support import DAY, Case, monitoring_visit


class InDeskCase(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.toilet(p1=DAY(2026, 12, 5))
        self.challan()
        self.challan("ch-old", number="9", day=DAY(2026, 11, 20))
        monitoring_visit(self)
        self.refresh()

    def records(self, *uuids):
        response = self.client.get(reverse("verification:records_json"), {"uuids": ",".join(uuids)})
        return response, json.loads(response.content.decode("utf-8"))


class RecordsTests(InDeskCase):
    def test_a_challan_comes_with_its_photos_state_and_whether_it_waits_for_me(self):
        self.client.force_login(self.data)
        response, data = self.records("ch-1", "ch-old", "nope")
        paper = data["records"]["ch-1"]
        self.assertEqual((paper["id"], paper["status"], paper["level"]["name"]), (self.item(CHALLAN).pk, "waiting", "Data team"))
        self.assertTrue(paper["can"]["decide"])
        self.assertEqual(len(paper["photos"]), 1)
        self.assertNotIn("ch-old", data["records"], "before the start day: not checked")

    def test_another_city_and_someone_without_access(self):
        self.client.force_login(self.user("pune", "Data", "Pune"))
        self.assertEqual(self.records("ch-1")[1]["records"], {})
        from django.contrib.auth.models import User
        self.client.force_login(User.objects.create_user("plain", password="pw"))
        self.assertEqual(self.records("ch-1")[0].status_code, 403)


@override_settings(AVNI_SYNC_GROUPS=["Data"])
class DeskPageTests(InDeskCase):
    def test_the_desk_page_carries_the_column_and_the_review_window(self):
        from sanitation_desk.tests.support import make_daily_form, make_register_form, make_tracking_form
        make_register_form(), make_tracking_form(), make_daily_form()
        self.client.force_login(self.data)
        response = self.client.get(reverse("sanitation_desk:slum", args=[self.slum.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn("Photo and check", html)
        self.assertIn('id="vf-viewer"', html)
        self.assertIn("verification/verify.js", html)
        self.assertIn('id="vf-categories"', html)
        self.assertIn("Paper lost or damaged", html, "the exception reasons come with the window")
        self.assertIsNone(re.search(r"\son(click|change|submit|input|load)=", html))
        for tag in re.findall(r"<script\b[^>]*>", html):
            self.assertTrue("nonce=" in tag or "src=" in tag or 'type="application/json"' in tag, tag)

    def test_a_check_from_the_desk_is_the_same_decision(self):
        self.client.force_login(self.data)
        challan = self.item(CHALLAN)
        body = {"action": "verify", "fingerprint": challan.fingerprint, "step_order": 1}
        response = self.client.post(reverse("verification:decide_json", args=[challan.pk]), json.dumps(body),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200)
        paper = self.records("ch-1")[1]["records"]["ch-1"]
        self.assertEqual((paper["status"], paper["level"]["name"]), ("waiting", "Accounts"))
