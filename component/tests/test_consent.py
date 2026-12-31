from unittest import mock

from django.utils import timezone
from django.test import TestCase

from avni.tests.support import make_city, make_slum
from component import kobotoolbox
from graphs.models import HouseholdData

WATER = "group_el9cl08/Type_of_water_connection"


class ConsentRefusedTests(TestCase):
    def setUp(self):
        self.city = make_city("Ichalkaranji")
        self.slum = make_slum(self.city)
        for number, consent in (("1", "No"), ("2", "Yes")):
            HouseholdData.objects.create(
                household_number=number, slum=self.slum, city=self.city, submission_date=timezone.now(),
                rhs_data={"Household_number": number, "Type_of_structure_occupancy": "Occupied house",
                          kobotoolbox.CONSENT: consent},
            )

    def analyse(self, city_ids):
        with mock.patch.object(kobotoolbox, "CONSENT_CITY_IDS", city_ids):
            return kobotoolbox.get_household_analysis_data(
                self.city.id, self.slum.id, [WATER, kobotoolbox.CONSENT, kobotoolbox.OCCUPANCY])

    def test_a_refusing_household_is_not_an_occupied_house(self):
        output = self.analyse([self.city.id])
        self.assertEqual(output[kobotoolbox.OCCUPANCY],
                         {"Occupied house": ["2"], kobotoolbox.OCCUPIED_NO_CONSENT: ["1"]})
        self.assertEqual(output[kobotoolbox.CONSENT]["No"], ["1"])

    def test_the_houses_filter_still_takes_it(self):
        self.assertIn(kobotoolbox.OCCUPIED_NO_CONSENT,
                      kobotoolbox.filter_answers("Occupied house|,|Unoccupied house|,|Locked house"))
        self.assertEqual(kobotoolbox.filter_answers("Occupied house"), ["Occupied house"])
        self.assertEqual(kobotoolbox.filter_answers("Use CTB|,|Open"), ["Use CTB", "Open"])

    def test_other_cities_keep_it_as_an_occupied_house(self):
        self.assertEqual(sorted(self.analyse([])[kobotoolbox.OCCUPANCY]["Occupied house"]), ["1", "2"])

    def test_an_unoccupied_house_stays_unoccupied(self):
        HouseholdData.objects.filter(household_number="1").update(rhs_data={
            "Household_number": "1", kobotoolbox.OCCUPANCY: "Unoccupied house", kobotoolbox.CONSENT: "No"})
        self.assertEqual(self.analyse([self.city.id])[kobotoolbox.OCCUPANCY],
                         {"Unoccupied house": ["1"], "Occupied house": ["2"]})

    def test_a_refusing_household_is_not_data_not_available(self):
        output = self.analyse([self.city.id])
        self.assertEqual(output[WATER]["data_not_available"], ["2"])
        self.assertEqual(output[kobotoolbox.CONSENT]["No"], ["1"])

    def test_other_cities_keep_counting_it_as_data_not_available(self):
        output = self.analyse([])
        self.assertEqual(sorted(output[WATER]["data_not_available"]), ["1", "2"])
