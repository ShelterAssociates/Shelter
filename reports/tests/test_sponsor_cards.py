"""Finished cards attached to the sponsor: staff attach them, and sponsors see nothing until the switch is on."""

import json
from unittest import mock

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings

from reports.models import DonorCardEvent, SponsorCard
from reports.services import sponsor_cards
from reports.services.donor_pdf import OK
from reports.tests.test_donor_card_versions import FETCH, SEND, VersionTestCase
from sponsor.models import Sponsor, SponsorProject


class SponsorCardCase(VersionTestCase):
    def setUp(self):
        super().setUp()
        group, _ = Group.objects.get_or_create(name="sponsor")
        self.owner = User.objects.create_user("hdfclife", password="x")
        self.other = User.objects.create_user("othersponsor", password="x")
        for user in (self.owner, self.other):
            user.groups.add(group)
        self.sponsor = self.month.project_report.sponsor_project.sponsor
        self.sponsor.user = self.owner
        self.sponsor.save()
        self.rival = Sponsor.objects.create(organization_name="Other", address="Pune", user=self.other)
        self.make_ready()
        self.set_value("113")
        self.version = self.finish()
        self.base = "/reports/donor-report/%d/" % self.month.id

    def post(self, url, body):
        return self.client.post(url, json.dumps(body), content_type="application/json")

    def urls(self, card):
        return ["/sponsor/cards/", "/sponsor/cards/%d/" % card.id, "/sponsor/cards/%d/pdf/" % card.id]


class AttachTests(SponsorCardCase):
    def test_one_version_a_month_and_the_old_one_stays_until_replaced(self):
        sponsor_cards.attach(self.version, self.user)
        self.set_value("120")
        second = self.finish()
        self.assertEqual(SponsorCard.objects.get().version, self.version)

        sponsor_cards.attach(second, self.user)

        self.assertEqual(SponsorCard.objects.get().version, second)
        self.assertEqual([(event.label, event.before, event.after) for event in DonorCardEvent.objects.filter(
            kind="sponsor").order_by("id")], [("Attached to HDFCLife", "", "Version 1"),
                                              ("Attached to HDFCLife", "Version 1, HDFCLife", "Version 2")])

    def test_a_project_that_moved_to_another_sponsor_is_attached_to_that_one(self):
        sponsor_cards.attach(self.version, self.user)
        other = Sponsor.objects.create(organization_name="Azim", address="Pune", user=self.user)
        SponsorProject.objects.filter(pk=self.month.project_report.sponsor_project_id).update(sponsor=other)
        version = type(self.version).objects.get(pk=self.version.pk)

        sponsor_cards.attach(version, self.user)

        self.assertEqual(SponsorCard.objects.get().sponsor, other)

    def test_attaching_twice_changes_nothing(self):
        sponsor_cards.attach(self.version, self.user)
        sponsor_cards.attach(self.version, self.user)

        self.assertEqual(DonorCardEvent.objects.filter(kind="sponsor").count(), 1)

    def test_staff_attach_and_take_off_from_the_versions_box(self):
        self.client.force_login(self.user)
        url = self.base + "versions/1/attach/"

        self.assertEqual(self.post(url, {"on": True}).json(), {"attached": True})
        self.assertContains(self.client.get(self.base), "The sponsor can't see it yet.")
        self.assertContains(self.client.get(self.base), "Take off the sponsor")

        self.assertEqual(self.post(url, {"on": False}).json(), {"attached": False})
        self.assertEqual(SponsorCard.objects.count(), 0)
        self.assertEqual(self.post(url, {"on": "yes"}).status_code, 400)

    def test_attaching_needs_the_right_to_change_donor_projects(self):
        clerk = User.objects.create_user("clerk", password="x", is_staff=True)
        self.client.force_login(clerk)

        self.assertEqual(self.post(self.base + "versions/1/attach/", {"on": True}).status_code, 403)
        self.set_value("150")
        self.assertEqual(self.post(self.base + "finish/", {"page": 100, "attach": True, "drawn": self.drawn()}).status_code, 403)
        self.assertNotContains(self.client.get(self.base), "Attach to sponsor")
        self.assertEqual((SponsorCard.objects.count(), self.month.versions.count()), (0, 1))

        clerk.user_permissions.add(Permission.objects.get(codename="change_sponsorprojectreportdetails"))
        self.assertEqual(self.post(self.base + "versions/1/attach/", {"on": True}).status_code, 200)

    def test_finishing_attaches_only_when_asked(self):
        self.client.force_login(self.user)
        with mock.patch(SEND, return_value=OK):
            self.set_value("150")
            self.post(self.base + "finish/", {"page": 100, "drawn": self.drawn()})
            self.assertEqual(SponsorCard.objects.count(), 0)
            self.month.refresh_from_db()
            self.set_value("160")
            self.post(self.base + "finish/", {"page": 100, "attach": True, "drawn": self.drawn()})

        self.assertEqual(SponsorCard.objects.get().version.number, 3)

    def test_a_draft_or_a_version_that_does_not_exist_cannot_be_attached(self):
        self.client.force_login(self.user)

        self.assertEqual(self.post(self.base + "versions/2/attach/", {"on": True}).status_code, 404)


