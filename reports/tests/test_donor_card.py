"""The donor card is drawn from one function, card_data, through one template."""

import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings

from reports.models import (
    SponsorProjectDeliverable,
    SponsorProjectMonthlyBeneficiaryValue,
    SponsorProjectMonthlyDeliverableAchievement,
    SponsorProjectMonthlyWorkProgress,
)
from reports.services.donor_card import card_data
from reports.tests.support import add_photo_row, draw, image_bytes, make_month


class CardTestCase(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.media_override = override_settings(MEDIA_ROOT=self.media)
        self.media_override.enable()

    def tearDown(self):
        self.media_override.disable()
        shutil.rmtree(self.media, ignore_errors=True)


class CardDataTests(CardTestCase):
    def achieved(self, month, value):
        SponsorProjectMonthlyDeliverableAchievement.objects.filter(monthly_report=month).update(value=value)

    def test_card_carries_names_values_and_percent(self):
        month = make_month()
        self.achieved(month, 113)

        card = card_data(month)

        self.assertEqual(card["month"], "Feb 2026")
        self.assertEqual(card["project"]["sponsor_name"], "HDFCLife")
        self.assertEqual(card["deliverables"][0]["name"], "One Home One Toilet")
        self.assertEqual((card["deliverables"][0]["percent"], card["deliverables"][0]["bar"]), (50, 50))
        self.assertEqual([place["name"] for place in card["work"]["locations"]], ["Shastri Nagar", "Gholai Nagar"])
        self.assertEqual(len(card["work"]["rows"]), 2)
        self.assertEqual(len(card["work"]["rows"][0]["cells"]), 2)
        self.assertEqual(len(card["beneficiaries"]), 2)

    def test_bar_stops_at_100(self):
        month = make_month()
        self.achieved(month, 460)

        deliverable = card_data(month)["deliverables"][0]

        self.assertEqual((deliverable["percent"], deliverable["bar"]), (204, 100))

    def test_no_target_has_no_percent(self):
        month = make_month(target=None)
        self.achieved(month, 50)
        deliverable = card_data(month)["deliverables"][0]
        self.assertEqual((deliverable["percent"], deliverable["bar"]), (None, None))
        self.assertNotIn("%</", draw(card_data(month)))

        SponsorProjectDeliverable.objects.update(target_value=0)
        deliverable = card_data(month)["deliverables"][0]
        self.assertEqual((deliverable["percent"], deliverable["bar"]), (None, None))

    def test_empty_month_draws(self):
        month = make_month(sponsor=False)
        SponsorProjectMonthlyDeliverableAchievement.objects.all().delete()
        SponsorProjectMonthlyWorkProgress.objects.all().delete()
        SponsorProjectMonthlyBeneficiaryValue.objects.all().delete()

        card = card_data(month)
        html = draw(card)

        self.assertEqual(card["project"]["sponsor_name"], "")
        self.assertEqual((card["deliverables"], card["beneficiaries"], card["photos"]), ([], [], []))
        self.assertIn("Monthly Progress Updates", html)

    def test_card_prints_the_full_name_not_the_short_one(self):
        html = draw(card_data(make_month()))

        self.assertIn("One Home One Toilet", html)
        self.assertNotIn("OHOT", html)

    def test_caption_is_printed_under_its_photo(self):
        month = make_month()
        add_photo_row(month, "Gholai Nagar — toilet")

        html = draw(card_data(month))

        self.assertIn("Gholai Nagar — toilet", html)
        self.assertIn('data-block="photo:1"', html)

    def test_donor_logo_is_shown_when_the_sponsor_has_one(self):
        month = make_month()
        self.assertNotIn('data-block="donor_logo"', draw(card_data(month)))

        sponsor = month.project_report.sponsor_project.sponsor
        sponsor.logo.save("logo.png", ContentFile(image_bytes(image_format="PNG")))

        card = card_data(month)
        self.assertTrue(card["project"]["sponsor_logo"].startswith("sponsor_logo/"))
        self.assertIn('data-block="donor_logo"', draw(card))

    def test_stored_text_is_escaped(self):
        month = make_month()
        month.remarks = "<b>x</b>"
        month.save()

        html = draw(card_data(month))

        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertNotIn("<b>x</b>", html)

    def test_every_value_is_marked(self):
        month = make_month()
        html = draw(card_data(month))

        achievement = month.deliverable_achievements.get()
        cell = month.work_progress.first()
        value = month.beneficiary_values.first()
        for mark in ("deliverable:%d" % achievement.id, "work:%d" % cell.id, "beneficiary:%d" % value.id, "remarks"):
            self.assertIn('data-field="%s"' % mark, html)

    def test_at_most_nine_photos(self):
        month = make_month()
        for number in range(11):
            add_photo_row(month, "Photo %d" % number)

        photos = card_data(month)["photos"]

        self.assertEqual([photo["slot"] for photo in photos], list(range(1, 10)))

    def test_pdf_card_embeds_every_image(self):
        month = make_month()
        add_photo_row(month, "Toilet")

        html = draw(card_data(month), for_pdf=True)

        self.assertIn('src="data:image/jpeg;base64,', html)
        self.assertIn('src="data:image/png;base64,', html)
        self.assertNotIn('src="/', html)
        self.assertNotIn('src="http', html)

    def test_preview_photos_come_through_the_checked_view(self):
        month = make_month()
        add_photo_row(month, "Toilet")

        html = draw(card_data(month))

        self.assertIn('src="/reports/donor-report/%d/image/?path=sponsor_projects/' % month.id, html)

    def test_a_missing_image_file_leaves_the_pdf_card_drawable(self):
        month = make_month()
        photo = add_photo_row(month, "Toilet")
        photo.image.storage.delete(photo.image.name)

        html = draw(card_data(month), for_pdf=True)

        self.assertIn("Toilet", html)


class CardImageViewTests(CardTestCase):
    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.photo = add_photo_row(self.month, "Toilet")
        self.url = "/reports/donor-report/%d/image/" % self.month.id

    def test_staff_get_the_photo(self):
        self.client.force_login(User.objects.get(username="shelter"))

        response = self.client.get(self.url, {"path": self.photo.image.name})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")

    def test_anonymous_visitors_are_sent_to_login(self):
        response = self.client.get(self.url, {"path": self.photo.image.name})

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_non_staff_users_are_refused(self):
        self.client.force_login(User.objects.create_user("visitor", password="x"))

        response = self.client.get(self.url, {"path": self.photo.image.name})

        self.assertNotEqual(response.status_code, 200)

    def test_files_outside_the_projects_photos_are_not_served(self):
        self.client.force_login(User.objects.get(username="shelter"))
        project = self.month.project_report.sponsor_project.id
        for path in ("sponsor_projects/%d/../../secret.txt" % project, "sponsor_projects/%d/x.jpg" % (project + 1),
                     "FFReport/a.zip", "/etc/passwd", ""):
            self.assertEqual(self.client.get(self.url, {"path": path}).status_code, 404, path)
