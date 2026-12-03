"""Moving a registration to another slum: the Address column and the single-record slum picker."""

import os
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse

from avni import excel, paths
from avni.client import reset_client, use_client
from avni.models import AvniFormMapping
from avni.sync.locations import LOCATIONS_SINCE
from avni.tests.support import FakeApi, page, subject_record
from avni_console.models import BulkUpdate
from avni_console.services import addresses, bulk_update, values
from avni_console.tests.test_bulk_update import workbook_bytes
from avni_console.tests.test_headers_values import make_form
from notification.services import reporting

RECORD = "3f2b8c1e-0a4d-4c7e-9b1a-2d5e6f708192"
WRITE_GROUP = "AVNI Writers"


def place(uuid, title, kind, parent=None, voided=False):
    return {"ID": uuid, "Title": title, "Type": kind, "Voided": voided, "Parent": parent}


def locations():
    pune = place("loc-pune", "Pune", "City")
    ward = place("loc-ward", "Ward 1", "Ward", pune)
    return [pune, ward, place("loc-a", "Slum A", "Slum", ward), place("loc-b", "Slum B, New", "Slum", ward),
            place("loc-old", "Gone", "Slum", ward, voided=True)]


NUMBERS = {"loc-a": 11, "loc-b": 12, "sub-1": 101, "sub-2": 102, "mem-1": 201, "mem-2": 202, "mem-3": 203, "mem-4": 204}


def resident(uuid, location_uuid, voided=False):
    record = subject_record(uuid, observations={"Aadhaar number": 1}, voided=voided)
    record["Location ID"] = location_uuid
    return record


def link(member, voided=False, ended=None):
    return {"Member subject": member, "Group subject": {}, "Voided": voided, "Membership end date": ended, "Role": "Member"}


class MovingApi(FakeApi):
    """AVNI's migration: subjects sitting in the source location are moved, the others are left."""

    stuck = ()

    def post(self, path, body, timeout=None):
        reply = super().post(path, body, timeout)
        if path != paths.subject_migration():
            return reply
        uuid_of = {number: uuid for uuid, number in NUMBERS.items()}
        (source, target), = body["destinationAddresses"].items()
        for number in body["subjectIds"]:
            record = self.routes[paths.subject(uuid_of[number])]
            if record["Location ID"] == uuid_of[int(source)] and record["ID"] not in self.stuck:
                record["Location ID"] = uuid_of[int(target)]
        return reply


class AddressTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.form = make_form("IndividualProfile")
        self.api = MovingApi({
            paths.locations(LOCATIONS_SINCE, size=addresses.PAGE_SIZE): page(locations()),
            paths.subject("sub-1"): resident("sub-1", "loc-a"),
            paths.subject("sub-2"): resident("sub-2", "loc-b"),
            self.members_of("sub-1"): page([]),
        })
        for uuid, number in NUMBERS.items():
            self.api.routes[(paths.location_detail if uuid.startswith("loc") else paths.subject_profile)(uuid)] = {"id": number}
        use_client(self.api)
        pause = mock.patch.object(addresses, "MOVE_PAUSE_SECONDS", 0)
        pause.start()
        self.addCleanup(pause.stop)

    def members_of(self, uuid):
        return paths.group_members(uuid, size=addresses.MEMBER_PAGE_SIZE)

    def family(self):
        """sub-1 with two members beside it, one in another slum, one who left, one unlinked and one voided."""
        members = [resident("mem-1", "loc-a"), resident("mem-2", "loc-a"), resident("mem-3", "loc-b")]
        for member in members:
            self.api.routes[paths.subject(member["ID"])] = member
        self.api.routes[self.members_of("sub-1")] = page(
            [link(member) for member in members] + [link(resident("mem-4", "loc-a"), ended="2026-01-01"),
                                                    link(resident("mem-5", "loc-a"), voided=True),
                                                    link(resident("mem-6", "loc-a", voided=True))])

    def tearDown(self):
        reset_client()
        cache.clear()
        for bulk in BulkUpdate.objects.all():
            if bulk.file and os.path.exists(bulk.file.path):
                os.remove(bulk.file.path)


