"""Which columns may leave."""

from django.test import TestCase, override_settings

from mastersheet.sheet.columns import household_columns, sheet_groups
from qgis_link import columns
from qgis_link.models import Profile
from qgis_link.tests.support import make_person, signed_in


class ColumnTests(TestCase):
    def setUp(self):
        self.profile = columns.starting_profile()
        self.groups = sheet_groups(["Samitee meeting 1"], ["Bricks"], ["Monitoring Form"])

    def allowed(self, groups=None):
        return columns.allowed_keys(self.profile, groups or self.groups)

    def test_starting_profile_has_no_personal_and_no_held_back_columns(self):
        held_back = columns.PERSONAL_KEYS + columns.STARTING_HELD_BACK + columns.NEVER_KEYS
        self.assertEqual(self.profile.name, "GIS standard")
        self.assertEqual(self.allowed() & set(held_back), set())
        self.assertEqual(self.profile.personal, [])
        self.assertIn("status", self.allowed())
        for key in ("group_oi8ts04/If_yes_why", "group_oi8ts04/If_no_why", "group_oi8ts04/Reason_for_not_using_toilet"):
            self.assertNotIn(key, self.allowed())

    def test_starting_profile_is_made_once(self):
        self.assertEqual(columns.starting_profile(), self.profile)
        self.assertEqual(Profile.objects.count(), 1)

    def test_never_keys_cannot_be_enabled(self):
        self.profile.columns += list(columns.NEVER_KEYS)
        self.profile.personal = list(columns.NEVER_KEYS)
        self.assertEqual(self.allowed() & set(columns.NEVER_KEYS), set())

    def test_new_column_is_not_shared_by_default(self):
        group = [group for group in self.groups if group["key"] == "rhs"][0]
        group["columns"].append({"data": "brand_new", "title": "Brand new", "kind": ""})
        self.assertNotIn("brand_new", self.allowed())

    def test_personal_needs_its_own_tick(self):
        self.profile.columns += list(columns.PERSONAL_KEYS)
        self.assertEqual(self.allowed() & set(columns.PERSONAL_KEYS), set())
        self.profile.personal = ["phone_number"]
        self.assertEqual(self.allowed() & set(columns.PERSONAL_KEYS), {"phone_number"})

    def test_mhm_and_overview_are_never_offered(self):
        self.profile.groups += list(columns.NEVER_GROUPS)
        self.profile.columns += ["mhm_cup_given", "mhm_cup_status", "mon_status"]
        self.assertEqual({column["group"] for column in columns.chosen_columns(self.profile, self.groups)}
                         & set(columns.NEVER_GROUPS), set())
        self.assertNotIn("mhm_cup_given", self.allowed())
        self.assertEqual({group["key"] for group in columns.page_groups()} & set(columns.NEVER_GROUPS), set())

    def test_cups_need_their_own_tick(self):
        """Ticked anywhere else they stay on the server. What was said about using a cup never leaves."""
        self.profile.personal = ["mhm_cup_given", "mhm_last_answers", "mhm_cup_status"]
        found = [(column["data"], column["group"]) for column in columns.chosen_columns(self.profile, self.groups) if column["data"].startswith("mhm")]
        self.assertEqual(found, [("mhm_cup_given", "mhm")])
        self.assertIn("mhm", columns.shared_groups(self.profile))
        self.assertIn("mhm_cup_given", columns.shared_now(self.profile)["columns"])
        self.assertFalse(columns.may_leave("mhm_cup_given", Profile(groups=["mhm"], columns=["mhm_cup_given"])))

    def test_no_activity_tells_about_cups(self):
        for name in ("Cup Distribution", "cup follow-up", "M.Ma.Masik Pali Game", "MHM Board Game", "cup_distribution", "MHM1", "M.H.M. session", "मासिक पाळी"):
            self.assertFalse(columns.dynamic_column_may_leave("mobilisation", name, set()), name)
        self.assertTrue(columns.dynamic_column_may_leave("mobilisation", "Cupboard talk", set()))
        self.assertTrue(columns.dynamic_column_may_leave("mobilisation", "कपडे वाटप", set()))

    def test_check_titles_and_a_visits_own_words_never_leave(self):
        self.profile.columns += ["check_titles", "mon_issue"]
        self.assertEqual(self.allowed() & {"check_titles", "mon_issue"}, set())
        self.assertNotIn("mon_issue", [column["key"] for group in columns.page_groups() for column in group["columns"]])

    def test_a_key_in_two_groups_is_sent_once(self):
        self.profile.groups += ["mobilisation_summary"]
        keys = [column["data"] for column in columns.chosen_columns(self.profile, self.groups)]
        self.assertEqual(keys.count("activities"), 1)
        self.assertEqual(len(keys), len(set(keys)))

    def test_every_group_has_been_decided(self):
        decided = set(columns.OFFERED_GROUPS) | set(columns.NEVER_GROUPS) | {"house"}
        self.assertEqual({group["key"] for group in columns.fixed_groups()} - decided, set())

    def test_unknown_group_stays_out_even_when_ticked(self):
        self.profile.groups += ["new_group"]
        self.assertEqual(self.allowed([{"key": "new_group", "title": "New", "columns": [{"data": "status", "title": "S"}]}]), set())

    def test_personal_keys_exist_in_the_mastersheet_columns(self):
        self.assertEqual(set(columns.PERSONAL_KEYS) - {column["data"] for column in household_columns()}, set())

    def test_an_activity_cannot_borrow_the_key_of_another_column(self):
        """An activity's name is its column key, and the staff can name an activity anything."""
        names = ["name", "comment", "phone_number", "p1_amount", "x_id", "Menstrual hygiene talk", "Samitee meeting 1"]
        groups = sheet_groups(names, [], ["MHM visit", "Monitoring Form"])
        dynamic = [group for group in groups if group["key"] in columns.DYNAMIC_GROUPS]
        self.assertEqual(self.allowed(dynamic), {"Samitee meeting 1", "visit:Monitoring Form"})

    def test_a_damaged_profile_shares_nothing(self):
        self.profile.groups = "rhs"
        self.assertEqual(self.allowed(), set())


@override_settings(QGIS_ENABLED=True)
class GroupRouteTests(TestCase):
    def test_groups_of_my_profile(self):
        person = make_person("asha.gis", profile=False)
        profile = Profile.objects.create(name="Small", groups=["rhs", "mobilisation_summary", "mhm"], columns=[])
        profile.users.add(person)
        _, headers = signed_in(person)
        self.assertEqual(self.client.get("/qgis/api/groups/", **headers).json(), [
            {"key": "rhs", "title": "Registration (RHS)", "default": True},
            {"key": "mobilisation_summary", "title": "Mobilisation summary", "default": False}])
