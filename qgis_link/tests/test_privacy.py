"""No personal value leaves the server unless its own column is ticked."""

import datetime
from unittest import mock

from graphs.models import FollowupData
from mastersheet.models import (
    ActivityType, CommunityMobilization, Invoice, InvoiceItems, MaterialType, SBMUpload, ToiletConstruction, Vendor,
)
from qgis_link import columns
from qgis_link.models import CheckSetting, Download
from qgis_link.tests.support import only_own_tables
from qgis_link.tests.test_gaps import register
from qgis_link.tests.test_rows import SlumCase
from qgis_link.tests.test_shapes import draw
from survey.models import Answer, Concept, Record

DAY = datetime.date
NAME, MOBILE, AADHAAR = "Zubeida Marker", "9876500001", "4321 8765 0001"
SBM_NAME, SBM_MOBILE, SBM_AADHAAR = "Applicant Marker", "9876500002", "432187650002"
COMMENT = "comment-marker"
MARKERS = (NAME, MOBILE, AADHAAR, SBM_NAME, SBM_MOBILE, SBM_AADHAAR, COMMENT)


class PrivacyTests(SlumCase):
    def setUp(self):
        super().setUp()
        self.household = register(self.slum, "35", **{
            "group_og5bx85/Full_name_of_the_head_of_the_household": NAME,
            "group_el9cl08/Enter_the_10_digit_mobile_number": MOBILE, "group_el9cl08/Aadhar_number": AADHAAR,
        })
        SBMUpload.objects.create(slum=self.slum, household_number="35", name=SBM_NAME, phone_number=SBM_MOBILE,
                                 aadhar_number=SBM_AADHAAR, sbm_comment=COMMENT)
        ToiletConstruction.objects.create(slum=self.slum, household_number="35", agreement_date=DAY(2026, 1, 1), comment=COMMENT)
        draw(self.slum, "35")

    def addresses(self):
        return ["groups/", "cities/", "cities/{}/slums/".format(self.city.pk), "cities/{}/boundaries/".format(self.city.pk),
                "cities/{}/map/".format(self.city.pk)] + [
            "slums/{}/{}/".format(self.slum.pk, last) for last in ("data", "houses", "health")]

    def assert_no_marker(self, content, but=()):
        for marker in MARKERS:
            if marker not in but:
                self.assertNotIn(marker.encode("utf-8"), content)

    def test_no_personal_value_in_any_answer(self):
        for address in self.addresses():
            response = self.get(address)
            self.assertEqual(response.status_code, 200, address)
            self.assert_no_marker(response.content)

    def test_personal_column_only_with_its_tick(self):
        self.profile.personal = ["phone_number"]
        self.profile.save()
        response = self.get("slums/{}/data/".format(self.slum.pk))
        self.assertTrue(response.json()["personal"])
        self.assertIn(SBM_MOBILE.encode("utf-8"), response.content)
        self.assert_no_marker(response.content, but=(SBM_MOBILE,))
        self.assertTrue(Download.objects.get().has_personal)

    def test_personal_values_typed_into_other_answers_are_hidden(self):
        self.household.rhs_data = dict(self.household.rhs_data, **{
            "group_el9cl08/How_many": "call {}".format(MOBILE), "group_el9cl08/House_area_in_sq_ft": int(MOBILE),
            "group_el9cl08/Type_of_structure_of_the_house": "Pucca, {}".format(AADHAAR)})
        self.household.save()
        ToiletConstruction.objects.update(comment="{} has moved".format(NAME.lower()))
        self.profile.columns += ["comment"]
        self.profile.save()
        response = self.get("slums/{}/data/".format(self.slum.pk))
        self.assert_no_marker(response.content.lower())
        self.assert_no_marker(response.content)
        self.assertNotIn(NAME.lower().encode("utf-8"), response.content)
        self.assertEqual(self.data()["35"]["comment"], "[hidden] [hidden] has moved")

    def test_a_free_answer_in_a_followup_cannot_come_out_as_an_activity(self):
        """Follow-up answers are laid over the row under their own names, activity columns included."""
        ActivityType.objects.create(name="Survey talk", key="s", display_flag=True, display_order=1)
        FollowupData.objects.create(slum=self.slum, city=self.city, household_number="35",
                                    submission_date=self.sign_in.created_on, followup_data={"Survey talk": COMMENT})
        answer = self.answer()
        self.assertIn("Survey talk", [column["key"] for column in answer["columns"]])
        self.assert_no_marker(self.get("slums/{}/data/".format(self.slum.pk)).content)
        self.assertEqual(answer["as_typed"], {})

    def test_activity_columns_hold_days_only(self):
        talk = ActivityType.objects.create(name="Samitee meeting 1", key="1", display_flag=True, display_order=1)
        named = ActivityType.objects.create(name="name", key="2", display_flag=True, display_order=2)
        for kind in (talk, named):
            CommunityMobilization.objects.create(slum=self.slum, activity_type=kind, household_number=["35"],
                                                 activity_date=DAY(2026, 1, 9))
        row = self.data()["35"]
        self.assertEqual(row["Samitee meeting 1"], "2026-01-09")
        self.assertNotIn("name", row)

    def test_a_house_with_a_hygiene_visit_looks_like_one_without(self):
        """Its visits use the monitoring form of the toilets, and no column may tell that such a house was visited."""
        register(self.slum, "36")
        project = Concept.objects.create(key="project-type", name="Project type")
        issue = Concept.objects.create(key="issue-details", name="Issue details")
        visit = Record.objects.create(
            provider="avni", kind="encounter", external_id="visit", subject_type="Household", encounter_type="Monitoring Form",
            slum=self.slum, city=self.city, household_number="36", record_datetime=self.sign_in.created_on)
        answer = Answer.objects.create(record=visit, question=project, value_text="MHM")
        Answer.objects.create(record=visit, question=issue, value_text=COMMENT)
        self.profile.columns += ["mon_issue"]
        self.profile.save()
        keys = ("mon_visits", "mon_last", "visits_total", "visit:Monitoring Form")
        self.assertEqual([self.data()["36"][key] for key in keys], [None] * 4)
        self.assert_no_marker(self.get("slums/{}/data/".format(self.slum.pk)).content)
        Answer.objects.filter(pk=answer.pk).update(value_text="OHOT")
        self.assertEqual([self.data()["36"][key] is None for key in keys], [False] * 4)

    def test_amounts_never_sent(self):
        invoice = Invoice.objects.create(vendor=Vendor.objects.create(name="V", gst_number="G", city=self.city),
                                         invoice_number="INV-MARKER", invoice_date=DAY(2026, 1, 6), paid=False,
                                         created_by=self.person, modified_by=self.person)
        InvoiceItems.objects.create(invoice=invoice, material_type=MaterialType.objects.create(name="Bricks", display_flag=True,
                                                                                              display_order=1),
                                    slum=self.slum, household_numbers=["35"], phase="1", total=4817.25, created_by=self.person,
                                    modified_by=self.person)
        self.profile.columns += ["p1_amount", "invoice_numberBricks"]
        self.profile.groups += ["invoices", "deliveries"]
        self.profile.save()
        content = self.get("slums/{}/data/".format(self.slum.pk)).content
        for marker in (b"4817", b"p1_amount", b"INV-MARKER"):
            self.assertNotIn(marker, content)

    def test_hidden_check_never_reaches_the_data_answer(self):
        built = self.built(["cup_take_back", "cup_followup_overdue", "no_challan", "brand_new", "written_off"])
        CheckSetting.objects.create(key="cup_take_back", show_to_gis=True, needs_care=True)
        with mock.patch("mastersheet.sheet.build.build", return_value=built):
            row = self.data()["35"]
        self.assertEqual((row["data_checks"], row["needs_care"]), ("Written off", False))

    test_cup_checks_never_leave = test_unknown_check_is_hidden = test_hidden_check_never_reaches_the_data_answer

    def built(self, failed):
        return {"groups": columns.fixed_groups(), "rows": [
            {"Household_number": "35", "Household_id": 1, "checks": failed, "check_titles": ", ".join(failed)}]}

    def test_sheet_cache_is_not_used(self):
        with mock.patch("mastersheet.sheet.build.sheet", side_effect=AssertionError("the shared copy was used")):
            self.answer()

    def test_an_error_never_repeats_a_value(self):
        with mock.patch("mastersheet.sheet.build.build", side_effect=ValueError("bad date {}".format(NAME))):
            with self.assertLogs("qgis_link.rows", "ERROR") as log:
                response = self.get("slums/{}/data/".format(self.slum.pk))
        self.assertEqual((response.status_code, response.json()), (500, {"error": "server"}))
        self.assertIn("ValueError", log.output[0])
        self.assertNotIn(NAME, "".join(log.output))

    def test_plugin_routes_write_only_their_own_tables(self):
        with only_own_tables():
            for address in self.addresses():
                self.assertEqual(self.get(address).status_code, 200, address)
