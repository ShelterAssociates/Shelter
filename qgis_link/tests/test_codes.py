"""Change codes: they move when something moved, and only then."""

from datetime import timedelta
from unittest import mock

from django.core.cache import caches
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from master.models import City, Slum
from mastersheet.models import (
    ActivityType, CommunityMobilization, CommunityMobilizationActivityAttendance, Invoice, InvoiceItems, MaterialType,
    SBMUpload, ToiletConstruction, Vendor,
)
from mastersheet.sheet import build
from qgis_link import changes, codes, gaps
from qgis_link.columns import DYNAMIC_GROUPS
from qgis_link.models import Activity, ChangeAccess, ChangeRequest, CheckSetting, ProblemReport, SlumVerdict
from qgis_link.tests.support import make_person
from qgis_link.tests.test_gaps import register
from qgis_link.tests.test_rows import SlumCase
from qgis_link.tests.test_shapes import SQUARE, draw
from survey.models import Record, SyncDuplicate
from verification.models import Event, Gap, Item


class CodeTests(SlumCase):
    def setUp(self):
        super().setUp()
        caches["mastersheet"].clear()

    def codes(self):
        self.profile.refresh_from_db()
        return codes.slum_codes(self.city, self.profile)[self.slum.pk]

    def record(self, uuid="sub-1"):
        return Record.objects.create(provider="avni", kind="subject", external_id=uuid, slum=self.slum, city=self.city)

    def test_code_is_stable_when_nothing_changes(self):
        self.record()
        draw(self.slum, "1")
        self.assertEqual(self.codes(), self.codes())

    def test_code_changes_when_a_record_is_synced(self):
        before = self.codes()
        self.record()
        after = self.codes()
        self.assertNotEqual(after["data"], before["data"])
        self.assertEqual((after["shape"], after["outline"]), (before["shape"], before["outline"]))

    def test_code_changes_when_a_component_is_added(self):
        """The data code moves too: a number drawn twice is one of the data checks."""
        first = self.codes()
        draw(self.slum, "T1", code="Toilets", name="Toilets")
        before = self.codes()
        self.assertEqual((before["data"], before["outline"]), (first["data"], first["outline"]))
        self.assertNotEqual(before["shape"], first["shape"])
        draw(self.slum, "1")
        after = self.codes()
        self.assertNotEqual((after["shape"], after["data"]), (before["shape"], before["data"]))
        self.assertEqual(after["outline"], before["outline"])

    def test_a_new_colour_or_name_of_a_layer_brings_the_shapes_again(self):
        made = draw(self.slum, "T1", code="Toilets", name="Toilets").metadata
        before = self.codes()
        made.name = "Toilet blocks"
        made.save()
        after = self.codes()
        self.assertEqual(after["data"], before["data"])
        self.assertNotEqual(after["shape"], before["shape"])

    def test_every_source_of_the_mastersheet_moves_the_code(self):
        now, city, slum, user = timezone.now(), self.city, self.slum, self.person
        talk = ActivityType.objects.create(name="Talk", key="1", display_order=1)
        bill = Invoice.objects.create(vendor=Vendor.objects.create(name="V", gst_number="G", city=city), invoice_number="1",
                                      invoice_date=now.date(), created_by=user, modified_by=user)
        item = Item.objects.create(kind="challan", slum=slum, city=city, record_uuid="u", fingerprint="f")
        gap = Gap.objects.create(kind="no_challan", slum=slum, city=city)
        changes = {
            "registration": lambda: register(slum, "1"),
            "sync": lambda: self.record("sub-2"),
            "rebuild": lambda: build.renew(slum.pk),
            "toilet": lambda: ToiletConstruction.objects.create(slum=slum, household_number="1"),
            "sbm": lambda: SBMUpload.objects.create(slum=slum, household_number="1", name="x"),
            "mobilisation": lambda: CommunityMobilization.objects.create(slum=slum, activity_type=talk, household_number=["1"]),
            "attendance": lambda: CommunityMobilizationActivityAttendance.objects.create(
                slum=slum, city=city, activity_type=talk, household_number="1", date_of_activity=now,
                males_attended_activity=1, females_attended_activity=0, other_gender_attended_activity=0,
                girls_attended_activity=0, boys_attended_activity=0),
            "invoice": lambda: InvoiceItems.objects.create(
                invoice=bill, material_type=MaterialType.objects.create(name="Bricks", display_flag=True, display_order=1), slum=slum,
                household_numbers=["1"], phase="1", created_by=user, modified_by=user),
            "verification": lambda: Event.objects.create(item=item, kind="verified"),
            "closed gap": lambda: Gap.objects.filter(pk=gap.pk).update(closed_on=now),
            "duplicate": lambda: SyncDuplicate.objects.create(provider="avni", kind="household", key="k", slum=slum),
            "report": lambda: ProblemReport.objects.create(slum=slum, kind="other", sent_on=now),
            "check setting": lambda: CheckSetting.objects.create(key="written_off", show_to_gis=False, needs_care=False),
        }
        before = self.codes()["data"]
        for name, change in changes.items():
            change()
            after = self.codes()["data"]
            self.assertNotEqual(after, before, name)
            before = after

    def test_new_bills_are_a_source_only_where_they_are_read(self):
        with override_settings(INVOICES_READ_NEW=False):
            old = len(codes.data_sources([self.slum.pk]))
        with override_settings(INVOICES_READ_NEW=True):
            self.assertEqual(len(codes.data_sources([self.slum.pk])), old + 1)

    def test_profile_change_moves_the_data_code(self):
        before = self.codes()
        self.profile.columns = ["status"]
        self.profile.save()
        after = self.codes()
        self.assertNotEqual(after["data"], before["data"])
        self.assertEqual(after["shape"], before["shape"])
        self.profile.may_get_latest = True
        self.profile.save()
        self.assertEqual(self.codes(), after, "nothing that is shared has changed")

    def test_outline_and_ward_codes_follow_shapes_and_names(self):
        outline, ward = self.codes()["outline"], codes.ward_code(self.city)
        Slum.objects.filter(pk=self.slum.pk).update(shape=SQUARE)
        self.assertNotEqual(self.codes()["outline"], outline)
        self.assertEqual(codes.ward_code(self.city), ward)
        ward_row = self.slum.electoral_ward
        ward_row.name = "9 B"
        ward_row.save()
        self.assertNotEqual(codes.ward_code(self.city), ward)

    def test_query_count_does_not_grow_with_slums(self):
        address = "cities/{}/slums/".format(self.city.pk)
        self.get(address)
        with CaptureQueriesContext(connection) as few:
            self.get(address)
        for number in range(18):
            make_slum(self.city, name="Slum {}".format(number), code="S{}".format(number))
        self.get(address)       # counts the houses of the new slums once
        with CaptureQueriesContext(connection) as many:
            answer = self.get(address)
        self.assertEqual(len(answer.json()["slums"]), 19)
        self.assertEqual(len(many), len(few))


