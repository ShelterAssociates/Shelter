"""Gaps between the map and the survey."""

from django.test import TestCase
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from graphs.models import HouseholdData
from qgis_link import gaps
from qgis_link.tests.test_shapes import draw


def register(slum, number, **rhs):
    return HouseholdData.objects.create(
        slum=slum, city=slum.electoral_ward.administrative_ward.city, household_number=number,
        submission_date=timezone.now(), rhs_data=dict({"Type_of_structure_occupancy": "Occupied house"}, **rhs))


class GapTests(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)

    def found(self):
        return gaps.house_gaps(self.slum)

    def test_zeros_and_case_match(self):
        for drawn, surveyed in (("0035", "35"), ("22a", "0022A"), ("0035/2", "35/2"), ("36.0", "36")):
            draw(self.slum, drawn)
            register(self.slum, surveyed)
        found = self.found()
        self.assertEqual((found["surveyed_not_on_map"], found["on_map_not_surveyed"]), ([], []))
        self.assertEqual((found["houses"], found["households"]), (4, 4))

    def test_number_drawn_twice_is_listed_once_and_flagged(self):
        draw(self.slum, "35")
        draw(self.slum, "035")
        found = self.found()
        self.assertEqual((found["number_used_twice"], found["on_map_not_surveyed"], found["houses"]), (["35"], ["35"], 2))

    def test_household_under_parent_counts_as_on_map(self):
        draw(self.slum, "35")
        register(self.slum, "35")
        register(self.slum, "36", Parent_household_number="0035")
        found = self.found()
        self.assertEqual((found["surveyed_not_on_map"], found["households_in_house"]), ([], {"35": 2}))

    def test_house_known_only_as_a_parent_is_surveyed(self):
        """A building whose flats are registered under it has no household of its own number."""
        draw(self.slum, "50")
        register(self.slum, "50A", Parent_household_number=50)
        self.assertEqual(self.found()["on_map_not_surveyed"], [])

    def test_household_on_shop_layer_is_not_missing(self):
        draw(self.slum, "80", code="Shops", name="Shops")
        register(self.slum, "80")
        found = self.found()
        self.assertEqual((found["surveyed_not_on_map"], found["on_shop_layer"], found["houses"]), ([], ["80"], 0))

    def test_slum_with_only_houses(self):
        for number in ("10", "2", "2A"):
            draw(self.slum, number)
        self.assertEqual(self.found()["on_map_not_surveyed"], ["2", "2A", "10"])

    def test_slum_with_only_households(self):
        register(self.slum, "7")
        found = self.found()
        self.assertEqual((found["surveyed_not_on_map"], found["houses"]), (["7"], 0))

    def test_registered_locked_house_is_not_unsurveyed(self):
        draw(self.slum, "7")
        register(self.slum, "7", Type_of_structure_occupancy="Locked house")
        self.assertEqual(self.found()["on_map_not_surveyed"], [])

    def test_city_counts_equal_the_slum_lists_in_the_same_number_of_queries(self):
        other = make_slum(self.city, name="Second", code="S2")
        make_slum(make_city("Pune"), name="Elsewhere", code="EL1")
        draw(self.slum, "1")
        register(other, "9")
        gaps.city_gaps(self.city)       # content types are read once and kept
        with self.assertNumQueries(4):
            found = gaps.city_gaps(self.city)
        self.assertEqual(set(found), {self.slum.pk, other.pk})
        self.assertEqual(found[self.slum.pk], gaps.counts(self.found()))
        self.assertEqual((found[self.slum.pk]["on_map_not_surveyed"], found[other.pk]["surveyed_not_on_map"]), (1, 1))
