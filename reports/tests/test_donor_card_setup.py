"""Setting a donor project up from the Donor Report tab and Project settings, without the admin tables."""

import json
from datetime import date

from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile

from master.models import Slum
from reports.models import (
    BeneficiaryIndicator,
    Deliverable,
    SponsorProjectDeliverable,
    SponsorProjectReportDetails,
    WorkProgressParameter,
)
from reports.services import donor_setup
from reports.services.donor_card import card_data, ready_check
from reports.tests.support import image_bytes, make_month
from reports.tests.test_donor_card import CardTestCase
from sponsor.models import SponsorProject
from survey.tests.support import make_city, make_slum


class SetupTestCase(CardTestCase):
    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.project = self.month.project_report
        self.user = User.objects.get(username="shelter")
        self.spare = SponsorProject.objects.create(
            name="Toilet facilitation WP&E 2026_27", project_type="1", funds_sponsored=100, status="2",
            created_by=self.user, sponsor=self.project.sponsor_project.sponsor)
        self.slums = list(Slum.objects.order_by("id"))


class CreateProjectTests(SetupTestCase):
    def create(self, **changes):
        payload = {"sponsor_project": self.spare.id, "start": "2026-04", "end": "2026-06",
                   "locations": [self.slums[0].id]}
        payload.update(changes)
        return donor_setup.create_project(self.user, payload)

    def test_a_project_gets_its_months_and_rows(self):
        project, problems = self.create()

        self.assertEqual(problems, {})
        self.assertEqual((project.start_month, project.end_month), (date(2026, 4, 1), date(2026, 6, 1)))
        self.assertEqual([m.month.month for m in project.monthly_reports.order_by("month")], [4, 5, 6])
        self.assertEqual(list(project.project_locations.all()), [self.slums[0]])
        self.assertEqual(project.monthly_reports.first().work_progress.count(), 2)

    def test_a_sponsor_project_has_one_donor_report(self):
        project, problems = self.create(sponsor_project=self.project.sponsor_project_id)

        self.assertIsNone(project)
        self.assertEqual(problems, {"sponsor_project": "This sponsor project already has a donor report."})

    def test_missing_and_wrong_values_are_named(self):
        project, problems = donor_setup.create_project(self.user, {})
        self.assertIsNone(project)
        self.assertEqual(problems, {
            "sponsor_project": "Choose a sponsor project.",
            "period": "Choose the first and the last month.",
            "locations": "Choose at least one slum.",
        })
        self.assertEqual(self.create(start="2026-06", end="2026-04")[1], {"period": "The last month is before the first."})
        self.assertEqual(self.create(start="2020-01", end="2026-04")[1], {"period": "At most 60 months."})
        self.assertEqual(self.create(start="April", end="2026-13")[1], {"period": "Choose the first and the last month."})
        self.assertEqual(self.create(locations=[999999, "x"])[1], {"locations": "Choose at least one slum."})
        self.assertEqual(SponsorProjectReportDetails.objects.count(), 1)

    def test_a_slum_outside_the_users_cities_is_not_added(self):
        other_city = make_city("Sangli")
        outside = make_slum(other_city, "Sangli Slum", "SS1")
        thane = Group.objects.create(name="Thane")
        limited = User.objects.create_user("limited", password="x", is_staff=True)
        limited.groups.add(thane)

        project, problems = donor_setup.create_project(limited, {
            "sponsor_project": self.spare.id, "start": "2026-04", "end": "2026-04",
            "locations": [outside.id, self.slums[0].id]})

        self.assertEqual(problems, {})
        self.assertEqual(list(project.project_locations.all()), [self.slums[0]])

    def test_slum_search_is_limited_to_the_users_cities(self):
        make_slum(make_city("Sangli"), "Shastri Chowk", "SC1")
        limited = User.objects.create_user("limited", password="x", is_staff=True)
        limited.groups.add(Group.objects.create(name="Thane"))

        self.assertEqual([row["name"] for row in donor_setup.search_slums(self.user, "shastri")],
                         ["Shastri Chowk", "Shastri Nagar"])
        self.assertEqual([row["name"] for row in donor_setup.search_slums(limited, "shastri")], ["Shastri Nagar"])
        self.assertEqual(donor_setup.search_slums(self.user, " "), [])


