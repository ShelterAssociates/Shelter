import io
import shutil
import tempfile

from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import TestCase, override_settings

from design_studio.models import DesignAsset, DesignBatch, DesignFont, DesignTemplate
from design_studio.services.render import DesignRenderer
from design_studio.services.resources import STATIC_DIR, Resources
from design_studio.tests.support import row


class SeedTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media, DESIGN_STUDIO_GROUPS=["design_studio"])
        override.enable()
        self.addCleanup(override.disable)

    def seed(self):
        out = io.StringIO()
        call_command("seed_design_presets", stdout=out)
        return out.getvalue()

    def test_creates_group_fonts_logos_and_templates(self):
        self.seed()
        self.assertTrue(Group.objects.filter(name="design_studio").exists())
        self.assertEqual(DesignFont.objects.count(), 4)
        self.assertEqual(set(DesignAsset.objects.filter(is_default=True).values_list("kind", flat=True)),
                         {"digipin_symbol", "india_post_logo", "maps_logo"})
        defaults = DesignTemplate.objects.filter(is_default=True)
        self.assertEqual(sorted(defaults.values_list("plate_type", flat=True)), ["digipin", "pluscode"])
        digipin = defaults.get(plate_type="digipin")
        self.assertEqual((float(digipin.width_mm), float(digipin.height_mm), digipin.dpi), (127.0, 38.1, 600))
        self.assertEqual(digipin.qr_caption, "SCAN FOR LOCATION")
        wide = DesignTemplate.objects.filter(preset_key__endswith="_5_5x2")
        self.assertEqual(sorted(wide.values_list("plate_type", flat=True)), ["digipin", "pluscode"])
        self.assertEqual({(float(t.width_mm), float(t.height_mm), t.is_default) for t in wide}, {(139.7, 50.8, False)})

    def test_seeded_templates_render_from_the_database(self):
        self.seed()
        resources = Resources.from_database()
        for template in DesignTemplate.objects.all():
            image = DesignRenderer(template.spec(), resources).render(row(template.plate_type))
            expected = tuple(int(round(float(mm) / 25.4 * template.dpi)) for mm in (template.width_mm, template.height_mm))
            self.assertEqual(image.size, expected)

    def test_running_twice_changes_nothing(self):
        self.seed()
        second = self.seed()
        self.assertNotIn("created", second)
        self.assertNotIn("updated", second)
        self.assertEqual(DesignTemplate.objects.count(), 4)
        self.assertEqual(DesignFont.objects.count(), 4)
        self.assertEqual(DesignAsset.objects.count(), 3)

    def test_template_edited_in_the_editor_is_left_alone(self):
        self.seed()
        original = DesignTemplate.objects.get(preset_key="digipin_plate")
        DesignTemplate.objects.create(name="Edited", plate_type="digipin", parent=original, version=2,
                                     qr_link_pattern=original.qr_link_pattern, elements=[])
        DesignTemplate.objects.filter(pk=original.pk).update(qr_caption="OLD")
        self.assertIn("left alone", self.seed())
        self.assertEqual(DesignTemplate.objects.get(pk=original.pk).qr_caption, "OLD")

    def test_changed_preset_in_use_gets_a_new_version(self):
        self.seed()
        original = DesignTemplate.objects.get(preset_key="digipin_plate")
        DesignBatch.objects.create(template=original, plate_type="digipin")
        DesignTemplate.objects.filter(pk=original.pk).update(qr_caption="OLD")
        self.assertIn("new version 2", self.seed())
        latest = DesignTemplate.objects.get(preset_key="digipin_plate", version=2)
        self.assertEqual((latest.parent_id, latest.qr_caption, latest.is_default), (original.pk, "SCAN FOR LOCATION", True))
        self.assertFalse(DesignTemplate.objects.get(pk=original.pk).is_active)

    def test_unused_preset_is_updated_in_place(self):
        self.seed()
        DesignTemplate.objects.filter(preset_key="digipin_plate").update(qr_caption="OLD")
        self.assertIn("updated", self.seed())
        self.assertEqual(DesignTemplate.objects.get(preset_key="digipin_plate").qr_caption, "SCAN FOR LOCATION")

    def test_changed_bundled_logo_replaces_the_stored_one(self):
        self.seed()
        logo = DesignAsset.objects.get(preset_key="india_post_logo")
        logo.image.save("india_post_logo.png", ContentFile(b"an older logo"), save=True)
        old_path = logo.image.path
        self.assertIn("updated to the bundled file", self.seed())
        logo.refresh_from_db()
        with open(STATIC_DIR + "/assets/india_post_logo.png", "rb") as bundled, logo.image.open("rb") as stored:
            self.assertEqual(stored.read(), bundled.read())
        self.assertNotEqual(logo.image.path, old_path)
        self.assertTrue(logo.is_default)
        self.assertEqual(DesignAsset.objects.filter(kind="india_post_logo").count(), 1)
        self.assertNotIn("updated", self.seed())