class SwitchedOffTests(SponsorCardCase):
    def test_the_switch_is_off_unless_a_server_turns_it_on(self):
        self.assertFalse(sponsor_cards.visible())

    def test_the_sponsor_gets_nothing_not_even_a_hint(self):
        card = sponsor_cards.attach(self.version, self.user)
        self.client.force_login(self.owner)

        for url in self.urls(card):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        page = self.client.get("/sponsor/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "progress cards")
        self.assertNotContains(page, "/sponsor/cards/")

    def test_staff_can_preview_what_the_sponsor_will_see(self):
        sponsor_cards.attach(self.version, self.user)
        url = "/reports/donor-report/project/%d/sponsor-preview/" % self.month.project_report_id
        self.client.force_login(self.user)

        page = self.client.get(url)

        self.assertContains(page, "Feb 2026")
        self.assertContains(page, "Sponsors can't see it yet")
        self.client.force_login(self.owner)
        self.assertNotEqual(self.client.get(url).status_code, 200)


@override_settings(SPONSOR_CARDS_VISIBLE=True)
class SwitchedOnTests(SponsorCardCase):
    def setUp(self):
        super().setUp()
        self.card = sponsor_cards.attach(self.version, self.user)

    def test_the_sponsor_sees_the_attached_card_and_its_pdf(self):
        self.client.force_login(self.owner)
        listed, shown = (self.client.get(url) for url in self.urls(self.card)[:2])
        with mock.patch(FETCH, return_value=b"%PDF-1.7"):
            pdf = self.client.get(self.urls(self.card)[2])

        self.assertContains(self.client.get("/sponsor/"), "Monthly progress cards")
        self.assertContains(listed, "Feb 2026")
        self.assertContains(shown, ">113<")
        self.assertContains(shown, "data:image/jpeg;base64,")
        self.assertNotContains(shown, "/reports/donor-report/")
        self.assertEqual((pdf.content, pdf["Cache-Control"]), (b"%PDF-1.7", "private, no-store"))

    def test_another_sponsor_gets_nothing(self):
        self.client.force_login(self.other)

        self.assertContains(self.client.get("/sponsor/cards/"), "No card yet.")
        for url in self.urls(self.card)[1:]:
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertNotContains(self.client.get("/sponsor/"), "progress cards")

    def test_visitors_are_sent_to_sign_in(self):
        for url in self.urls(self.card):
            self.assertEqual(self.client.get(url).status_code, 302, url)

    def test_later_edits_and_unattached_versions_never_show(self):
        self.set_value("999")
        self.finish()
        self.set_value("888")
        self.client.force_login(self.owner)

        page = self.client.get(self.urls(self.card)[1])

        self.assertContains(page, ">113<")
        for number in (">999<", ">888<"):
            self.assertNotContains(page, number)

    def test_a_card_taken_off_is_gone(self):
        sponsor_cards.detach(self.version, self.user)
        self.client.force_login(self.owner)

        self.assertEqual(self.client.get(self.urls(self.card)[1]).status_code, 404)

    def test_a_project_that_moves_to_another_sponsor_leaves_its_old_cards_behind(self):
        SponsorProject.objects.update(sponsor=self.rival)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.urls(self.card)[1]).status_code, 404)

        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.urls(self.card)[1]).status_code, 200)

    def test_the_staff_addresses_stay_closed_to_sponsors(self):
        self.client.force_login(self.owner)

        for path in ("", "versions/1/", "versions/1/pdf/", "history/", "ready/"):
            self.assertNotEqual(self.client.get(self.base + path).status_code, 200, path)