class UpdateProjectTests(SetupTestCase):
    def update(self, payload):
        return donor_setup.update_project(self.user, self.project, payload)

    def test_a_longer_period_adds_months(self):
        problems = self.update({"period": {"start": "2026-01", "end": "2026-04"}})

        self.project.refresh_from_db()
        self.assertEqual(problems, {})
        self.assertEqual([m.month.month for m in self.project.monthly_reports.order_by("month")], [1, 2, 3, 4])
        self.assertEqual(self.project.end_month, date(2026, 4, 1))

    def test_a_shorter_period_is_refused(self):
        self.update({"period": {"start": "2026-01", "end": "2026-04"}})

        problems = self.update({"period": {"start": "2026-02", "end": "2026-04"}})

        self.assertEqual(problems, {"period": "Months already made are kept, so the period can only be made longer."})
        self.assertEqual(self.project.monthly_reports.count(), 4)

    def test_slums_can_be_added_and_taken_off(self):
        extra = make_slum(Slum.objects.first().electoral_ward.administrative_ward.city, "Laxmi Nagar", "LX1")

        self.update({"locations": [self.slums[0].id, extra.id]})

        names = [place["name"] for place in card_data(self.month)["work"]["locations"]]
        self.assertEqual(names, ["Shastri Nagar", "Laxmi Nagar"])
        self.assertEqual(self.month.work_progress.filter(location=extra).count(), 2)

    def test_the_last_slum_cannot_be_taken_off(self):
        self.assertEqual(self.update({"locations": []}), {"locations": "Choose at least one slum."})
        self.assertEqual(self.project.project_locations.count(), 2)

    def test_a_deliverable_is_added_with_its_rows(self):
        cups = Deliverable.objects.create(name="Menstrual Hygiene Management")

        problems = self.update({"add_deliverables": [cups.id, cups.id, 999999]})

        self.assertEqual(problems, {})
        self.assertEqual([item["name"] for item in card_data(self.month)["deliverables"]],
                         ["One Home One Toilet", "Menstrual Hygiene Management"])

    def test_a_deliverable_is_added_together_with_its_target_and_unit(self):
        cups = Deliverable.objects.create(name="Menstrual Hygiene Management")

        problems = self.update({"new_deliverables": [{"id": cups.id, "target_value": "450", "unit": "women"}, {"id": 999999}, "x"]})

        row = self.project.project_deliverables.get(deliverable=cups)
        self.assertEqual(problems, {})
        self.assertEqual((row.target_value, row.unit), (450, "women"))
        self.assertEqual(card_data(self.month)["deliverables"][1]["target"], 450)

    def test_a_new_deliverables_bad_target_is_named_and_the_deliverable_still_added(self):
        cups = Deliverable.objects.create(name="Menstrual Hygiene Management")

        problems = self.update({"new_deliverables": [{"id": cups.id, "target_value": "many"}]})

        self.assertEqual(problems, {"new_deliverables.%d" % cups.id: "Target of Menstrual Hygiene Management: whole numbers only, from 0 to 999,999."})
        self.assertIsNone(self.project.project_deliverables.get(deliverable=cups).target_value)

    def test_a_removed_deliverable_leaves_the_card(self):
        row = self.project.project_deliverables.get()

        self.update({"remove_deliverables": [row.id]})

        self.assertEqual(card_data(self.month)["deliverables"], [])
        self.assertEqual(SponsorProjectDeliverable.objects.count(), 0)

    def test_another_projects_deliverable_row_is_not_removed(self):
        other, problems = donor_setup.create_project(self.user, {
            "sponsor_project": self.spare.id, "start": "2026-04", "end": "2026-04", "locations": [self.slums[0].id]})
        row = SponsorProjectDeliverable.objects.create(project_report=other, deliverable=Deliverable.objects.first())

        self.update({"remove_deliverables": [row.id]})

        self.assertTrue(SponsorProjectDeliverable.objects.filter(id=row.id).exists())