class MarkTests(SlumCase):
    """The slum list tells which slums' marks moved and until when this person may send changes. Neither moves the data code."""

    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.address = "cities/{}/slums/".format(self.city.pk)

    def asked(self, house_no, slum=None, **fields):
        return ChangeRequest.objects.create(**dict(
            {"username": "ravi.gis", "slum": slum or self.slum, "house_no": house_no, "group": "rhs", "column_key": "k",
             "column_title": "K", "old_value": "a", "new_value": "b", "reason": "r", "sent_on": self.now}, **fields))

    def switch_on(self, **fields):
        return ChangeAccess.objects.create(**dict(
            {"user": self.person, "given_on": self.now, "ends_on": self.now + timedelta(hours=24)}, **fields))

    def answer(self):
        return self.get(self.address).json()

    def listed(self):
        return self.answer()["slums"][0]

    def test_marks_follow_the_houses_and_nothing_else(self):
        before = self.listed()
        self.assertEqual(before["marks"], "")
        first = self.asked("35")
        one = self.listed()
        self.assertTrue(one["marks"])
        self.assertEqual({key: value for key, value in one.items() if key != "marks"},
                         {key: value for key, value in before.items() if key != "marks"})
        self.asked("35", column_key="k2", new_value="c")
        ChangeRequest.objects.filter(pk=first.pk).update(state="accepted", new_value="d")
        self.assertEqual(self.listed()["marks"], one["marks"], "the code tells nothing about values, columns or states")
        self.asked("36")
        self.assertNotIn(self.listed()["marks"], ("", one["marks"]))
        ChangeRequest.objects.update(state="refused")
        self.assertEqual(self.listed(), before)

    def test_the_marks_route_has_the_code_of_the_list(self):
        self.asked("36")
        self.asked("35/2")
        found = self.get("changes/marks/?slum={}".format(self.slum.pk)).json()
        self.assertEqual((found["marked"], found["marks"]), (["35/2", "36"], self.listed()["marks"]))

    def test_no_marks_without_the_mastersheet_permission(self):
        self.asked("35")
        self.switch_on()
        self.person.user_permissions.clear()
        answer = self.answer()
        self.assertEqual((answer["slums"][0]["marks"], answer["may_change_until"]), ("", None))

    def test_may_make_maps(self):
        self.assertIs(self.answer()["may_make_maps"], False)
        self.person.qgis_profiles.update(may_make_maps=True)
        self.assertIs(self.answer()["may_make_maps"], True)

    def test_may_change_until(self):
        before = self.answer()
        self.assertIsNone(before["may_change_until"])
        self.switch_on(user=make_person("ravi.gis"))
        self.assertIsNone(self.answer()["may_change_until"])
        given = self.switch_on()
        after = self.answer()
        self.assertEqual(after["may_change_until"], timezone.localtime(given.ends_on).replace(microsecond=0).isoformat())
        self.assertEqual(after["slums"], before["slums"])
        ChangeAccess.objects.update(ended_on=self.now)
        self.assertIsNone(self.answer()["may_change_until"])

    def test_query_count_does_not_grow_with_requests(self):
        self.switch_on()
        self.asked("35")
        self.get(self.address)
        with CaptureQueriesContext(connection) as few:
            self.get(self.address)
        for number in range(12):
            slum = make_slum(self.city, name="Slum {}".format(number), code="S{}".format(number))
            for house in ("1", "2", "3"):
                self.asked(house, slum)
        self.answer()       # counts the houses of the new slums once
        with CaptureQueriesContext(connection) as many:
            answer = self.answer()
        self.assertEqual(sum(bool(slum["marks"]) for slum in answer["slums"]), 13)
        self.assertEqual(len(many), len(few))
        with self.assertNumQueries(1):
            changes.mark_codes([slum["id"] for slum in answer["slums"]])