class AddressListTests(AddressTestCase):
    def test_live_slums_with_the_text_avni_needs(self):
        rows = addresses.slum_addresses()
        self.assertEqual([(row.uuid, row.text, row.slum, row.within) for row in rows], [
            ("loc-a", "Pune, Ward 1, Slum A", "Slum A", "Ward 1, Pune"),
            ("loc-b", "Pune, Ward 1, Slum B, New", "Slum B, New", "Ward 1, Pune"),
        ])
        addresses.slum_addresses()
        self.assertEqual(len(self.api.calls), 1, "read from AVNI once, then kept")

    def test_canonical_ignores_case_and_spacing_and_refuses_unknown_or_voided(self):
        self.assertEqual(addresses.canonical(" pune,ward 1 ,  slum b, new "), "Pune, Ward 1, Slum B, New")
        for bad in ("Slum A", "Pune, Ward 1, Gone", "Pune, Ward 9, Slum A"):
            with self.assertRaises(values.CellError):
                addresses.canonical(bad)

    def test_current_address_of_a_fetched_subject(self):
        self.assertEqual(addresses.current({"Location ID": "loc-b"}), "Pune, Ward 1, Slum B, New")
        self.assertEqual(addresses.current({"location": {"Slum": "S", "Ward": "W", "City": "C"}}), "C, W, S")


class AddressColumnTests(AddressTestCase):
    def run_sheet(self, rows, dry_run):
        bulk = BulkUpdate(form=self.form, subject_type="Household", level="registration", original_name="move.xlsx",
                          headers=rows[0], header_map={}, row_count=len(rows) - 1)
        bulk.file.save("move.xlsx", ContentFile(workbook_bytes(rows)))
        recorder = reporting.start("avni_bulk_update", trigger="manual")
        bulk_update.run(recorder, {"bulk_update_id": bulk.pk, "dry_run": dry_run})
        recorder.finish()
        bulk.refresh_from_db()
        import csv
        with open(bulk.result_file_path) as handle:
            return list(csv.DictReader(handle))

    def test_dry_run_shows_old_and_new_slum_and_writes_nothing(self):
        lines = self.run_sheet([["uuid", "Address"], ["sub-1", "pune, ward 1, slum b, new"], ["sub-2", "Pune, Ward 1, Slum B, New"]], dry_run=True)
        self.assertEqual([(line["uuid"], line["field"], line["old"], line["new"], line["status"]) for line in lines], [
            ("sub-1", "Address", "Pune, Ward 1, Slum A", "Pune, Ward 1, Slum B, New", "would_update"),
            ("sub-2", "", "", "", "unchanged"),
        ])
        self.assertEqual(self.api.writes, [])

    def test_apply_asks_avni_to_migrate_and_checks_the_record_moved(self):
        lines = self.run_sheet([["uuid", "Address"], ["sub-1", "Pune, Ward 1, Slum B, New"]], dry_run=False)
        self.assertEqual([(line["uuid"], line["field"], line["status"]) for line in lines], [("sub-1", "Address", "updated")])
        self.assertEqual(self.api.writes, [("POST", paths.subject_migration(), {"subjectIds": [101], "destinationAddresses": {"11": "12"}})])

    def test_other_changes_are_patched_without_the_address(self):
        lines = self.run_sheet([["uuid", "Address", "Aadhaar number"], ["sub-1", "Pune, Ward 1, Slum B, New", 7]], dry_run=False)
        self.assertEqual([(line["field"], line["status"]) for line in lines], [("Aadhaar number", "updated"), ("Address", "updated")])
        self.assertEqual([write[:2] for write in self.api.writes], [("PATCH", paths.subject("sub-1")), ("POST", paths.subject_migration())])
        self.assertEqual(self.api.writes[0][2], {"Subject type": "Household", "observations": {"Aadhaar number": 7}})

    def test_members_in_the_same_slum_follow_the_household(self):
        self.family()
        expected = [("sub-1", "Address", "Pune, Ward 1, Slum B, New"), ("mem-1", "Address (member)", "Pune, Ward 1, Slum B, New"),
                    ("mem-2", "Address (member)", "Pune, Ward 1, Slum B, New"), ("mem-3", "Address (member)", "")]
        dry = self.run_sheet([["uuid", "Address"], ["sub-1", "Pune, Ward 1, Slum B, New"]], dry_run=True)
        self.assertEqual([(line["uuid"], line["field"], line["new"]) for line in dry], expected)
        self.assertEqual([line["status"] for line in dry], ["would_update", "would_update", "would_update", "not_moved"])
        self.assertEqual((dry[3]["old"], dry[3]["error"]), ("Pune, Ward 1, Slum B, New", "registered in another slum"))
        self.assertEqual(self.api.writes, [])

        lines = self.run_sheet([["uuid", "Address"], ["sub-1", "Pune, Ward 1, Slum B, New"]], dry_run=False)
        self.assertEqual([line["status"] for line in lines], ["updated", "updated", "updated", "not_moved"])
        self.assertEqual(self.api.writes, [("POST", paths.subject_migration(), {"subjectIds": [101, 201, 202], "destinationAddresses": {"11": "12"}})])
        self.assertEqual([self.api.routes[paths.subject(uuid)]["Location ID"] for uuid in ("sub-1", "mem-1", "mem-2")], ["loc-b"] * 3)

    def test_a_record_avni_did_not_move_is_reported_as_failed(self):
        self.family()
        self.api.stuck = ("mem-2",)
        lines = self.run_sheet([["uuid", "Address"], ["sub-1", "Pune, Ward 1, Slum B, New"]], dry_run=False)
        self.assertEqual([line["status"] for line in lines], ["updated", "updated", "failed", "not_moved"])
        self.assertEqual(lines[2]["error"], addresses.STILL_THERE)
        self.assertEqual(BulkUpdate.objects.get().summary, "2 field change(s), 0 row(s) unchanged, 1 row(s) failed")

    def test_a_refused_migration_fails_every_record_of_the_row(self):
        self.family()
        with mock.patch.object(self.api, "post", return_value=mock.Mock(status_code=403, text="no privilege")):
            lines = self.run_sheet([["uuid", "Address"], ["sub-1", "Pune, Ward 1, Slum B, New"]], dry_run=False)
        self.assertEqual([line["status"] for line in lines], ["failed", "failed", "failed", "not_moved"])
        self.assertEqual(lines[0]["error"], "AVNI POST 403: no privilege")

    def test_members_that_cannot_be_read_stop_the_row_before_any_write(self):
        del self.api.routes[self.members_of("sub-1")]
        lines = self.run_sheet([["uuid", "Address"], ["sub-1", "Pune, Ward 1, Slum B, New"]], dry_run=False)
        self.assertEqual([line["status"] for line in lines], ["failed"])
        self.assertEqual(self.api.writes, [])

    def test_a_record_outside_the_live_slums_is_not_moved(self):
        self.api.routes[paths.subject("sub-1")]["Location ID"] = "loc-old"
        lines = self.run_sheet([["uuid", "Address"], ["sub-1", "Pune, Ward 1, Slum B, New"]], dry_run=False)
        self.assertIn("not registered in a live AVNI slum", lines[0]["error"])
        self.assertEqual(self.api.writes, [])

    def test_unknown_slum_fails_the_row_before_any_write(self):
        lines = self.run_sheet([["uuid", "Address"], ["sub-1", "Pune, Ward 1, Nowhere"], ["sub-2", "__CLEAR__"]], dry_run=False)
        self.assertEqual([line["status"] for line in lines], ["failed", "failed"])
        self.assertIn("not a slum address in AVNI", lines[0]["error"])
        self.assertIn("cannot be cleared", lines[1]["error"])
        self.assertEqual(self.api.writes, [])