class MasterTests(SetupTestCase):
    def icon(self):
        return SimpleUploadedFile("icon.png", image_bytes(image_format="PNG"), content_type="image/png")

    def test_a_deliverable_is_created_with_its_icon(self):
        row, problems = donor_setup.create_master("deliverable", {"name": " Spatial Mapping ", "abbrevation": "Maps"}, self.icon())

        self.assertEqual(problems, {})
        self.assertEqual((row.name, row.abbrevation), ("Spatial Mapping", "Maps"))
        self.assertTrue(row.icon.name.startswith("deliverable_icons/"))

    def test_a_parameter_and_an_indicator_are_created(self):
        parameter, problems = donor_setup.create_master("parameter", {"name": "Menstrual Cups Distributed", "unit": "Count"}, None)
        indicator, more = donor_setup.create_master("indicator", {"name": "Children", "unit": "Individuals"}, self.icon())

        self.assertEqual((problems, more), ({}, {}))
        self.assertEqual((parameter.unit, parameter.is_active), ("Count", True))
        self.assertTrue(indicator.icon)

    def test_names_must_be_new_plain_and_present(self):
        cases = {"": "Give it a name.", "<b>x</b>": "Text cannot contain < or >.", "one home one toilet": "There is already one with this name.",
                 "x" * 41: "At most 40 characters."}
        for name, message in cases.items():
            row, problems = donor_setup.create_master("deliverable", {"name": name}, None)
            self.assertIsNone(row, name)
            self.assertEqual(problems, {"name": message}, name)
        self.assertEqual(Deliverable.objects.count(), 1)

    def test_an_icon_that_is_not_an_image_is_refused_and_nothing_is_created(self):
        bad = SimpleUploadedFile("icon.png", b"<svg onload=alert(1)>", content_type="image/png")

        row, problems = donor_setup.create_master("indicator", {"name": "Children"}, bad)

        self.assertIsNone(row)
        self.assertIn("icon", problems)
        self.assertFalse(BeneficiaryIndicator.objects.filter(name="Children").exists())

    def test_an_unknown_kind_is_refused(self):
        self.assertEqual(donor_setup.create_master("sponsor", {"name": "x"}, None), (None, {"kind": "Unknown list."}))

    def test_an_icon_is_replaced_and_the_month_becomes_ready_for_it(self):
        deliverable = self.month.deliverable_achievements.get().deliverable
        self.assertIn("One Home One Toilet has no icon.", [line["message"] for line in ready_check(self.month)])

        problems = donor_setup.save_icon(deliverable, self.icon())

        self.assertEqual(problems, {})
        self.assertNotIn("One Home One Toilet has no icon.", [line["message"] for line in ready_check(self.month)])


