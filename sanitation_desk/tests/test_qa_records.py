"""records_json, which fills the Sanitation desk's verification column: cities, the 200 limit, unknown ids, no leaks."""

from avni.tests.support import make_city, make_slum
from verification.models import CHALLAN, WITHDRAWN, Item
from verification.tests.test_in_desk import InDeskCase

FIELDS = {"id", "label", "status", "status_name", "exception", "photos", "level", "can"}


class RecordsJsonTests(InDeskCase):
    def setUp(self):
        super().setUp()
        self.pune = make_city("Pune")
        self.pune_slum = make_slum(self.pune, name="Elsewhere", code="EL1")
        self.thane_item = self.item(CHALLAN)

    def clone(self, uuid, city=None, slum=None, status=None):
        copy = Item.objects.get(pk=self.thane_item.pk)
        copy.pk, copy.record_uuid = None, uuid
        copy.city, copy.slum = city or copy.city, slum or copy.slum
        if status:
            copy.status = status
        copy.save()
        return copy

    def test_only_the_users_cities_are_answered(self):
        self.clone("ch-pune", city=self.pune, slum=self.pune_slum)
        self.client.force_login(self.data)
        records = self.records("ch-1", "ch-pune")[1]["records"]
        self.assertEqual(set(records), {"ch-1"})
        pune = self.user("pune", "Data", "Pune")
        self.client.force_login(pune)
        records = self.records("ch-1", "ch-pune")[1]["records"]
        self.assertEqual(set(records), {"ch-pune"})

    def test_a_superuser_gets_every_city(self):
        self.clone("ch-pune", city=self.pune, slum=self.pune_slum)
        self.client.force_login(self.user("boss", superuser=True))
        self.assertEqual(set(self.records("ch-1", "ch-pune")[1]["records"]), {"ch-1", "ch-pune"})

    def test_a_mastersheet_reader_with_no_city_gets_nothing(self):
        self.client.force_login(self.user("nocity"))
        response, data = self.records("ch-1")
        self.assertEqual((response.status_code, data["records"]), (200, {}))

    def test_at_most_200_ids_are_read_per_call(self):
        for index in range(205):
            self.clone("ch-x{}".format(index))
        self.client.force_login(self.data)
        uuids = ["ch-x{}".format(index) for index in range(205)]
        records = self.records(*uuids)[1]["records"]
        self.assertEqual(len(records), 200)
        self.assertNotIn("ch-x200", records)

    def test_unknown_and_withdrawn_ids_are_left_out_and_each_answer_carries_only_the_columns_fields(self):
        self.clone("ch-gone", status=WITHDRAWN)
        self.client.force_login(self.data)
        records = self.records("ch-1", "ch-gone", "nope", "")[1]["records"]
        self.assertEqual(set(records), {"ch-1"})
        self.assertEqual(set(records["ch-1"]), FIELDS)

    def test_an_id_only_of_a_household_paper_is_not_answered(self):
        self.client.force_login(self.data)
        house_items = list(Item.objects.exclude(kind=CHALLAN).exclude(record_uuid__in=Item.objects.filter(kind=CHALLAN).values("record_uuid")).values_list("record_uuid", flat=True))
        self.assertTrue(house_items)
        records = self.records(*house_items)[1]["records"]
        self.assertEqual(records, {})

    def test_post_is_refused(self):
        from django.urls import reverse
        self.client.force_login(self.data)
        self.assertEqual(self.client.post(reverse("verification:records_json")).status_code, 405)
