"""Sending the donor card to the PDF service and getting the file back."""

from unittest import mock

import requests
from django.test import TestCase, override_settings

from reports.services import donor_pdf
from reports.services.donor_card import card_data
from reports.tests.support import make_month


class Answer:
    def __init__(self, status_code, content=b""):
        self.status_code = status_code
        self.content = content


@override_settings(PDF_SERVICE_URL="http://pdf.test/generate-pdf", PDF_FETCH_URL="http://pdf.test/fetch-pdf",
                   PDF_SECRET_KEY="k")
class DonorPdfTests(TestCase):
    def test_file_name_names_the_sponsor_month_and_version(self):
        card = card_data(make_month())

        self.assertEqual(donor_pdf.file_name(card, "v2"), "Donor_Monthly_Report_HDFCLife_Feb_2026_v2")

    def test_file_name_survives_a_missing_sponsor(self):
        card = card_data(make_month(sponsor=False))

        self.assertEqual(donor_pdf.file_name(card, "DRAFT"), "Donor_Monthly_Report_Shelter_Feb_2026_DRAFT")

    def test_file_name_has_only_safe_characters(self):
        card = card_data(make_month())
        card["project"]["sponsor_name"] = "WP&E Technologies / Pune"

        self.assertEqual(donor_pdf.file_name(card, "v1"), "Donor_Monthly_Report_WP_E_Technologies___Pune_Feb_2026_v1")

    def test_send_posts_the_html_under_the_report_id(self):
        with mock.patch("reports.services.donor_pdf.requests.post", return_value=Answer(200)) as post:
            sent = donor_pdf.send_to_pdf_service("<html></html>", "7-v1", "Card_v1")

        self.assertTrue(sent)
        body = post.call_args[1]["json"]
        self.assertEqual((body["report_id"], body["report_type"], body["file_name"], body["force_generate"]),
                         ("7-v1", "donor_report", "Card_v1", True))
        self.assertEqual(post.call_args[1]["headers"], {"X-PDF-KEY": "k"})

    def test_service_down_is_false_not_an_error(self):
        for failure in (requests.exceptions.ConnectionError(), requests.exceptions.Timeout()):
            with mock.patch("reports.services.donor_pdf.requests.post", side_effect=failure):
                self.assertFalse(donor_pdf.send_to_pdf_service("<html></html>", "7-v1", "Card_v1"))

    def test_a_refusal_from_the_service_is_false(self):
        with mock.patch("reports.services.donor_pdf.requests.post", return_value=Answer(500)):
            self.assertFalse(donor_pdf.send_to_pdf_service("<html></html>", "7-v1", "Card_v1"))

    def test_fetch_returns_the_file_or_nothing(self):
        with mock.patch("reports.services.donor_pdf.requests.get", return_value=Answer(200, b"%PDF-1.7")) as get:
            self.assertEqual(donor_pdf.fetch_pdf("7-v1"), b"%PDF-1.7")
        self.assertEqual(get.call_args[1]["params"], {"report_id": "7-v1", "report_type": "donor_report"})
        with mock.patch("reports.services.donor_pdf.requests.get", return_value=Answer(404)):
            self.assertIsNone(donor_pdf.fetch_pdf("7-v1"))
        with mock.patch("reports.services.donor_pdf.requests.get", side_effect=requests.exceptions.ConnectionError()):
            self.assertIsNone(donor_pdf.fetch_pdf("7-v1"))


class SeedScriptTests(TestCase):
    """reports/donor_reports_seed_data.py is run with `manage.py shell < file`."""

    def run_seed(self):
        import os
        from django.apps import apps
        path = os.path.join(apps.get_app_config("reports").path, "donor_reports_seed_data.py")
        exec(compile(open(path).read(), path, "exec"), {})

    def test_seed_attaches_icons_once_and_keeps_existing_ones(self):
        import shutil
        import tempfile
        from reports.models import BeneficiaryIndicator, Deliverable

        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, True)
        with override_settings(MEDIA_ROOT=media):
            self.run_seed()
            toilet = Deliverable.objects.get(name="One Home One Toilet")
            first_icon = toilet.icon.name
            self.run_seed()

            self.assertTrue(first_icon.startswith("deliverable_icons/deliverable_ohot"))
            self.assertEqual(Deliverable.objects.get(name="One Home One Toilet").icon.name, first_icon)
            self.assertTrue(BeneficiaryIndicator.objects.get(name="Male Beneficiaries").icon)
            self.assertEqual(Deliverable.objects.count(), 4)
