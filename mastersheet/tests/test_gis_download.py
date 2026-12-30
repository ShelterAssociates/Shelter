"""Download GIS Data: what may be selected, who may download it, and that a city never fills the memory."""

import csv
import datetime
import io
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from graphs import export_data
from graphs.models import FollowupData, HouseholdData
from mastersheet.models import ToiletConstruction

URL = "/mastersheet/gisDataDownload/"
WHEN = timezone.make_aware(datetime.datetime(2026, 1, 5))


def add_households(slum, city, count, **answers):
    HouseholdData.objects.bulk_create([
        HouseholdData(
            slum=slum, city=city, household_number=str(number).zfill(4), submission_date=WHEN,
            rhs_data=dict({"Type_of_structure_occupancy": "Occupied house", "rhs_uuid": "uuid-%s" % number}, **answers))
        for number in range(1, count + 1)
    ])


def read(response):
    text = b"".join(response.streaming_content).decode("utf-8")
    return list(csv.DictReader(io.StringIO(text))), text


class GisDownloadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.city = make_city("Testville")
        cls.slum = make_slum(cls.city, "First Slum")
        cls.other = make_slum(cls.city, "Second Slum")
        cls.admin = User.objects.create_superuser("gis_admin", "a@example.org", "x")
        add_households(cls.slum, cls.city, 3)
        add_households(cls.other, cls.city, 2)

    def setUp(self):
        self.client.force_login(self.admin)

    def post(self, **data):
        return self.client.post(URL, data)

    def user(self, *groups):
        user = User.objects.create_user("gis_" + "_".join(groups).lower().replace(" ", ""), password="x")
        user.user_permissions.add(Permission.objects.get(
            codename="can_view_mastersheet", content_type__app_label="mastersheet"))
        user.groups.set([Group.objects.get_or_create(name=name)[0] for name in groups])
        return user

    # Selection

    def test_nothing_selected_is_refused_without_reading_households(self):
        for data in ({}, {"gisdata_slumname": "", "gisdata_cityname": ""}):
            with patch("mastersheet.views.AnalyseGisTabData") as slum_rows, patch("mastersheet.views.exportMethods") as city_rows:
                response = self.post(**data)
            self.assertEqual(response.status_code, 400)
            self.assertIn("Select a slum or a city", response.content.decode())
            slum_rows.assert_not_called()
            city_rows.assert_not_called()

    def test_slum_and_city_together_are_refused(self):
        with patch("mastersheet.views.exportMethods") as city_rows:
            response = self.post(gisdata_slumname=self.slum.id, gisdata_cityname=self.city.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn("not both", response.content.decode())
        city_rows.assert_not_called()

    def test_unknown_or_malformed_ids_are_refused(self):
        for value in ("abc", "-1", "0", "99999999", "9" * 30, "1 or 1=1"):
            self.assertEqual(self.post(gisdata_slumname=value).status_code, 400, value)
            self.assertEqual(self.post(gisdata_cityname=value).status_code, 400, value)

    def test_slum_only_gives_that_slum(self):
        rows, _ = read(self.post(gisdata_slumname=self.slum.id, gisdata_cityname=""))
        self.assertEqual([row["household_number"] for row in rows], ["1", "2", "3"])
        self.assertEqual({row["slum"] for row in rows}, {"First Slum"})

    def test_city_only_gives_every_slum_with_followup_and_status(self):
        FollowupData.objects.create(slum=self.slum, city=self.city, household_number="1", submission_date=WHEN,
                                    followup_data={"Do you have a toilet at home?": "No"})
        FollowupData.objects.create(slum=self.slum, city=self.city, household_number="0001",
                                    submission_date=WHEN + datetime.timedelta(days=1),
                                    followup_data={"Do you have a toilet at home?": "Yes"})
        ToiletConstruction.objects.bulk_create([  # saving one row would work the status out again
            ToiletConstruction(slum=self.slum, household_number="2", status="6")])
        rows, _ = read(self.post(gisdata_slumname="", gisdata_cityname=self.city.id))
        self.assertEqual(len(rows), 5)
        by_house = {(row["Slum"], row["Household number"]): row for row in rows}
        self.assertEqual(by_house["First Slum", "1"]["Do you have a toilet at home?"], "Yes", "the latest visit counts")
        self.assertEqual(by_house["First Slum", "2"]["Final_Status"], "Completed")
        self.assertEqual(by_house["Second Slum", "1"]["Final_Status"], "")

    # Size

    def test_a_large_city_takes_few_queries_and_reads_rows_in_pieces(self):
        for number in range(12):
            add_households(make_slum(self.city, "Slum %s" % number), self.city, 120)
        with CaptureQueriesContext(connection) as queries:
            response = self.post(gisdata_cityname=self.city.id)
            pieces = list(response.streaming_content)
        self.assertEqual(len(list(csv.reader(io.StringIO(b"".join(pieces).decode())))), 1 + 5 + 12 * 120)
        self.assertGreater(len(pieces), 2)
        self.assertLessEqual(len(queries), 25, "14 slums in 2 batches of 3 queries, plus session, user and permission reads")

    def test_a_city_is_not_read_before_the_download_starts(self):
        with patch.object(export_data.exportMethods, "slum_rhs_rows", side_effect=AssertionError("read too early")) as read_slums:
            response = self.post(gisdata_cityname=self.city.id)
            self.assertEqual(response.status_code, 200)
            read_slums.assert_not_called()

    def test_a_failure_part_way_is_written_in_the_file(self):
        def broken(*args):
            yield {"Household number": "1"}
            raise RuntimeError("database went away")
        with patch.object(export_data.exportMethods, "slum_rhs_rows", side_effect=broken), self.assertLogs("mastersheet.views", "ERROR"):
            _, text = read(self.post(gisdata_cityname=self.city.id))
        self.assertIn("THIS FILE IS INCOMPLETE", text)

    # Access

    def test_signed_out_visitor_is_sent_to_login(self):
        self.client.logout()
        self.assertEqual(self.post(gisdata_slumname=self.slum.id).status_code, 302)

    def test_mastersheet_permission_alone_is_not_enough(self):
        self.client.force_login(self.user("Testville"))
        self.assertEqual(self.post(gisdata_slumname=self.slum.id).status_code, 403)
        self.assertEqual(self.post(gisdata_cityname=self.city.id).status_code, 403)

    def test_gis_user_gets_only_the_cities_of_their_groups(self):
        elsewhere = make_city("Elsewhere")
        far_slum = make_slum(elsewhere, "Far Slum")
        self.client.force_login(self.user("GIS", "Testville"))
        self.assertEqual(self.post(gisdata_slumname=self.slum.id).status_code, 200)
        self.assertEqual(self.post(gisdata_cityname=self.city.id).status_code, 200)
        self.assertEqual(self.post(gisdata_slumname=far_slum.id).status_code, 403)
        self.assertEqual(self.post(gisdata_cityname=elsewhere.id).status_code, 403)
