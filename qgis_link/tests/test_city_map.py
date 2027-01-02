"""The city map: which slums, their kinds and figures, and what a member without the mastersheet permission gets."""

import datetime

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from graphs.models import DashboardData, QOLScoreData, SlumDataSplit
from master.models import AdministrativeWard, Slum
from mastersheet.models import ToiletConstruction
from qgis_link import city_map
from qgis_link.tests.support import make_person, signed_in
from qgis_link.tests.test_gaps import register
from qgis_link.tests.test_shapes import draw


class KindTests(SimpleTestCase):
    def test_the_four_kinds_of_the_website(self):
        self.assertEqual([city_map.state_of(*one) for one in (
            (True, None), (False, "Active"), (True, "in_redevelopment"), (False, "sra"), (True, "road_widening"))],
            ["data", "no_data", "in_redevelopment", "sra", "data"])

    def test_more_than_one_answer(self):
        self.assertEqual([city_map.one_of(text) for text in (None, "", " Private ", "Private, MIDC")], ["", "", "Private", "Several"])


@override_settings(QGIS_ENABLED=True)
class CityMapTests(TestCase):
    def setUp(self):
        self.city = make_city()
        self.slum = make_slum(self.city)
        Slum.objects.filter(pk=self.slum.pk).update(status=True, associated_with_SA=True)
        self.person = make_person("asha.gis")
        self.sign_in, self.headers = signed_in(self.person)

    def answer(self, headers=None, city=None):
        return self.client.get("/qgis/api/cities/{}/map/".format((city or self.city).pk), **(headers or self.headers))

    def about(self, **kwargs):
        (feature,) = self.answer(**kwargs).json()["slums"]["features"]
        return feature["properties"]

    def test_figures_of_a_slum(self):
        draw(self.slum, "1")
        draw(self.slum, "2")
        register(self.slum, "1")
        for number, status in (("1", "6"), ("2", "5")):
            ToiletConstruction.objects.create(slum=self.slum, household_number=number, agreement_date=datetime.date(2026, 1, 1))
            ToiletConstruction.objects.filter(household_number=number).update(status=status)     # saving works it out from the dates
        DashboardData.objects.create(slum=self.slum, city=self.city, individual_toilet_coverage=30, ctb_coverage=60,
                                     shared_group_toilet_coverage=10, total_road_area=None)
        QOLScoreData.objects.create(slum=self.slum, city=self.city, toilet_percentile=62.5,
                                    modified_date=timezone.make_aware(datetime.datetime(2020, 2, 27, 12)))
        SlumDataSplit.objects.create(slum=self.slum, city=self.city, land_status="Declared", land_ownership="Private, MIDC")
        about = self.about()
        self.assertEqual((about["id"], about["state"], about["structures"], about["households"], about["toilets"]), (self.slum.pk, "data", 2, 1, 1))
        self.assertEqual((about["own_toilet"], about["toilet_block"], about["toilet_all"], about["road_all"]), (30, 60, 100, 0))
        self.assertEqual((about["score_toilet"], about["legal"], about["owner"]), (62.5, "Declared", "Several"))
        self.assertNotIn("score_water", about)
        self.assertGreater(about["hectares"], 0)
        self.assertEqual(self.answer().json()["scores_on"], "2020-02-27")

    def test_the_year_of_the_survey_is_not_that_of_a_later_change(self):
        register(self.slum, "1", Date_of_survey="2016-05-04")
        register(self.slum, "2", **{"Date of Survey": "2014-01-31"})
        self.assertEqual(self.about()["survey_year"], 2016)
        register(self.slum, "3", Date_of_survey="2999-01-01")          # can't be right: the day it was sent counts
        self.assertEqual(self.about()["survey_year"], timezone.now().year)

    def test_cards_only_of_slums_with_data_and_never_below_zero(self):
        DashboardData.objects.create(slum=self.slum, city=self.city, water_individual_connection_percentile=80, water_other_services=-50)
        self.assertEqual((self.about()["own_tap"], self.about()["tap_all"]), (80, 80))
        Slum.objects.filter(pk=self.slum.pk).update(associated_with_SA=False)
        self.assertNotIn("own_tap", self.about())

    def test_wards_with_their_colours_and_parents(self):
        ward = self.slum.electoral_ward
        AdministrativeWard.objects.filter(pk=ward.administrative_ward_id).update(background_color="#112233")
        answer, about = self.answer().json(), self.about()
        (admin,), (electoral,) = [[one["properties"] for one in answer[part]["features"]] for part in ("admin_wards", "electoral_wards")]
        self.assertEqual((admin["id"], admin["fill"]), (ward.administrative_ward_id, "#112233"))
        self.assertEqual((electoral["id"], electoral["parent"]), (ward.pk, admin["id"]))
        self.assertEqual((about["admin_ward"], about["electoral_ward"]), (admin["id"], electoral["id"]))

    def test_a_slum_that_the_website_hides_is_left_out(self):
        Slum.objects.filter(pk=self.slum.pk).update(status=False)
        self.assertEqual(self.answer().json()["slums"]["features"], [])

    def test_a_slum_gone_for_sra_stays(self):
        Slum.objects.filter(pk=self.slum.pk).update(current_status="sra")
        self.assertEqual(self.about()["state"], "sra")

    def test_no_count_of_households_without_the_permission(self):
        register(self.slum, "1")
        sign_in, headers = signed_in(make_person("ravi.gis", mastersheet=False))
        self.assertNotIn("households", self.about(headers=headers))
        self.assertIs(self.answer(headers=headers).json()["households"], False)

    def test_another_city_is_refused(self):
        response = self.answer(city=make_city("Pune"))
        self.assertEqual((response.status_code, response.json()), (403, {"error": "not_allowed"}))
