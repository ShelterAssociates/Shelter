"""Houses and boundaries. Real layers bring all of these: clockwise rings, heights, two-part houses, a stray line."""

from django.contrib.gis.geos import GEOSGeometry, LineString, MultiPolygon, Point, Polygon
from django.test import SimpleTestCase, TestCase, override_settings

from avni.tests.support import make_city, make_slum
from component.models import Component, Metadata, Section
from qgis_link import shapes
from qgis_link.models import Activity, Download
from qgis_link.tests.support import make_person, signed_in

SQUARE = Polygon(((73.0, 19.0), (73.0, 19.001), (73.001, 19.001), (73.001, 19.0), (73.0, 19.0)))    # clockwise


def layer(code="HousesBaseLayer", name="Structure"):
    section, _ = Section.objects.get_or_create(name="Map", defaults={"order": 1})
    return Metadata.objects.get_or_create(code=code, defaults=dict(
        name=name, section=section, level="S", type="C", display_type="M", visible=True, order=1, blob={}))[0]


def draw(slum, number, shape=SQUARE, **kwargs):
    return Component.objects.create(metadata=layer(**kwargs), housenumber=number, object_id=slum.pk, shape=shape)


class PolygonTests(SimpleTestCase):
    def test_outline_turns_against_the_clock_and_its_hole_with_it(self):
        hole = ((73.0002, 19.0002), (73.0004, 19.0002), (73.0004, 19.0004), (73.0002, 19.0004), (73.0002, 19.0002))
        (outer, inner), = shapes.polygons(Polygon(SQUARE.coords[0], hole))
        self.assertEqual(outer[1], [73.001, 19.0])
        self.assertEqual(inner[1], [73.0002, 19.0004])

    def test_heights_go_and_places_are_rounded_to_a_centimetre(self):
        shape = GEOSGeometry("POLYGON Z ((73 19 5, 73.123456789 19 5, 73.123456789 19.1 5, 73 19 5))")
        self.assertEqual(shapes.polygons(shape), [[[[73.0, 19.0], [73.1234568, 19.0], [73.1234568, 19.1], [73.0, 19.0]]]])

    def test_an_outline_without_area_is_left_out(self):
        self.assertEqual(shapes.polygons(Polygon(((1, 1), (1, 1), (1, 1), (1, 1)))), [])

    def test_only_polygons_count(self):
        self.assertEqual(shapes.polygons(LineString((0, 0), (1, 1))), [])
        self.assertEqual(shapes.polygons(Point(1, 1)), [])
        self.assertEqual(len(shapes.polygons(MultiPolygon(SQUARE, SQUARE))), 2)


@override_settings(QGIS_ENABLED=True)
class HouseRouteTests(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)
        self.person = make_person("asha.gis")
        self.sign_in, self.headers = signed_in(self.person)

    def houses(self, slum=None):
        return self.client.get("/qgis/api/slums/{}/houses/".format((slum or self.slum).pk), **self.headers)

    def test_houses_of_a_slum(self):
        for number in ("0035/2", "22a", "35.0"):
            draw(self.slum, number)
        draw(self.slum, "T1", code="Toilets", name="Toilets")
        answer = self.houses().json()
        self.assertEqual([found["properties"] for found in answer["features"]], [
            {"house_no": "35/2", "raw": "0035/2"}, {"house_no": "22A", "raw": "22a"}, {"house_no": "35", "raw": "35.0"}])
        self.assertEqual((answer["type"], answer["total"], answer["skipped"]), ("FeatureCollection", 3, 0))
        self.assertEqual((answer["slum_id"], answer["slum_name"]), (self.slum.pk, self.slum.name))
        self.assertTrue(answer["shape"])
        self.assertEqual(Download.objects.get().rows, 3)
        self.assertEqual(Activity.objects.get(kind="download").detail["what"], "houses")

    def test_slum_with_no_houses_gives_an_empty_collection(self):
        answer = self.houses().json()
        self.assertEqual((answer["features"], answer["total"]), ([], 0))

    def test_non_polygon_is_skipped_and_counted(self):
        draw(self.slum, "1")
        draw(self.slum, "2", LineString((73, 19), (73.1, 19.1)))
        answer = self.houses().json()
        self.assertEqual((answer["total"], answer["skipped"]), (1, 1))

    def test_a_house_drawn_twice_is_sent_twice(self):
        draw(self.slum, "35")
        draw(self.slum, "0035")
        self.assertEqual([f["properties"]["house_no"] for f in self.houses().json()["features"]], ["35", "35"])

    def test_boundaries_hold_only_this_city(self):
        make_slum(make_city("Pune"), name="Elsewhere", code="EL1")
        answer = self.client.get("/qgis/api/cities/{}/boundaries/".format(self.city.pk), **self.headers).json()
        self.assertEqual([f["properties"] for f in answer["slums"]["features"]],
                         [{"id": self.slum.pk, "name": self.slum.name, "code": "LN1"}])
        self.assertEqual([len(answer[key]["features"]) for key in ("admin_wards", "electoral_wards")], [1, 1])
        self.assertTrue(answer["ward_code"])

    def test_other_city_is_refused(self):
        other = make_slum(make_city("Pune"), name="Elsewhere", code="EL1")
        city_id = other.electoral_ward.administrative_ward.city_id
        for response in (self.houses(other), self.client.get("/qgis/api/cities/{}/boundaries/".format(city_id), **self.headers)):
            self.assertEqual((response.status_code, response.json()), (403, {"error": "not_allowed"}))