class SetupViewTests(SetupTestCase):
    def post(self, url, body):
        return self.client.post(url, json.dumps(body), content_type="application/json")

    def staff_with(self, *codenames):
        user = User.objects.create_user("clerk", password="x", is_staff=True)
        user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))
        self.client.force_login(user)
        return user

    def test_anonymous_and_non_staff_are_refused_everywhere(self):
        urls = [("get", "/reports/donor-report/slums/?q=sh"), ("post", "/reports/donor-report/projects/new/"),
                ("post", "/reports/donor-report/masters/deliverable/"),
                ("post", "/reports/donor-report/masters/deliverable/%d/icon/" % Deliverable.objects.first().id)]
        for method, url in urls:
            self.assertEqual(getattr(self.client, method)(url).status_code, 302, url)
        self.client.force_login(User.objects.create_user("visitor", password="x"))
        for method, url in urls:
            self.assertNotEqual(getattr(self.client, method)(url).status_code, 200, url)

    def test_a_project_is_created_from_the_tab(self):
        self.client.force_login(self.user)

        response = self.post("/reports/donor-report/projects/new/", {
            "sponsor_project": self.spare.id, "start": "2026-04", "end": "2026-05", "locations": [self.slums[0].id]})

        project = SponsorProjectReportDetails.objects.get(sponsor_project=self.spare)
        self.assertEqual(response.json(), {"project": project.id, "name": "Toilet facilitation WP&E 2026_27"})

    def test_creating_a_project_reports_what_is_missing(self):
        self.client.force_login(self.user)

        response = self.post("/reports/donor-report/projects/new/", {"sponsor_project": self.spare.id})

        self.assertEqual(response.status_code, 400)
        self.assertIn("period", response.json()["problems"])

    def test_staff_without_the_add_permission_cannot_create(self):
        self.staff_with()

        project = self.post("/reports/donor-report/projects/new/", {
            "sponsor_project": self.spare.id, "start": "2026-04", "end": "2026-05", "locations": [self.slums[0].id]})
        master = self.client.post("/reports/donor-report/masters/parameter/", {"name": "New one"})

        self.assertEqual((project.status_code, master.status_code), (403, 403))
        self.assertEqual(project.json()["message"], "You do not have permission to do this.")
        self.assertFalse(WorkProgressParameter.objects.filter(name="New one").exists())

    def test_staff_with_the_permission_can_create_a_master(self):
        self.staff_with("add_workprogressparameter")

        response = self.client.post("/reports/donor-report/masters/parameter/", {"name": "Menstrual Cups Distributed", "unit": "Count"})

        row = WorkProgressParameter.objects.get(name="Menstrual Cups Distributed")
        self.assertEqual(response.json(), {"id": row.id, "name": "Menstrual Cups Distributed", "icon": ""})

    def test_a_new_deliverable_answers_its_icon_and_joins_no_project_by_itself(self):
        self.client.force_login(self.user)

        response = self.client.post("/reports/donor-report/masters/deliverable/", {
            "name": "Spatial Mapping",
            "icon": SimpleUploadedFile("icon.png", image_bytes(image_format="PNG"), content_type="image/png")})

        body = response.json()
        self.assertEqual((response.status_code, body["name"]), (200, "Spatial Mapping"))
        self.assertTrue(body["icon"].startswith("/media/deliverable_icons/"))
        self.assertEqual(self.project.project_deliverables.count(), 1)

    def test_settings_post_adds_a_deliverable_with_its_target(self):
        self.client.force_login(self.user)
        cups = Deliverable.objects.create(name="Menstrual Hygiene Management")

        response = self.post("/reports/donor-report/project/%d/settings/" % self.project.id, {
            "new_deliverables": [{"id": cups.id, "target_value": "450", "unit": "women"}],
            "names": {"deliverable:%d" % cups.id: "MHM sessions"}})

        month = type(self.month).objects.get(pk=self.month.pk)
        self.assertEqual(response.json(), {"problems": {}})
        self.assertEqual([(item["name"], item["target"]) for item in card_data(month)["deliverables"]],
                         [("One Home One Toilet", 226), ("MHM sessions", 450)])

    def test_an_icon_is_replaced_from_the_settings(self):
        self.client.force_login(self.user)
        deliverable = Deliverable.objects.first()

        response = self.client.post("/reports/donor-report/masters/deliverable/%d/icon/" % deliverable.id, {
            "icon": SimpleUploadedFile("icon.png", image_bytes(image_format="PNG"), content_type="image/png")})

        deliverable.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["icon"].startswith("/media/deliverable_icons/"))

    def test_settings_post_changes_the_setup(self):
        self.client.force_login(self.user)
        cups = Deliverable.objects.create(name="Menstrual Hygiene Management")

        response = self.post("/reports/donor-report/project/%d/settings/" % self.project.id, {
            "period": {"start": "2026-02", "end": "2026-03"}, "add_deliverables": [cups.id]})

        self.assertEqual(response.json(), {"problems": {}})
        self.assertEqual(self.project.monthly_reports.count(), 2)
        self.assertEqual(self.project.project_deliverables.count(), 2)

    def test_slum_search_answers_names_with_their_city(self):
        self.client.force_login(self.user)

        response = self.client.get("/reports/donor-report/slums/", {"q": "ghol"})

        self.assertEqual(response.json(), {"slums": [{"id": self.slums[1].id, "name": "Gholai Nagar", "city": "Thane"}]})

    def test_the_tab_offers_sponsor_projects_and_the_link_to_make_one(self):
        self.client.force_login(self.user)

        response = self.client.get("/reports/")

        self.assertContains(response, '<option value="%d">Toilet facilitation WP&amp;E 2026_27</option>' % self.spare.id)
        self.assertNotContains(response, '<option value="%d">' % self.project.sponsor_project_id)
        self.assertContains(response, 'href="/accounts/sponsor/sponsorproject/add/"')

    def test_the_settings_panel_offers_the_setup(self):
        self.client.force_login(self.user)
        Deliverable.objects.create(name="Menstrual Hygiene Management")

        response = self.client.get("/reports/donor-report/project/%d/settings/" % self.project.id)

        for text in ("Menstrual Hygiene Management", 'value="2026-02"', "New work progress parameter", "Remove"):
            self.assertContains(response, text)
