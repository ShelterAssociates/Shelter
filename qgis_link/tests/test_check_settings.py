"""Which data checks reach a laptop."""

from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase

from mastersheet.sheet import checks as sheet_checks
from qgis_link import checks
from qgis_link.models import Activity, CheckSetting


class CheckSettingTests(TestCase):
    def test_defaults_match_the_decision(self):
        found = checks.settings_for()
        self.assertEqual({key for key, (_, care) in found.items() if care}, set(checks.NEEDS_CARE))
        self.assertEqual({key for key, (show, _) in found.items() if not show}, set(checks.ACCOUNTS + checks.NEVER_CHECKS))

    def test_every_check_of_the_mastersheet_has_been_looked_at(self):
        self.assertEqual(set(sheet_checks.TITLES) - set(checks.SHOWN + checks.ACCOUNTS + checks.NEVER_CHECKS), set())

    def test_new_mastersheet_check_appears_with_a_default(self):
        with mock.patch.dict(sheet_checks.TITLES, {"brand_new": "Brand new"}):
            row = [row for row in checks.rows() if row["key"] == "brand_new"][0]
        self.assertEqual((row["show_to_gis"], row["needs_care"]), (False, False))

    def test_save_keeps_known_checks_only(self):
        boss = User.objects.create_superuser("boss", "boss@example.org", "pw")
        checks.save({"no_challan": (True, False), "nonsense": (True, True), "date_order": (True, True)}, boss)
        self.assertEqual(checks.settings_for()["no_challan"], (True, False))
        self.assertEqual(CheckSetting.objects.count(), 1)
        self.assertEqual(Activity.objects.get().detail["changed"], 1)

    def test_cup_checks_cannot_be_switched_on(self):
        checks.save({"cup_take_back": (True, True)}, User.objects.create_superuser("boss", "boss@example.org", "pw"))
        CheckSetting.objects.create(key="cup_followup_overdue", show_to_gis=True, needs_care=True)
        for key in checks.NEVER_CHECKS:
            self.assertEqual(checks.settings_for()[key], (False, False))
            self.assertNotIn(key, [row["key"] for row in checks.rows()])

    def test_hidden_check_needs_no_care(self):
        settings = dict(checks.settings_for(), date_order=(False, True))
        self.assertEqual(checks.seen(["date_order", "unknown"], settings), ([], False))
