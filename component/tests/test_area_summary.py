import datetime
import io
import json
import shutil
import tempfile
from unittest import mock

import numpy as np
from django.contrib.gis.geos import Polygon
from django.core.files.base import ContentFile
from django.http import HttpResponse
from django.test import TestCase, override_settings
from openpyxl import Workbook
from PIL import Image, ImageDraw

from avni.tests.support import make_city, make_slum
from component import area_summary, heat_map
from component.models import AreaSummarySetting, HeatMapClass, HeatMapLayer, Metadata, Section

COLOURS = ["#2c83b9", "#ffffc1", "#d7191b"]
DOTS = [(60, 50), (340, 60), (330, 250), (70, 240)]
STEP = 2e-5
WEST, NORTH = 74.40, 16.70


def to_lng_lat(col, row):
    return WEST + col * STEP, NORTH - row * STEP


def synthetic_images():
    """A 3-class map inside a white margin, and a copy with a green-ringed dot on each control point."""
    plain = Image.new("RGB", (400, 300), (255, 255, 255))
    draw = ImageDraw.Draw(plain)
    for i, colour in enumerate(COLOURS):
        draw.rectangle([40 + i * 107, 30, 40 + (i + 1) * 107, 270], fill=heat_map.rgb_of(colour))
    marked = plain.copy()
    draw = ImageDraw.Draw(marked)
    for col, row in DOTS:
        draw.ellipse([col - 18, row - 18, col + 18, row + 18], fill=(0, 150, 0))
        draw.ellipse([col - 10, row - 10, col + 10, row + 10], fill=(255, 0, 0))
    files = []
    for image in (plain, marked):
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        buffer.seek(0)
        files.append(buffer)
    return files


def points_sheet(points):
    book = Workbook()
    sheet = book.active
    sheet.append(["Point No", "Lat", "Long"])
    for i, (lat, lng) in enumerate(points, 1):
        sheet.append([i, lat, lng])
    buffer = io.BytesIO()
    book.save(buffer)
    buffer.seek(0)
    return buffer


def control_points():
    return [(to_lng_lat(col, row)[1], to_lng_lat(col, row)[0]) for col, row in DOTS]


class CoordinateTests(TestCase):
    def test_degrees_minutes_seconds(self):
        self.assertAlmostEqual(heat_map.parse_coordinate(' 16°43\'23.56"N'), 16.723211, places=5)
        self.assertAlmostEqual(heat_map.parse_coordinate('74°26\'57.54"E'), 74.449317, places=5)
        self.assertAlmostEqual(heat_map.parse_coordinate('12°30\'0"S'), -12.5)

    def test_decimal(self):
        self.assertEqual(heat_map.parse_coordinate("74.5"), 74.5)
        self.assertEqual(heat_map.parse_coordinate(16.7), 16.7)

    def test_unreadable(self):
        with self.assertRaises(heat_map.HeatMapError):
            heat_map.parse_coordinate("north")

    def test_points_sheet(self):
        for got, want in zip(heat_map.read_points(points_sheet(control_points())), control_points()):
            self.assertAlmostEqual(got[0], want[0], places=9)
            self.assertAlmostEqual(got[1], want[1], places=9)

    def test_points_sheet_needs_three(self):
        with self.assertRaises(heat_map.HeatMapError):
            heat_map.read_points(points_sheet(control_points()[:2]))


class PinningTests(TestCase):
    def test_pins_classifies_and_reads_colours(self):
        plain, marked = synthetic_images()
        overlay, bounds, error, colours = heat_map.build_overlay(plain, marked, control_points())
        self.assertLess(error, 5)
        self.assertEqual(colours, COLOURS)
        expected = (WEST, NORTH - 300 * STEP, WEST + 400 * STEP, NORTH)
        for got, want in zip(bounds, expected):
            self.assertAlmostEqual(got, want, delta=3 * STEP)
        self.assertEqual(overlay.mode, "P")
        values = set(np.unique(np.asarray(overlay)).tolist())
        self.assertEqual(values, {0, 1, 2, heat_map.BACKGROUND})

    def test_wrong_points_are_refused(self):
        plain, marked = synthetic_images()
        points = control_points()
        points[0] = (points[0][0] + 0.01, points[0][1])
        with self.assertRaises(heat_map.HeatMapError):
            heat_map.build_overlay(plain, marked, points)

    def test_missing_marks_are_refused(self):
        plain, _ = synthetic_images()
        plain.seek(0)
        copy = io.BytesIO(plain.read())
        plain.seek(0)
        with self.assertRaises(heat_map.HeatMapError):
            heat_map.build_overlay(plain, copy, control_points())


