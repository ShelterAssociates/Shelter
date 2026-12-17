from unittest import mock

from django.test import TestCase

from avni.tests.support import make_city, make_slum
from component import area_summary, views


class SurveyShopsTests(TestCase):
    def setUp(self):
        self.city = make_city("Ichalkaranji")
        self.slum = make_slum(self.city)

    def test_a_slum_of_a_survey_shop_city_uses_survey_shops(self):
        with mock.patch.object(views, "SURVEY_SHOP_CITY_IDS", [self.city.id]):
            self.assertTrue(views.survey_shops(self.slum))

    # slum_list holds real slum ids. A test slum's id depends on how many slums earlier tests made,
    # so it is emptied wherever the answer must not come from it.
    def test_other_cities_keep_the_shops_layer(self):
        with mock.patch.object(views, "SURVEY_SHOP_CITY_IDS", []), mock.patch.object(views, "slum_list", []):
            self.assertFalse(views.survey_shops(self.slum))

    def test_a_slum_list_slum_matches_by_its_integer_id(self):
        with mock.patch.object(views, "SURVEY_SHOP_CITY_IDS", []), mock.patch.object(views, "slum_list", [str(self.slum.id)]):
            self.assertTrue(views.survey_shops(self.slum))

    def test_a_slum_without_a_ward_keeps_the_shops_layer(self):
        self.slum.electoral_ward = None
        with mock.patch.object(views, "slum_list", []):
            self.assertFalse(views.survey_shops(self.slum))


class AreaSummaryShopsTests(TestCase):
    def shops(self, layers):
        return area_summary.KEY_NUMBERS["shops"][2](area_summary.Layers(layers))

    def test_survey_shops_count_once(self):
        layers = {
            "Classification of the structure": {"Shop": [9, "households", "F"]},
            "Type of structure occupancy": {"Shop": [2, "households", "F"]},
        }
        self.assertEqual(self.shops(layers), 9)

    def test_the_shops_layer_still_counts(self):
        self.assertEqual(self.shops({"General information": {"Shops": [6, "count", "C"]}}), 6)