class KeptGapsTests(SlumCase):
    """The comparison of a city reads every registration in it, so it is made once and kept until something moved."""

    def listed(self):
        response = self.get("cities/{}/slums/".format(self.city.pk))
        self.assertEqual(response.status_code, 200)
        return response.json()["slums"][0]

    def test_counted_once_until_a_house_shop_or_registration_moves(self):
        with mock.patch("qgis_link.gaps.gaps_of", wraps=gaps.gaps_of) as counted:
            self.listed()
            self.listed()
            self.assertEqual(counted.call_count, 1)
            for times, change in enumerate((
                    lambda: register(self.slum, "12"), lambda: draw(self.slum, "7"),
                    lambda: draw(self.slum, "80", code="Shops", name="Shops"), lambda: build.renew(self.slum.pk),
                    lambda: Record.objects.create(provider="avni", kind="subject", external_id="s", slum=self.slum)), start=2):
                change()
                found = self.listed()
                self.assertEqual(counted.call_count, times)
            self.listed()
            self.assertEqual(counted.call_count, times)
        self.assertEqual((found["houses"], found["households"], found["gaps"]),
                         (1, 1, {"surveyed_not_on_map": 1, "on_map_not_surveyed": 1}))

    def test_a_broken_cache_does_not_stop_the_list(self):
        with mock.patch("qgis_link.gaps.caches", {"qgis": None}), self.assertLogs("qgis_link.gaps", "ERROR"):
            self.assertEqual(self.listed()["houses"], 0)

    def test_checks_leave_one_usage_line_an_hour(self):
        for _ in range(3):
            self.listed()
        self.assertEqual(Activity.objects.filter(kind="check").count(), 1)


