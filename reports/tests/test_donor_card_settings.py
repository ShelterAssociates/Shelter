"""What a project shows on its donor cards: parameters, indicators, names, wording, targets."""

from django.test import TestCase

from reports.models import BeneficiaryIndicator, SponsorProjectDeliverable, WorkProgressParameter
from reports.services.donor_card import card_data, project_settings, save_project_settings
from reports.services.monthly_report_service import initialize_beneficiary_values, initialize_monthly_work_progress
from reports.tests.support import draw, make_month


class ProjectSettingsTests(TestCase):
    def setUp(self):
        self.month = make_month()
        self.project = self.month.project_report
        self.toilets = WorkProgressParameter.objects.get(name="Toilets Completed")
        self.factsheets = WorkProgressParameter.objects.get(name="Factsheets Assigned")

    def row_names(self):
        return [row["name"] for row in card_data(self.month)["work"]["rows"]]

    def test_unchosen_parameter_never_reaches_the_card(self):
        problems = save_project_settings(self.project, {"parameters": [self.toilets.id]})

        html = draw(card_data(self.month))

        self.assertEqual(problems, {})
        self.assertIn("Toilets Completed", html)
        self.assertNotIn("Factsheets Assigned", html)

    def test_parameters_keep_the_chosen_order(self):
        save_project_settings(self.project, {"parameters": [self.toilets.id, self.factsheets.id]})
        self.assertEqual(self.row_names(), ["Toilets Completed", "Factsheets Assigned"])

        save_project_settings(self.project, {"parameters": [self.factsheets.id, self.toilets.id]})
        self.assertEqual(self.row_names(), ["Factsheets Assigned", "Toilets Completed"])

    def test_no_choice_shows_every_active_parameter(self):
        self.assertEqual(self.row_names(), ["Factsheets Assigned", "Toilets Completed"])
        self.assertEqual(project_settings(self.project)["parameters"], [self.factsheets.id, self.toilets.id])

    def test_stale_ids_are_ignored(self):
        gone = WorkProgressParameter.objects.create(name="Gone")
        initialize_monthly_work_progress(self.month)
        save_project_settings(self.project, {"parameters": [gone.id, self.factsheets.id, self.toilets.id, 999999]})
        gone.delete()
        WorkProgressParameter.objects.filter(id=self.factsheets.id).update(is_active=False)

        self.assertEqual(project_settings(self.project)["parameters"], [self.toilets.id])
        self.assertEqual(self.row_names(), ["Toilets Completed"])

    def test_indicators_show_in_the_chosen_order(self):
        households = BeneficiaryIndicator.objects.get(name="Households Benefited")
        women = BeneficiaryIndicator.objects.get(name="Female Beneficiaries")

        save_project_settings(self.project, {"indicators": [women.id]})
        self.assertEqual([item["name"] for item in card_data(self.month)["beneficiaries"]], ["Female Beneficiaries"])

        save_project_settings(self.project, {"indicators": [women.id, households.id]})
        self.assertEqual([item["name"] for item in card_data(self.month)["beneficiaries"]],
                         ["Female Beneficiaries", "Households Benefited"])

    def test_no_choice_shows_the_first_four_active_indicators(self):
        for name in ("Male Beneficiaries", "Children", "Senior Citizens"):
            BeneficiaryIndicator.objects.create(name=name)
        initialize_beneficiary_values(self.month)

        self.assertEqual([item["name"] for item in card_data(self.month)["beneficiaries"]],
                         ["Households Benefited", "Female Beneficiaries", "Male Beneficiaries", "Children"])

    def test_nine_indicators_can_be_chosen(self):
        ids = [BeneficiaryIndicator.objects.create(name="Extra %d" % number).id for number in range(9)]

        self.assertEqual(save_project_settings(self.project, {"indicators": ids}), {})
        initialize_beneficiary_values(self.month)

        self.assertEqual(len(card_data(self.month)["beneficiaries"]), 9)

    def test_more_than_nine_indicators_is_refused(self):
        ids = [BeneficiaryIndicator.objects.create(name="Extra %d" % number).id for number in range(10)]

        problems = save_project_settings(self.project, {"indicators": ids})

        self.assertEqual(problems, {"indicators": "The card shows at most 9."})
        self.assertEqual(self.project.card_settings.get("indicators", []), [])

    def test_wording_changes_the_headings(self):
        save_project_settings(self.project, {"wording": {"title": "Donor-wise Monthly Progress Report", "nonsense": "x"}})

        card = card_data(self.month)

        self.assertEqual(card["wording"]["title"], "Donor-wise Monthly Progress Report")
        self.assertEqual(card["wording"]["work"], "Work Progress")
        self.assertNotIn("nonsense", card["wording"])

    def test_wording_with_markup_is_refused_and_the_old_wording_kept(self):
        save_project_settings(self.project, {"wording": {"title": "Monthly card"}})

        problems = save_project_settings(self.project, {"wording": {"title": "<script>x</script>", "work": "Outcomes"}})

        self.assertEqual(problems, {"wording.title": "Heading “Monthly Progress Updates”: the text cannot contain < or >."})
        self.assertEqual(card_data(self.month)["wording"]["title"], "Monthly card")
        self.assertEqual(card_data(self.month)["wording"]["work"], "Outcomes")

    def test_wording_longer_than_its_box_is_refused(self):
        problems = save_project_settings(self.project, {"wording": {"title": "x" * 41}})

        self.assertEqual(problems, {"wording.title": "Heading “Monthly Progress Updates”: at most 40 characters. This has 41."})

    def test_an_empty_wording_goes_back_to_the_default(self):
        save_project_settings(self.project, {"wording": {"title": "Monthly card"}})
        save_project_settings(self.project, {"wording": {"title": "  "}})

        self.assertEqual(card_data(self.month)["wording"]["title"], "Monthly Progress Updates")

    def test_names_replace_master_names_on_this_projects_card(self):
        deliverable = self.month.deliverable_achievements.get().deliverable
        slum = self.project.project_locations.order_by("id").first()
        women = BeneficiaryIndicator.objects.get(name="Female Beneficiaries")

        problems = save_project_settings(self.project, {"names": {
            "deliverable:%d" % deliverable.id: "One Home, One Toilet",
            "location:%d" % slum.id: "Shastri Ngr",
            "indicator:%d" % women.id: "Women and girls",
            "parameter:%d" % self.toilets.id: "Toilets built",
            "junk": "x",
        }})

        card = card_data(self.month)
        self.assertEqual(problems, {})
        self.assertEqual(card["deliverables"][0]["name"], "One Home, One Toilet")
        self.assertEqual(card["locations"][0], "Shastri Ngr")
        self.assertEqual(card["work"]["locations"][0]["name"], "Shastri Ngr")
        self.assertIn("Women and girls", [item["name"] for item in card["beneficiaries"]])
        self.assertIn("Toilets built", self.row_names())
        self.assertNotIn("junk", project_settings(self.project)["names"])

    def test_a_name_with_markup_is_refused(self):
        deliverable = self.month.deliverable_achievements.get().deliverable
        key = "deliverable:%d" % deliverable.id

        problems = save_project_settings(self.project, {"names": {key: "<b>Toilet</b>"}})

        self.assertEqual(problems, {"names." + key: "Deliverable name on the card: the text cannot contain < or >."})
        self.assertEqual(card_data(self.month)["deliverables"][0]["name"], "One Home One Toilet")

    def test_targets_are_saved_for_this_project(self):
        row = self.project.project_deliverables.get()

        problems = save_project_settings(self.project, {"targets": {str(row.id): {"target_value": "300", "unit": "toilets"}}})

        row.refresh_from_db()
        self.assertEqual(problems, {})
        self.assertEqual((row.target_value, row.unit), (300, "toilets"))

    def test_a_target_that_is_not_a_whole_number_is_refused(self):
        row = self.project.project_deliverables.get()

        problems = save_project_settings(self.project, {"targets": {str(row.id): {"target_value": "3.5"}}})

        row.refresh_from_db()
        self.assertEqual(problems, {"targets.%d" % row.id: "Target of One Home One Toilet: whole numbers only, from 0 to 999,999."})
        self.assertEqual(row.target_value, 226)

    def test_an_empty_target_clears_it(self):
        row = self.project.project_deliverables.get()

        save_project_settings(self.project, {"targets": {str(row.id): {"target_value": ""}}})

        row.refresh_from_db()
        self.assertIsNone(row.target_value)

    def test_targets_of_another_project_are_not_touched(self):
        other = SponsorProjectDeliverable.objects.create(
            project_report=type(self.project).objects.create(
                sponsor_project=self.project.sponsor_project, start_month=self.project.start_month,
                end_month=self.project.end_month),
            deliverable=self.month.deliverable_achievements.get().deliverable, target_value=10)

        save_project_settings(self.project, {"targets": {str(other.id): {"target_value": "999"}}})

        other.refresh_from_db()
        self.assertEqual(other.target_value, 10)

    def test_a_payload_that_is_not_a_dict_changes_nothing(self):
        self.assertEqual(save_project_settings(self.project, ["parameters"]), {})
        self.assertEqual(save_project_settings(self.project, {"parameters": "all", "wording": 3, "names": [], "targets": "x"}), {})
