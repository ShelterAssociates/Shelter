"""match_slum_boundaries: the overall map and the slum-wise layer hold the same slum boundary."""

import os
import tempfile
from io import StringIO

from django.contrib.gis.geos import LineString, Polygon
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from avni.tests.support import make_city, make_slum
from component.models import Component, Section
from component.tests.test_avni_map import make_component, make_metadata
from master.models import Slum


def box(x, y, width=0.001):
    return Polygon(((x, y), (x, y + 0.001), (x + width, y + 0.001), (x + width, y), (x, y)))


class MatchSlumBoundariesTests(TestCase):
    def setUp(self):
        self.city = make_city()
        self.city_name = self.city.name.city_name
        self.metadata = make_metadata("Slum boundary", Section.objects.create(name="Structures", order=1), "SlumBoundary")
        self.slum = self.slum_with(box(0.5, 0.5, 0.0005))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.backup = os.path.join(folder.name, "old.json")

    def slum_with(self, shape, name="Slum A", code="A1"):
        slum = make_slum(self.city, name=name, code=code)
        Slum.objects.filter(id=slum.id).update(shape=shape, status=True)
        return Slum.objects.get(id=slum.id)

    def layer(self, slum, shape, number="1"):
        component = make_component(slum, self.metadata, number)
        Component.objects.filter(id=component.id).update(shape=shape)
        return component

    def run_command(self, **options):
        out = StringIO()
        call_command("match_slum_boundaries", stdout=out, **options)
        return out.getvalue()

    def apply(self):
        return self.run_command(city=self.city_name, apply=True, backup=self.backup)

    def overall(self, slum=None):
        return Slum.objects.get(id=(slum or self.slum).id).shape

    def test_report_changes_nothing(self):
        self.layer(self.slum, box(0.5, 0.5))
        self.assertIn("slum-wise to overall: 1", self.run_command(city=self.city_name))
        self.assertTrue(self.overall().equals_exact(self.slum.shape))

    def test_slum_wise_goes_to_overall_and_can_be_put_back(self):
        self.layer(self.slum, box(0.5, 0.5))
        self.apply()
        self.assertTrue(self.overall().equals_exact(box(0.5, 0.5)))
        self.assertIn("Put back: 1 of 1", self.run_command(restore=self.backup))
        self.assertTrue(self.overall().equals_exact(self.slum.shape))

    def test_missing_layer_comes_from_overall_and_can_be_put_back(self):
        self.apply()
        added = Component.objects.get(metadata=self.metadata, object_id=self.slum.id)
        self.assertTrue(added.shape.equals_exact(self.slum.shape))
        self.run_command(restore=self.backup)
        self.assertFalse(Component.objects.filter(metadata=self.metadata).exists())

    def test_only_missing_fills_empty_layers_in_every_city_and_changes_nothing_else(self):
        differs = self.slum_with(box(0.5, 0.5, 0.0005), name="Differs", code="D1")
        layer = self.layer(differs, box(0.5, 0.5))
        listed = self.run_command(only_missing=True)
        self.assertIn("overall to slum-wise: 1", listed)
        self.assertIn("not touched: 1", listed)
        self.assertNotIn("Differs", listed)
        self.assertEqual(Component.objects.filter(metadata=self.metadata).count(), 1)

        self.run_command(only_missing=True, apply=True, backup=self.backup)
        added = Component.objects.get(metadata=self.metadata, object_id=self.slum.id)
        self.assertTrue(added.shape.equals_exact(self.slum.shape))
        self.assertTrue(self.overall(differs).equals_exact(differs.shape))
        self.assertTrue(Component.objects.get(id=layer.id).shape.equals_exact(box(0.5, 0.5)))
        self.assertIn("overall to slum-wise: 0", self.run_command(only_missing=True))

        self.assertIn("Put back: 1 of 1", self.run_command(restore=self.backup))
        self.assertEqual(Component.objects.filter(metadata=self.metadata).count(), 1)

    def test_only_missing_leaves_broken_outlines_and_inactive_slums(self):
        crossed = Polygon(((0.5, 0.5), (0.501, 0.501), (0.501, 0.5), (0.5, 0.501), (0.5, 0.5)))
        Slum.objects.filter(id=self.slum.id).update(status=False)
        self.slum_with(crossed, name="Broken", code="B1")
        self.assertIn("check by hand: 1", self.run_command(only_missing=True, apply=True, backup=self.backup))
        self.assertFalse(Component.objects.filter(metadata=self.metadata).exists())

    def test_restore_keeps_a_filled_layer_that_was_edited_later(self):
        self.run_command(only_missing=True, apply=True, backup=self.backup)
        Component.objects.filter(metadata=self.metadata).update(shape=box(0.5, 0.5, 0.002))
        self.assertIn("Left alone", self.run_command(restore=self.backup))
        self.assertTrue(Component.objects.filter(metadata=self.metadata).exists())

    def test_restore_leaves_a_newer_boundary_alone(self):
        self.layer(self.slum, box(0.5, 0.5))
        self.apply()
        Slum.objects.filter(id=self.slum.id).update(shape=box(0.5, 0.5, 0.002))
        self.assertIn("Left alone", self.run_command(restore=self.backup))
        self.assertTrue(self.overall().equals_exact(box(0.5, 0.5, 0.002)))

    def test_doubtful_slums_are_left_for_a_person(self):
        line = LineString((0.5, 0.5), (0.6, 0.6))
        crossed = Polygon(((0.5, 0.5), (0.501, 0.501), (0.501, 0.5), (0.5, 0.501), (0.5, 0.5)))
        cases = {"line": [line], "far": [box(0.9, 0.9)], "crossed": [crossed], "pieces": [box(0.5, 0.5), box(0.6, 0.6)]}
        slums = {}
        for name, shapes in cases.items():
            slums[name] = self.slum_with(box(0.5, 0.5, 0.0005), name=name, code=name)
            for number, shape in enumerate(shapes):
                self.layer(slums[name], shape, str(number))
        self.assertIn("check by hand: 4", self.apply())
        for name, slum in slums.items():
            with self.subTest(name):
                self.assertTrue(self.overall(slum).equals_exact(slum.shape))

    def test_other_cities_and_inactive_slums_are_not_touched(self):
        Slum.objects.filter(id=self.slum.id).update(status=False)
        self.layer(self.slum, box(0.5, 0.5))
        self.apply()
        self.assertTrue(self.overall().equals_exact(self.slum.shape))
        with self.assertRaises(CommandError):
            self.run_command(city="No such city")

    def test_no_backup_means_no_change(self):
        self.layer(self.slum, box(0.5, 0.5))
        with self.assertRaises(CommandError):
            self.run_command(city=self.city_name, apply=True)
        open(self.backup, "w").close()
        with self.assertRaises(CommandError):
            self.apply()
        self.assertTrue(self.overall().equals_exact(self.slum.shape))