class SharedNowTests(SlumCase):
    """The slum list says what may still be on the laptop, so what is taken back goes at the next check."""

    def answer(self):
        return self.get("cities/{}/slums/".format(self.city.pk)).json()

    def test_shared_follows_the_profile(self):
        self.profile.groups, self.profile.columns, self.profile.personal = ["sbm", "visits"], ["photo_uploaded", "status"], ["name"]
        self.profile.save()
        self.assertEqual(self.answer()["shared"], {"groups": ["sbm", "visits"], "columns": ["name", "photo_uploaded"]})
        self.profile.groups, self.profile.personal = ["sbm"], []
        self.profile.save()
        self.assertEqual(self.answer()["shared"], {"groups": ["sbm"], "columns": ["photo_uploaded"]})

    def test_every_column_of_the_data_answer_is_covered(self):
        ActivityType.objects.create(name="Talk", key="1", display_flag=True, display_order=1)
        register(self.slum, "35")
        shared = self.answer()["shared"]
        sent = self.data_columns()
        self.assertIn("Talk", [column["key"] for column in sent])
        for column in sent:
            self.assertTrue(column["key"] in shared["columns"] or column["group"] in DYNAMIC_GROUPS, column["key"])
            self.assertIn(column["group"], shared["groups"])

    def data_columns(self):
        return [column for column in super().answer()["columns"] if column["group"]]

    def test_households_follows_the_mastersheet_permission(self):
        self.assertIs(self.answer()["households"], True)
        self.person.user_permissions.clear()
        self.assertIs(self.answer()["households"], False)


class SlumListTests(SlumCase):
    def test_cities_and_slums(self):
        register(self.slum, "12")
        draw(self.slum, "7")
        SlumVerdict.objects.create(slum=self.slum, verdict="verified", set_on=timezone.now())
        Slum.objects.filter(pk=self.slum.pk).update(status=True, current_status="Active")
        self.assertEqual(self.get("cities/").json(),
                         [{"id": self.city.pk, "name": "Thane", "slums": 1, "synced_on": None}])
        answer = self.get("cities/{}/slums/".format(self.city.pk)).json()
        found = dict(answer["slums"][0])
        self.assertIsNone(answer["may_change_until"])
        self.assertTrue(answer["ward_code"] and found.pop("data") and found.pop("shape") and found.pop("outline"))
        self.assertEqual(found, {
            "id": self.slum.pk, "name": "Lokmanya Nagar", "code": "LN1", "admin_ward": "Lokmanya Nagar admin",
            "electoral_ward": "Lokmanya Nagar ward", "active": True, "houses": 1, "households": 1, "synced_on": None,
            "verdict": "verified", "marks": "", "gaps": {"surveyed_not_on_map": 1, "on_map_not_surveyed": 1}})
        self.assertEqual(Activity.objects.get(kind="check").city, self.city)

    def test_other_city_is_refused(self):
        other = make_city("Pune")
        for city_id in (other.pk, 999999):
            response = self.get("cities/{}/slums/".format(city_id))
            self.assertEqual((response.status_code, response.json()), (403, {"error": "not_allowed"}))
        self.assertEqual(City.objects.count(), 2)

    def test_slum_without_ward_is_left_out(self):
        loose = Slum.objects.create(name="Loose", shape=SQUARE)
        self.assertEqual(len(self.get("cities/{}/slums/".format(self.city.pk)).json()["slums"]), 1)
        self.assertEqual(self.get("slums/{}/houses/".format(loose.pk)).status_code, 404)
