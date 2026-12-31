"""The components list tells staff when each layer was uploaded and last modified."""

from datetime import datetime

import pytz

from component.models import Component, ComponentChange
from component.tests.test_boundary_upload import NEW, UPLOAD_URL, BoundaryCase, LineString, kml, placemark
from django.urls import reverse
from notification.services.morning_digest import kml_items

ROAD = placemark("Road", LineString((73.1, 18.1), (73.11, 18.11)))


def day(number, hour=12):
    return pytz.timezone("Asia/Kolkata").localize(datetime(2026, 12, number, hour))


class LayerDatesTests(BoundaryCase):
    def upload(self, *placemarks, folder="Roads", on=None):
        response = self.client.post(UPLOAD_URL, {
            "level": "Slum", "City": self.city.id, "slum_name": self.slum.id, "kml_file": kml(*placemarks, folder=folder),
        }, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        if on:
            self.move_last(on)
        return response

    def move_last(self, on):
        ComponentChange.objects.filter(id=ComponentChange.objects.latest("id").id).update(created_on=on)
        Component.objects.update(updated_on=on)

    def dates(self, name="Roads"):
        rows = self.client.get("/component/get_component_list/", {"object_id": self.slum.id}).json()
        return next(row for row in rows if row["name"] == name).get("dates")

    def test_first_upload_and_last_change(self):
        self.upload(ROAD, on=day(20))
        self.assertEqual(self.dates(), {"uploaded": "Uploaded 20 Dec 2026", "modified": "Last modified 20 Dec 2026 by root"})
        self.upload(ROAD, on=day(24))
        self.assertEqual(self.dates(), {"uploaded": "Uploaded 20 Dec 2026", "modified": "Last modified 24 Dec 2026 by root"})

    def test_date_is_the_indian_day(self):
        self.upload(ROAD, on=day(20, hour=1))
        self.assertEqual(self.dates()["uploaded"], "Uploaded 20 Dec 2026")

    def test_metric_change_counts_as_modified(self):
        self.upload(ROAD, on=day(20))
        self.client.post("/component/set_component_metric/", {
            "object_id": self.slum.id, "comp_name": "Roads", "value": "12", "unit": "m", "reason": "Measured"})
        self.move_last(day(26))
        self.assertIn("26 Dec 2026", self.dates()["modified"])

    def test_layer_older_than_the_history_does_not_claim_a_date(self):
        Component.objects.update(created_on=None, updated_on=None)  # as rows older than the dates are
        self.assertEqual(self.dates("Slum boundary"), {"uploaded": "Upload date not recorded", "modified": ""})
        self.upload(ROAD, on=day(10))
        Component.objects.filter(metadata=self.metadata).update(updated_on=None)
        self.assertEqual(self.dates("Slum boundary"), {
            "uploaded": "Uploaded before 10 Dec 2026", "modified": "No change recorded since"})
        self.upload(placemark("Slum A", NEW), folder="SlumBoundary", on=day(22))
        self.assertEqual(self.dates("Slum boundary")["uploaded"], "Uploaded on or before 22 Dec 2026")

    def test_delete_and_upload_again_keeps_the_first_date(self):
        self.upload(ROAD, on=day(20))
        self.client.post("/component/delete_component/", {
            "object_id": self.slum.id, "comp_name": "Roads", "reason": "Redrawn"})
        self.move_last(day(21))
        self.upload(ROAD, on=day(23))
        self.assertEqual(self.dates()["uploaded"], "Uploaded 20 Dec 2026")
        self.assertIn("23 Dec 2026", self.dates()["modified"])

    def test_boundary_from_the_city_page_counts(self):
        self.client.post(reverse("admin:slum-kml-upload", args=[self.city.pk]), {
            "file": kml(placemark("Slum A", NEW)), "chk_delete": "false", "update_both": "true"})
        self.move_last(day(27))
        self.assertIn("27 Dec 2026", self.dates("Slum boundary")["modified"])

    def test_partly_saved_upload_is_dated_but_stays_out_of_the_email(self):
        two = kml(ROAD).read().replace(b"SlumBoundary", b"Roads").replace(
            b"</Document>", b"<Folder><name>Unknown</name>" + ROAD.encode() + b"</Folder></Document>")
        from django.core.files.uploadedfile import SimpleUploadedFile
        response = self.client.post(UPLOAD_URL, {
            "level": "Slum", "City": self.city.id, "slum_name": self.slum.id, "kml_file": SimpleUploadedFile("two.kml", two),
        }, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        self.assertFalse(response["success"])
        self.move_last(day(20))
        self.assertIn("20 Dec 2026", self.dates()["uploaded"])
        self.assertEqual(kml_items(day(1), day(30)), [])

    def test_an_edit_made_on_the_component_itself_counts(self):
        self.upload(ROAD, on=day(20))
        Component.objects.filter(metadata=self.roads).update(updated_on=day(28))
        self.assertEqual(self.dates()["modified"], "Last modified 28 Dec 2026")

    def test_only_staff_see_dates_and_names(self):
        self.upload(ROAD, on=day(20))
        self.client.logout()
        self.assertIsNone(self.dates())
