"""A slum boundary uploaded on either screen, or drawn in admin, is saved on the overall map and in the slum-wise layer."""

from unittest import mock

from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.geos import LineString, Polygon
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from avni.tests.support import make_city, make_slum
from component import boundaries, changes as component_changes
from component.models import Component, ComponentChange, Section
from component.tests.test_avni_map import make_metadata
from master.models import ElectoralWard, Slum
from notification.services.morning_digest import kml_item

UPLOAD_URL = "/component/"


def box(x=73.1, y=18.1, width=0.002):
    right, top = round(x + width, 6), round(y + 0.002, 6)
    return Polygon(((x, y), (x, top), (right, top), (right, y), (x, y)))


OLD, NEW, FAR = box(), box(width=0.0025), box(x=73.4)
CROSSED = Polygon(((73.1, 18.1), (73.102, 18.102), (73.102, 18.1), (73.1, 18.102), (73.1, 18.1)))


def placemark(name, shape, number="1", **wards):
    data = dict({"ID": number}, **wards)
    points = " ".join("{},{},0".format(x, y) for x, y in (shape.coords if shape.geom_type == "LineString" else shape.coords[0]))
    drawn = ("<LineString><coordinates>{} </coordinates></LineString>" if shape.geom_type == "LineString" else
             "<Polygon><outerBoundaryIs><LinearRing><coordinates>{} </coordinates></LinearRing></outerBoundaryIs></Polygon>")
    return "<Placemark><name>{}</name><ExtendedData><SchemaData>{}</SchemaData></ExtendedData>{}</Placemark>".format(
        name, "".join('<SimpleData name="{}">{}</SimpleData>'.format(k, v) for k, v in data.items()), drawn.format(points))


def kml(*placemarks, folder="SlumBoundary"):
    text = ('<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document><Folder>'
            "<name>{}</name>{}</Folder></Document></kml>").format(folder, "".join(placemarks))
    return SimpleUploadedFile("boundary.kml", text.encode("utf-8"))


@override_settings(DEBUG=False)
class BoundaryCase(TestCase):
    def setUp(self):
        self.city = make_city()
        section = Section.objects.create(name="Structures", order=1)
        self.metadata = make_metadata("Slum boundary", section, boundaries.BOUNDARY_CODE)
        self.roads = make_metadata("Roads", section, "Roads")
        self.slum = make_slum(self.city, name="Slum A", code="A1")
        boundaries.save_overall(self.slum, OLD)
        self.slum.refresh_from_db()
        boundaries.save_layer(self.slum, OLD)
        self.client.force_login(User.objects.create_superuser("root", "r@example.org", "x"))

    def assert_overall(self, shape, slum=None):
        self.assertTrue(boundaries.is_same(Slum.objects.get(id=(slum or self.slum).id).shape, shape))

    def assert_layer(self, *shapes, slum=None):
        saved = boundaries.layer_shapes(slum or self.slum)
        self.assertEqual(len(saved), len(shapes))
        for shape in shapes:
            self.assertTrue(any(boundaries.is_same(shape, one) for one in saved))

    def assert_unchanged(self):
        self.assert_overall(OLD)
        self.assert_layer(OLD)
        self.assertFalse(ComponentChange.objects.exists())


