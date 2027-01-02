"""The health answer of one slum."""

from django.test import override_settings
from django.utils import timezone

from component.models import AreaSummarySetting
from qgis_link.models import ProblemReport, SlumVerdict
from qgis_link.tests.test_gaps import register
from qgis_link.tests.test_rows import SlumCase
from qgis_link.tests.test_shapes import draw
from survey.models import SlumDataVersion, SlumSyncSetting, SyncDuplicate


@override_settings(QGIS_ENABLED=True)
class HealthTests(SlumCase):
    def health(self):
        response = self.get("slums/{}/health/".format(self.slum.pk))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_a_slum_nobody_has_looked_at(self):
        found = self.health()
        self.assertEqual(found["verdict"], {"key": "not_reviewed", "title": "Not reviewed", "note": "", "set_on": None})
        self.assertEqual((found["survey_in_progress"], found["sync_enabled"], found["version_started_on"],
                          found["version_waiting"], found["synced_on"]), (False, True, None, False, None))
        self.assertEqual(set(found["gaps"].values()), {0})

    def test_health_reads_sync_switch_version_and_duplicates(self):
        now = timezone.now()
        SlumSyncSetting.objects.create(slum=self.slum, sync_enabled=False)
        SlumDataVersion.objects.create(slum=self.slum, version=2, started_on=now)
        AreaSummarySetting.objects.create(city=self.city, survey_in_progress=True)
        SlumVerdict.objects.create(slum=self.slum, verdict="under_review", note="Row 4 is being drawn again", set_on=now)
        ProblemReport.objects.create(slum=self.slum, kind="other", sent_on=now)
        for kind, status in (("household", "open"), ("household", "resolved"), ("encounter", "open")):
            SyncDuplicate.objects.create(provider="avni", kind=kind, key=kind + status, slum=self.slum, status=status,
                                         household_number="35")
        found = self.health()
        self.assertEqual((found["sync_enabled"], found["survey_in_progress"], found["version_waiting"]), (False, True, True))
        self.assertEqual(found["version_started_on"], timezone.localtime(now).date().isoformat())
        self.assertEqual((found["open_duplicates"], found["open_reports"]), (1, 1))
        self.assertEqual((found["verdict"]["title"], found["verdict"]["note"]), ("Under review", "Row 4 is being drawn again"))
        self.assertTrue(found["verdict"]["set_on"].endswith("+05:30"))

    def test_no_household_figure_without_the_mastersheet_permission(self):
        register(self.slum, "12")
        draw(self.slum, "7")
        self.person.user_permissions.clear()
        found = self.health()
        self.assertIsNone(found["gaps"])
        for name in ("surveyed_not_on_map", "on_map_not_surveyed", "number_used_twice", "on_shop_layer"):
            self.assertEqual(found[name], [], name)
        slum = self.get("cities/{}/slums/".format(self.city.pk)).json()["slums"][0]
        self.assertEqual((slum["houses"], slum["households"], slum["gaps"]), (1, None, None))

    def test_lists_hold_numbers_only(self):
        register(self.slum, "12", **{"group_og5bx85/Full_name_of_the_head_of_the_household": "Zubeida Marker",
                                     "group_el9cl08/Enter_the_10_digit_mobile_number": "9876500001"})
        for number in ("7", "35", "35"):
            draw(self.slum, number)
        response = self.get("slums/{}/health/".format(self.slum.pk))
        found = response.json()
        self.assertEqual((found["surveyed_not_on_map"], found["on_map_not_surveyed"], found["number_used_twice"]),
                         (["12"], ["7", "35"], ["35"]))
        self.assertEqual(found["gaps"], {"houses": 3, "households": 1, "surveyed_not_on_map": 1, "on_map_not_surveyed": 2,
                                         "number_used_twice": 1})
        for marker in (b"Marker", b"9876500001"):
            self.assertNotIn(marker, response.content)