class ClassCountTests(TestCase):
    def setUp(self):
        self.classes = np.zeros((10, 10), dtype=np.uint8)
        self.classes[:, 5:] = 1
        self.bounds = (0.0, 0.0, 10.0, 10.0)

    def test_counts_pixels_inside(self):
        square = Polygon(((0, 0), (0, 10), (10, 10), (10, 0), (0, 0)))
        self.assertEqual(heat_map.class_counts(self.classes, self.bounds, square, 2), [50, 50])

    def test_small_shape_takes_its_centre_pixel(self):
        tiny = Polygon(((7.1, 3.1), (7.1, 3.2), (7.2, 3.2), (7.2, 3.1), (7.1, 3.1)))
        self.assertEqual(heat_map.class_counts(self.classes, self.bounds, tiny, 2), [0, 1])

    def test_main_class_prefers_hotter_on_tie(self):
        self.assertEqual(area_summary.main_class([5, 5]), 1)
        self.assertIsNone(area_summary.main_class([0, 0]))


class LabelTests(TestCase):
    def test_labels(self):
        self.assertEqual(HeatMapClass(colour="#000000", order=0, high=37.72).label(), "≤ 37.72")
        self.assertEqual(HeatMapClass(colour="#000000", order=0, low=37.72, high=40.68).label(), "37.72 – 40.68")
        self.assertEqual(HeatMapClass(colour="#000000", order=0, low=49.55).label(), "> 49.55")
        self.assertEqual(HeatMapClass(colour="#000000", order=0).label(), "")


def layers(**sections):
    return area_summary.Layers({
        section: {name: list(value) for name, value in items.items()} for section, items in sections.items()
    })


def households(**names):
    return {name: (count, "households", "F") for name, count in names.items()}