class SlumWiseUploadTests(BoundaryCase):
    def upload(self, *placemarks, both=True, folder="SlumBoundary", **extra):
        data = {"level": "Slum", "City": self.city.id, "slum_name": self.slum.id, "kml_file": kml(*placemarks, folder=folder)}
        if both:
            data["update_both"] = "on"
        data.update(extra)
        return self.client.post(UPLOAD_URL, data, HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def test_page_has_the_tick_on(self):
        page = self.client.get(UPLOAD_URL).content.decode()
        self.assertRegex(page, r'<input type="checkbox" name="update_both"[^>]*checked')
        self.assertIn("sweetalert2-11.4.8.all.min.js", page)

    def test_tick_on_updates_both_places_and_keeps_the_old_outlines(self):
        response = self.upload(placemark("Slum A", NEW)).json()
        self.assertTrue(response["success"])
        self.assertIn("overall map and in the slum-wise layer", response["boundary_note"])
        self.assert_overall(NEW)
        self.assert_layer(NEW)
        change = ComponentChange.objects.get()
        old = change.details["boundary"]["old"][0]
        self.assertTrue(boundaries.is_same(boundaries.as_geometry(old["overall"]), OLD))
        self.assertEqual(len(old["slum_wise"]), 1)
        self.assertIn("overall map and in the slum-wise layer", kml_item(change)["what"])

    def test_tick_off_updates_only_the_layer(self):
        self.assertIn("slum-wise layer only", self.upload(placemark("Slum A", NEW), both=False).json()["boundary_note"])
        self.assert_overall(OLD)
        self.assert_layer(NEW)

    def test_file_without_a_boundary_leaves_the_boundary_alone(self):
        response = self.upload(placemark("Road", LineString((73.1, 18.1), (73.11, 18.11))), folder="Roads").json()
        self.assertTrue(response["success"])
        self.assertEqual(response["boundary_note"], "")
        self.assert_overall(OLD)
        self.assert_layer(OLD)

    def test_far_outline_waits_for_confirmation(self):
        response = self.upload(placemark("Slum A", FAR)).json()
        self.assertTrue(response["needs_confirm"])
        self.assertIn("Slum A", response["warnings"][0])
        self.assertIn("km", response["warnings"][0])
        self.assert_unchanged()
        self.assertTrue(self.upload(placemark("Slum A", FAR), confirmed="true").json()["success"])
        self.assert_overall(FAR)
        self.assert_layer(FAR)

    def test_touching_parts_are_joined_for_the_overall_map(self):
        left, right = box(width=0.001), box(x=73.101, width=0.0015)
        self.upload(placemark("1", left), placemark("2", right, number="2"))
        self.assert_overall(NEW)
        self.assert_layer(left, right)

    def test_separate_parts_and_lines_change_only_the_layer(self):
        left, right = box(width=0.0005), box(x=73.1012, width=0.0005)
        note = self.upload(placemark("1", left), placemark("2", right, number="2")).json()["boundary_note"]
        self.assertIn("2 separate parts", note)
        self.assert_overall(OLD)
        self.assert_layer(left, right)
        line = LineString((73.1, 18.1), (73.102, 18.102))
        self.assertIn("not a closed area", self.upload(placemark("1", line)).json()["boundary_note"])
        self.assert_overall(OLD)

    def test_neither_place_changes_when_one_cannot_be_saved(self):
        with mock.patch.object(boundaries, "save_overall", side_effect=RuntimeError("db down")):
            self.assertEqual(self.upload(placemark("Slum A", NEW)).status_code, 400)
        self.assert_unchanged()

    def test_deleting_the_layer_keeps_the_overall_map(self):
        self.client.post("/component/delete_component/", {
            "object_id": self.slum.id, "comp_name": "Slum boundary", "reason": "Wrong"})
        self.assert_layer()
        self.assert_overall(OLD)

    def test_uploader_without_the_slum_permission_updates_both(self):
        user = User.objects.create_user("gis", password="x", is_staff=True)
        user.user_permissions.add(Permission.objects.get_or_create(
            codename="can_upload_KML", content_type=ContentType.objects.get_for_model(Component),
            defaults={"name": "Can upload KML"})[0])
        self.client.force_login(user)
        self.upload(placemark("Slum A", NEW))
        self.assert_overall(NEW)


class CityUploadTests(BoundaryCase):
    def upload(self, *placemarks, both=True, **extra):
        data = dict({"file": kml(*placemarks), "chk_delete": "false", "update_both": "true" if both else "false"}, **extra)
        return self.client.post(reverse("admin:slum-kml-upload", args=[self.city.pk]), data).json()

    def test_tick_on_replaces_every_old_piece_in_the_layer(self):
        Component.objects.create(metadata=self.metadata, housenumber="2", shape=box(x=73.11), object_id=self.slum.id,
                                 content_type=ContentType.objects.get_for_model(Slum))
        response = self.upload(placemark("Slum A", NEW), confirmed="true")
        self.assertTrue(response["status"])
        self.assert_overall(NEW)
        self.assert_layer(NEW)
        change = ComponentChange.objects.get()
        self.assertEqual(change.city, self.city)
        self.assertEqual(len(change.details["boundary"]["old"][0]["slum_wise"]), 2)

    def test_tick_off_updates_only_the_overall_map(self):
        self.upload(placemark("Slum A", NEW), both=False)
        self.assert_overall(NEW)
        self.assert_layer(OLD)

    def test_new_slum_gets_both(self):
        self.assertIn("Created 1", self.upload(placemark("Slum B", NEW))["message"])
        slum = Slum.objects.get(name="Slum B")
        self.assert_layer(NEW, slum=slum)
        self.assertIsNotNone(slum.electoral_ward)

    def test_far_outlines_are_listed_together_and_nothing_is_saved(self):
        other = make_slum(self.city, name="Slum C", code="C1")
        boundaries.save_overall(other, OLD)
        response = self.upload(placemark("Slum A", FAR), placemark("Slum C", FAR), placemark("Slum B", NEW))
        self.assertTrue(response["needs_confirm"])
        self.assertEqual(len(response["warnings"]), 2)
        self.assert_unchanged()
        self.assertFalse(Slum.objects.filter(name="Slum B").exists())

    def test_broken_outline_refuses_the_whole_file_by_name(self):
        response = self.upload(placemark("Slum B", NEW), placemark("Slum A", CROSSED))
        self.assertFalse(response["status"])
        self.assertIn("Slum A", response["message"])
        self.assert_unchanged()
        self.assertFalse(Slum.objects.filter(name="Slum B").exists())

    def test_slum_keeps_its_ward_unless_the_file_names_another(self):
        make_slum(self.city, name="Slum C", code="C1")
        other = ElectoralWard.objects.get(name="Slum C ward")
        boundaries.save_overall(Slum.objects.get(name="Slum C"), OLD)
        self.upload(placemark("Slum A", NEW, Admin="Slum A admin", Electoral="Slum A ward"), placemark("Slum C", NEW))
        self.assertEqual(Slum.objects.get(name="Slum C").electoral_ward, other)
        self.upload(placemark("Slum A", NEW, Admin="No such", Electoral="No such"))
        self.assertEqual(Slum.objects.get(id=self.slum.id).electoral_ward, self.slum.electoral_ward)
        self.upload(placemark("Slum A", NEW, Admin="Slum C admin", Electoral="Slum C ward"))
        self.assertEqual(Slum.objects.get(id=self.slum.id).electoral_ward, other)

    def test_nothing_is_saved_when_the_history_cannot_be_kept(self):
        with mock.patch.object(component_changes, "record", side_effect=RuntimeError("db down")):
            self.assertFalse(self.upload(placemark("Slum A", NEW))["status"])
        self.assert_unchanged()


class DrawnByHandTests(BoundaryCase):
    def setUp(self):
        super().setUp()
        Group.objects.create(name="city:Thane")  # the admin offers wards of cities that have a group

    def save(self, shape, both=True, **extra):
        data = dict({"name": "Slum A", "electoral_ward": self.slum.electoral_ward_id, "shape": shape, "odf_status": "OD",
                     "status": "on", "shelter_slum_code": "A1"}, **extra)
        if both:
            data["update_both"] = "on"
        response = self.client.post(reverse("admin:master_slum_change", args=[self.slum.pk]), data)
        self.assertEqual(response.status_code, 302, response.context and response.context["errors"])

    def test_changed_boundary_goes_to_both(self):
        self.save(NEW.wkt)
        self.assert_overall(NEW)
        self.assert_layer(NEW)
        self.assertEqual(ComponentChange.objects.count(), 1)

    def test_tick_off_changes_only_the_overall_map(self):
        self.save(NEW.wkt, both=False)
        self.assert_overall(NEW)
        self.assert_layer(OLD)

    def test_other_edits_do_not_touch_a_layer_that_differs(self):
        boundaries.save_layer(self.slum, NEW)
        self.save(OLD.ewkt, description="New note")
        self.assertEqual(Slum.objects.get(id=self.slum.id).description, "New note")
        self.assert_layer(NEW)
        self.assertFalse(ComponentChange.objects.exists())
