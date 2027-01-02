"""Living with the Sanitation desk: one AVNI limit, its notes, links to it, and its undo."""

import datetime
import json
from unittest import mock

from django.core.cache import caches
from django.test import override_settings
from django.urls import reverse

from sanitation_desk.models import HouseholdNote
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, CHANGED, MONITORING, VERIFIED, WAITING
from verification.services import decide, facts, photos, present
from verification.tests.support import DAY, NOW, Case, monitoring_visit


class DeskCase(Case):
    def setUp(self):
        super().setUp()
        self.household()
        self.entry = self.toilet(p1=DAY(2026, 12, 5))
        self.paper = self.challan()
        monitoring_visit(self)
        self.refresh()
        self.later = NOW + datetime.timedelta(days=1)


class UndoTests(DeskCase):
    def test_a_change_undone_in_avni_brings_the_decision_back(self):
        challan = self.item(CHALLAN)
        decide.verify(self.data, challan.pk, challan.fingerprint, 1)
        before = self.item(CHALLAN)
        old = self.paper.answers.get(question__name=facts.CHALLAN_PHOTO).value_text
        self.replace(self.paper, facts.CHALLAN_PHOTO, "https://s3.ap-south-1.amazonaws.com/media/desk-fix.jpg")
        self.refresh(self.later)
        self.assertEqual((self.item(CHALLAN).status, self.item(CHALLAN).step_order), (CHANGED, 1))
        self.replace(self.paper, facts.CHALLAN_PHOTO, old)
        counts = self.refresh(self.later + datetime.timedelta(days=1))
        challan = self.item(CHALLAN)
        self.assertEqual((challan.status, challan.step_order, challan.fingerprint), (WAITING, 2, before.fingerprint))
        self.assertEqual(counts["restored"], 1)
        self.assertIn("undone", challan.events.last().comment)

    def test_no_restore_once_someone_decided_after_the_change(self):
        agreement = self.item(AGREEMENT)
        decide.verify(self.data, agreement.pk, agreement.fingerprint, 1)
        old = self.entry.answers.get(question__name="Photo of Agreement - Front").value_text
        self.replace(self.entry, "Photo of Agreement - Front", "https://s3.ap-south-1.amazonaws.com/media/x.jpg")
        self.refresh(self.later)
        changed = self.item(AGREEMENT)
        decide.reject(self.data, changed.pk, changed.fingerprint, 1, comment="The new photo is of another paper")
        self.replace(self.entry, "Photo of Agreement - Front", old)
        self.refresh(self.later + datetime.timedelta(days=1))
        self.assertNotEqual(self.item(AGREEMENT).status, VERIFIED)


@override_settings(VERIFICATION_PHOTO_CALLS_PER_MINUTE=50)
class SharedLimitTests(DeskCase):
    def test_a_full_server_wide_limit_holds_the_photo_back(self):
        caches["mastersheet"].clear()
        with mock.patch("verification.services.photos.client.shared_limit") as limit, \
                mock.patch("verification.services.photos.media.sign_urls", return_value={}) as sign:
            limit.return_value.take.return_value = 12
            with self.assertRaises(photos.Busy):
                photos.sign("https://s3.ap-south-1.amazonaws.com/media/a.jpg")
            sign.assert_not_called()
            limit.return_value.take.return_value = 0
            photos.sign("https://s3.ap-south-1.amazonaws.com/media/a.jpg")
            sign.assert_called_once()


@override_settings(AVNI_SYNC_GROUPS=["Data"])
class DeskLinkTests(DeskCase):
    def test_the_desk_link_and_its_notes_on_the_household_file(self):
        HouseholdNote.objects.create(slum=self.slum, household_uuid="hh-42", household_number="42", author=self.data,
                                     text="Ask the vendor for the second challan")
        self.client.force_login(self.data)
        html = self.client.get(reverse("verification:household", args=[self.slum.id, "42"])).content.decode("utf-8")
        self.assertIn("Notes from the Sanitation desk", html)
        self.assertIn("Ask the vendor for the second challan", html)
        data = json.loads(self.client.get(reverse("verification:item_json", args=[self.item(CHALLAN).pk])).content.decode("utf-8"))
        self.assertTrue(data["item"]["desk_url"].endswith("?open=ch-1"))

    def test_no_desk_link_for_someone_who_cannot_open_the_desk(self):
        reader = self.user("reader", "Thane")
        self.client.force_login(reader)
        data = json.loads(self.client.get(reverse("verification:item_json", args=[self.item(CHALLAN).pk])).content.decode("utf-8"))
        self.assertEqual(data["item"]["desk_url"], "")


@override_settings(AVNI_URL="https://avni.example/")
class OpenInAvniTests(DeskCase):
    def link(self, kind):
        return present.avni_url(self.item(kind))

    def test_every_paper_opens_its_own_entry(self):
        challan = "https://avni.example/#/app/subject?uuid=" + self.paper.external_id
        self.assertEqual(self.link(CHALLAN), challan)
        self.assertEqual(self.link(CHALLAN_HOUSE), challan)
        self.assertEqual(self.link(AGREEMENT), "https://avni.example/#/app/subject/viewProgramEncounter?uuid=" + self.entry.external_id)
        visit = self.item(MONITORING)
        self.assertEqual(self.link(MONITORING), "https://avni.example/#/app/subject/viewEncounter?uuid=" + visit.record_uuid)

    def test_an_agreement_without_an_entry_opens_the_household(self):
        agreement = self.item(AGREEMENT)
        agreement.info = dict(agreement.info, source="")
        self.assertEqual(present.avni_url(agreement), "https://avni.example/#/app/subject?uuid=" + agreement.household_uuid)

    def test_the_link_is_on_the_lists_and_in_the_check_screen(self):
        self.client.force_login(self.data)
        challan = self.item(CHALLAN)
        link = "https://avni.example/#/app/subject?uuid=" + self.paper.external_id
        for url in (reverse("verification:challans"), reverse("verification:tasks") + "?tab=mine",
                    reverse("verification:household", args=[challan.slum_id, self.item(AGREEMENT).household_number])):
            self.assertContains(self.client.get(url), link, msg_prefix=url)
        self.assertEqual(self.client.get(reverse("verification:item_json", args=[challan.pk])).json()["item"]["avni_url"], link)