@override_settings(AVNI_WRITE_GROUPS=[WRITE_GROUP], AVNI_SYNC_GROUPS=[])
class SingleSlumTests(AddressTestCase):
    def setUp(self):
        super().setUp()
        AvniFormMapping.objects.create(uuid="m1", form=self.form, subject_type="Household")
        writer = User.objects.create_user("writer", password="x")
        writer.groups.add(Group.objects.create(name=WRITE_GROUP))
        self.client.force_login(writer)

    def single(self, value, concept="Address"):
        return self.client.post(reverse("avni_console:bulk_new"), {
            "mode": "single", "subject_type": "Household", "level": "registration", "uuid": RECORD,
            "row": ["0"], "concept_0": concept, "value_0": value})

    def test_slum_list_for_the_picker(self):
        response = self.client.get(reverse("avni_console:addresses_json"))
        self.assertEqual(response.json()["addresses"][1], {"address": "Pune, Ward 1, Slum B, New", "slum": "Slum B, New", "within": "Ward 1, Pune"})
        self.assertIn("Address", self.client.get(reverse("avni_console:questions_json", args=[self.form.pk])).json()["reserved"])

    def test_picked_slum_becomes_an_address_column_that_resolves(self):
        response = self.single("pune, ward 1, slum a")
        bulk = BulkUpdate.objects.get()
        self.assertRedirects(response, reverse("avni_console:bulk_preview", args=[bulk.pk]), fetch_redirect_response=False)
        self.assertEqual(excel.read_rows(bulk.file.path), (["uuid", "Address"], [{"uuid": RECORD, "Address": "Pune, Ward 1, Slum A"}]))
        self.assertTrue(self.client.get(reverse("avni_console:bulk_preview", args=[bulk.pk])).context["can_run"])

    def test_missing_or_unknown_slum_is_refused(self):
        for value, message in (("", "Pick the slum"), ("Pune, Ward 1, Nowhere", "not a slum address in AVNI")):
            self.assertContains(self.single(value), message)
        self.assertEqual(BulkUpdate.objects.count(), 0)
