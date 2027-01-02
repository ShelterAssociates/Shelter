"""The 5.5 x 2 in presets: the plates generated for the 24 slums (Dec 2026), with the new India Post logo."""

import json
import os

from django.test import SimpleTestCase
from PIL import Image

from design_studio.services import editor
from design_studio.services.render import DesignRenderer
from design_studio.services.resources import STATIC_DIR
from design_studio.tests.support import PRESET_DIR, RESOURCES, row, worst_row

PLATE_TYPES = ("digipin", "pluscode")


def preset_5_5x2(plate_type):
    with open(os.path.join(PRESET_DIR, "{}_plate_5_5x2.json".format(plate_type))) as handle:
        return json.load(handle)


def element(spec, element_id):
    return next(item for item in spec["elements"] if item["id"] == element_id)


class Preset55x2Tests(SimpleTestCase):
    def test_presets_pass_the_editor_checks(self):
        for plate_type in PLATE_TYPES:
            self.assertEqual(editor.problems(preset_5_5x2(plate_type), RESOURCES), [], plate_type)

    def test_exact_size_and_worst_cases_fit(self):
        for plate_type in PLATE_TYPES:
            renderer = DesignRenderer(preset_5_5x2(plate_type), RESOURCES)
            self.assertEqual(renderer.render(row(plate_type)).size, (3300, 1200))
            self.assertEqual(renderer.render(worst_row(plate_type)).size, (3300, 1200))

    def test_qr_is_the_full_height_square_of_the_generated_plates(self):
        for plate_type in PLATE_TYPES:
            spec = preset_5_5x2(plate_type)
            qr = element(spec, "qr")
            # 1130 px square at 600 dpi (47.8 mm), 1.5 mm from top and bottom, 2-module white border drawn by the QR
            self.assertAlmostEqual(qr["box"][2] * 3300, 1130, delta=1)
            self.assertAlmostEqual(qr["box"][3] * 1200, 1130, delta=1)
            self.assertEqual(qr["quiet_zone"], 2)
            self.assertNotIn("qr_card", [item["id"] for item in spec["elements"]])
            self.assertFalse(spec["holes"]["on"])

    def test_nothing_is_drawn_in_the_9_mm_hole_strips(self):
        strip = int(round(9 / 25.4 * 600))
        for plate_type in PLATE_TYPES:
            image = DesignRenderer(preset_5_5x2(plate_type), RESOURCES).render(worst_row(plate_type)).convert("RGB")
            for left in (0, image.width - strip):
                colours = image.crop((left, 0, left + strip, image.height)).getcolors()
                self.assertEqual([colour for _, colour in colours], [(0x4B, 0x42, 0xA8)], plate_type)

    def test_india_post_logo_box_matches_the_logo_shape(self):
        with Image.open(os.path.join(STATIC_DIR, "assets", "india_post_logo.png")) as logo:
            aspect = logo.width / float(logo.height)
        for spec in (preset_5_5x2("digipin"), json.load(open(os.path.join(PRESET_DIR, "digipin_plate.json")))):
            box = element(spec, "ip_logo")["box"]
            width_px = box[2] * spec["width_mm"] / 25.4 * spec["dpi"]
            height_px = box[3] * spec["height_mm"] / 25.4 * spec["dpi"]
            self.assertAlmostEqual(width_px / height_px, aspect, delta=0.03)

    def test_vector_logo_is_kept_next_to_the_png(self):
        path = os.path.join(STATIC_DIR, "assets", "india_post_logo.eps")
        with open(path, "rb") as handle:
            head = handle.read(64)
        self.assertTrue(head.startswith(b"\xc5\xd0\xd3\xc6") or head.startswith(b"%!PS-Adobe"))