class MeasureTests(TestCase):
    def test_rates_skip_slums_with_few_answers_but_counts_do_not(self):
        answered = layers(**{
            area_summary.SANITATION: households(**{"Own toilet": 30, "Use CTB": 70}),
            area_summary.OCCUPANCY: households(**{"Occupied house": 100}),
        })
        sparse = layers(**{
            area_summary.SANITATION: households(**{"Use CTB": 10}),
            area_summary.OCCUPANCY: households(**{"Occupied house": 100}),
        })
        totals = area_summary.measure_totals([answered, sparse])
        self.assertEqual(totals["toilet_block"], {"count": 80, "rate": 0.7, "slums_used": 1})

    def test_a_house_without_consent_still_counts_as_lived_in(self):
        slum = layers(**{area_summary.OCCUPANCY: households(**{
            "Occupied house": 70, area_summary.CONSENT_NOT_GIVEN: 10, "Unoccupied house": 20})})
        self.assertEqual(area_summary.key_number_totals([slum], [])["locked"], 0.2)

    def test_map_layers_in_a_section_are_not_answers(self):
        slum = layers(**{area_summary.ELECTRICITY: dict(
            households(**{"Houses with electricity connection": 98, "Houses with no electricity connection": 2}),
            **{"Location of the Light pole": (40, "count", "C")}
        )})
        self.assertEqual(area_summary.key_number_totals([slum], [])["electricity"], 0.98)

    def test_insights_need_a_clear_gap_and_enough_households(self):
        totals = {"toilet_block": {"rate": 0.2}, "kutcha_house": {"rate": 0.1}}
        children = [
            {"kind": "aw", "id": 1, "name": "A", "measures": {"toilet_block": {"count": 300, "rate": 0.5}, "kutcha_house": {"count": 200, "rate": 0.4}}},
            {"kind": "aw", "id": 2, "name": "B", "measures": {"toilet_block": {"count": 40, "rate": 0.9}}},
            {"kind": "aw", "id": 3, "name": "C", "measures": {"kutcha_house": {"count": 100, "rate": 0.12}}},
        ]
        picked = area_summary.insights(children, totals, None)
        self.assertEqual([(p["child"], p["measure"]) for p in picked], [("A", "toilet_block")])


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class EndpointTests(TestCase):
    ALLOWED = {
        "level", "level_name", "id", "name", "parent", "city", "slums", "mapped", "surveyed", "houses",
        "households", "slum_hectares", "density", "survey", "children_kind", "measures", "measure_labels",
        "insights", "ranking", "key_numbers", "topics", "heat", "status",
    }

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls._overridden_settings["MEDIA_ROOT"], ignore_errors=True)

    def setUp(self):
        self.city = make_city("Ichalkaranji")
        self.slum = make_slum(self.city, "Nimajga Mal", "NM1")
        self.slum.shape = Polygon(((74.401, 16.6955), (74.401, 16.6965), (74.402, 16.6965), (74.402, 16.6955), (74.401, 16.6955)))
        self.slum.status = True
        self.slum.save()

    def get(self, **params):
        return self.client.get("/component/area-summary/", params)

    def test_bad_level(self):
        self.assertEqual(self.get(level="state", id=self.city.id).status_code, 400)

    def test_off_unless_switched_on(self):
        self.assertEqual(self.get(level="city", id=self.city.id).status_code, 403)
        AreaSummarySetting.objects.create(city=self.city, admin_ward_level=False)
        self.assertEqual(self.get(level="city", id=self.city.id).status_code, 200)
        aw = self.slum.electoral_ward.administrative_ward
        self.assertEqual(self.get(level="aw", id=aw.id).status_code, 403)
        self.assertEqual(area_summary.enabled_levels(self.city.id), ["city", "ew"])

    def test_only_listed_keys_are_returned(self):
        AreaSummarySetting.objects.create(city=self.city)
        for level, area_id in (("city", self.city.id), ("aw", self.slum.electoral_ward.administrative_ward_id), ("ew", self.slum.electoral_ward_id)):
            response = self.get(level=level, id=area_id)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(set(response.json()), self.ALLOWED)

    def test_login_only_layers_and_household_lists_are_never_stored(self):
        section = Section.objects.create(name="Annexure I status", order=1)
        Metadata.objects.create(
            name="Eligible", section=section, level="H", type="F", authenticate=True, visible=True, order=1, code="x:y",
            display_type="M", blob={},
        )
        payload = {
            "Annexure I status": {"Eligible": {"type": "F", "child": ["12", "13"]}},
            "Ownership status of structure": {"Tenant": {"type": "F", "child": ["H9914", "H9915", "H9916"]}},
        }
        with mock.patch.object(area_summary.views, "get_component", return_value=HttpResponse(json.dumps(payload))):
            figures = area_summary.build_slum_figures(self.slum.id)
        self.assertEqual(figures["layers"], {"Ownership status of structure": {"Tenant": [3, "households", "F"]}})
        self.assertNotIn("H9914", json.dumps(figures))

    def test_survey_in_progress_is_reported(self):
        setting = AreaSummarySetting.objects.create(city=self.city)
        self.assertFalse(self.get(level="city", id=self.city.id).json()["status"]["in_progress"])
        setting.survey_in_progress = True
        setting.save()
        self.assertTrue(self.get(level="city", id=self.city.id).json()["status"]["in_progress"])

    def test_wards_are_grouped_when_asked(self):
        AreaSummarySetting.objects.create(city=self.city)
        other = make_slum(self.city, "Kala Nagar", "KN1")
        other.status = True
        other.save()
        first = self.get(level="city", id=self.city.id).json()
        self.assertEqual(first["slums"], 2)
        other.electoral_ward = self.slum.electoral_ward
        other.save()
        ew = self.get(level="ew", id=self.slum.electoral_ward_id).json()
        self.assertEqual(ew["slums"], 2)

    def heat_layer(self, published=True):
        overlay = Image.new("P", (100, 100), heat_map.BACKGROUND)
        overlay.putpalette([255, 0, 0, 0, 0, 255] + [255, 255, 255] * 254)
        ImageDraw.Draw(overlay).rectangle([0, 0, 99, 99], fill=1)
        buffer = io.BytesIO()
        overlay.save(buffer, format="PNG", transparency=heat_map.BACKGROUND)
        layer = HeatMapLayer(
            city=self.city, taken_on=datetime.date(2026, 5, 1), published=published,
            west=74.40, south=16.69, east=74.41, north=16.70,
            source_image="heat_maps/source/a.png", points_image="heat_maps/source/b.png", points_file="heat_maps/source/c.xlsx",
        )
        layer.save()
        layer.image.save("heat-map-test.png", ContentFile(buffer.getvalue()))
        HeatMapClass.objects.create(layer=layer, order=0, colour="#2c83b9", high=46.59)
        HeatMapClass.objects.create(layer=layer, order=1, colour="#d7191b", low=46.59)
        return layer

    def test_heat_maps_give_each_slum_its_class(self):
        self.heat_layer()
        data = self.client.get("/component/heat-maps/{}/".format(self.city.id)).json()
        self.assertEqual(len(data["layers"]), 1)
        self.assertEqual(data["layers"][0]["slums"][0]["class"], 1)
        self.assertEqual(data["layers"][0]["classes"][1]["label"], "> 46.59")

    def test_unpublished_heat_maps_stay_hidden(self):
        self.heat_layer(published=False)
        self.assertEqual(self.client.get("/component/heat-maps/{}/".format(self.city.id)).json()["layers"], [])

    def test_a_layer_is_hidden_until_every_class_has_a_range(self):
        layer = self.heat_layer()
        HeatMapClass.objects.filter(layer=layer, order=1).update(low=None)
        self.assertEqual(self.client.get("/component/heat-maps/{}/".format(self.city.id)).json()["layers"], [])

    def test_summary_carries_the_heat_block(self):
        AreaSummarySetting.objects.create(city=self.city)
        self.heat_layer()
        heat = self.get(level="city", id=self.city.id).json()["heat"]
        self.assertEqual([h["month"] for h in heat], ["May 2026"])
        self.assertEqual([row["name"] for row in heat[0]["slums"]], ["Nimajga Mal"])


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class HeatMapAdminTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls._overridden_settings["MEDIA_ROOT"], ignore_errors=True)

    def setUp(self):
        from django.contrib.auth.models import User

        self.city = make_city("Ichalkaranji")
        self.client.force_login(User.objects.create_superuser("heat", "heat@example.org", "x"))

    def post(self, plain, marked, sheet):
        from django.core.files.uploadedfile import SimpleUploadedFile

        data = {
            "city": self.city.id, "title": "Land surface temperature", "taken_on": "2026-05-01", "unit": "°C",
            "source": "", "published": "on",
            "source_image": SimpleUploadedFile("heat.png", plain.getvalue(), content_type="image/png"),
            "points_image": SimpleUploadedFile("points.png", marked.getvalue(), content_type="image/png"),
            "points_file": SimpleUploadedFile("points.xlsx", sheet.getvalue()),
            "classes-TOTAL_FORMS": "0", "classes-INITIAL_FORMS": "0", "classes-MIN_NUM_FORMS": "0", "classes-MAX_NUM_FORMS": "1000",
        }
        return self.client.post("/accounts/component/heatmaplayer/add/", data, follow=True)

    def test_upload_pins_and_reads_classes_but_waits_for_ranges(self):
        plain, marked = synthetic_images()
        response = self.post(plain, marked, points_sheet(control_points()))
        self.assertEqual(response.status_code, 200)
        layer = HeatMapLayer.objects.get()
        self.assertTrue(layer.image)
        self.assertLess(layer.fit_error_m, 5)
        self.assertEqual([c.colour for c in layer.classes.all()], COLOURS)
        self.assertTrue(layer.published)
        self.assertFalse(layer.has_ranges())
        self.assertFalse(layer.is_ready())

    def test_ranges_come_from_another_year_with_the_same_colours(self):
        earlier = HeatMapLayer.objects.create(
            city=self.city, taken_on=datetime.date(2025, 5, 1), west=74.4, south=16.69, east=74.41, north=16.7,
            image="heat_maps/old.png", source_image="a.png", points_image="b.png", points_file="c.xlsx",
        )
        for order, (colour, low, high) in enumerate(zip(COLOURS, (None, 40.0, 45.0), (40.0, 45.0, None))):
            HeatMapClass.objects.create(layer=earlier, order=order, colour=colour, low=low, high=high)
        plain, marked = synthetic_images()
        self.post(plain, marked, points_sheet(control_points()))
        layer = HeatMapLayer.objects.exclude(pk=earlier.pk).get()
        self.assertEqual([c.label() for c in layer.classes.all()], ["≤ 40", "40 – 45", "> 45"])
        self.assertTrue(layer.is_ready())

    def test_a_file_that_is_not_an_image_is_refused(self):
        _, marked = synthetic_images()
        response = self.post(io.BytesIO(b"not an image"), marked, points_sheet(control_points()))
        self.assertEqual(HeatMapLayer.objects.count(), 0)
        self.assertContains(response, "heat.png")


class RefreshTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        self.city = make_city("Ichalkaranji")
        self.slum = make_slum(self.city, "Nimajga Mal", "NM1")
        self.slum.status = True
        self.slum.save()
        self.setting = AreaSummarySetting.objects.create(city=self.city)
        self.client.force_login(User.objects.create_superuser("refresh", "refresh@example.org", "x"))

    def test_job_rebuilds_every_slum_of_switched_on_cities(self):
        from django.core.management import call_command
        from notification.models import JobRun

        with mock.patch.object(area_summary, "store_slum_figures") as store:
            call_command("run_job", "area_summary", params=json.dumps({"city_ids": [self.city.id]}), stdout=io.StringIO())
        self.assertEqual([c[0][0] for c in store.call_args_list], [self.slum.id])
        self.assertEqual(JobRun.objects.latest("id").status, "success")

    def test_admin_action_refreshes_in_the_background(self):
        with mock.patch.object(area_summary, "refresh_in_background") as refresh:
            self.client.post("/accounts/component/areasummarysetting/", {
                "action": "refresh_now", "_selected_action": [self.setting.pk],
            })
        refresh.assert_called_once_with([self.slum.id])
