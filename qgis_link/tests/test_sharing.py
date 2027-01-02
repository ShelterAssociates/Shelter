from django.urls import reverse

from qgis_link import columns
from qgis_link.models import Activity, CheckSetting, Profile
from qgis_link.tests.support import make_profile
from qgis_link.tests.test_control_access import PageCase


class SharingTests(PageCase):
    def setUp(self):
        super().setUp()
        self.group = next(group for group in columns.page_groups() if group["columns"])
        self.key = self.group["columns"][0]["key"]
        self.personal = columns.PERSONAL_KEYS[0]

    def sent(self, **changes):
        return dict({"name": "GIS standard", "groups": [self.group["key"]], "columns": [self.key]}, **changes)

    def save(self, user, profile=None, **changes):
        address = reverse("qgis:profile_save", args=[profile.pk]) if profile else reverse("qgis:profile_new")
        return self.as_(user).post(address, self.sent(**changes))

    def test_create_and_edit_profile(self):
        self.assertEqual(self.save(self.manager, may_get_latest="1", latest_gap_minutes="30").status_code, 302)
        profile = Profile.objects.get()
        self.assertEqual((profile.name, profile.groups, profile.columns, profile.personal),
                         ("GIS standard", [self.group["key"]], [self.key], []))
        self.assertEqual((profile.may_get_latest, profile.latest_gap_minutes, profile.latest_daily_limit), (True, 30, 5))
        self.assertFalse(profile.may_make_maps)
        self.save(self.manager, profile, name="GIS field", columns=[])
        profile.refresh_from_db()
        self.assertEqual((profile.name, profile.columns), ("GIS field", []))
        self.assertEqual(Activity.objects.filter(kind="sharing").count(), 2)

    def test_making_maps_is_switched_on_and_off(self):
        self.save(self.manager, may_make_maps="1")
        profile = Profile.objects.get()
        self.assertTrue(profile.may_make_maps)
        self.assertContains(self.tab(self.manager, "sharing", profile=profile.pk), 'name="may_make_maps" value="1" checked')
        self.save(self.manager, profile)
        profile.refresh_from_db()
        self.assertFalse(profile.may_make_maps)

    def test_one_press_in_the_list_switches_map_making(self):
        profile = make_profile()
        address = reverse("qgis:profile_maps", args=[profile.pk])
        self.assertContains(self.tab(self.manager, "sharing"), 'role="switch" aria-checked="false" name="on" value="1"')
        for on, shown in (("1", 'aria-checked="true" name="on" value="0"'), ("0", 'aria-checked="false" name="on" value="1"')):
            self.assertEqual(self.as_(self.manager).post(address, {"on": on}).status_code, 302)
            profile.refresh_from_db()
            self.assertIs(profile.may_make_maps, on == "1")
            self.assertContains(self.tab(self.manager, "sharing"), shown)
        self.assertEqual([line.detail["act"] for line in Activity.objects.filter(kind="sharing").order_by("pk")], ["maps on", "maps off"])
        self.assertEqual(self.as_(self.viewer).post(address, {"on": "1"}).status_code, 403)
        Profile.objects.update(personal=[self.personal])
        self.assertEqual(self.as_(self.manager).post(address, {"on": "1"}).status_code, 403)
        self.assertFalse(Profile.objects.get().may_make_maps)

    def test_the_admin_list_switches_map_making(self):
        profile, address = make_profile(), reverse("admin:qgis_link_profile_changelist")
        for action, on in (("maps_on", True), ("maps_off", False)):
            self.as_(self.root).post(address, {"action": action, "_selected_action": [profile.pk]})
            profile.refresh_from_db()
            self.assertIs(profile.may_make_maps, on)

    def test_non_superuser_cannot_tick_personal(self):
        response = self.save(self.manager, personal=[self.personal])
        self.assertContains(response, "Only an administrator", status_code=400)
        self.assertFalse(Profile.objects.exists())
        self.assertNotContains(self.tab(self.manager, "sharing", profile="new"), 'name="personal"')
        self.save(self.root, personal=[self.personal, "made_up"])
        self.assertEqual(Profile.objects.get().personal, [self.personal])

    def test_only_a_superuser_shares_cups(self):
        self.assertContains(self.save(self.manager, personal=["mhm_cup_given"]), "Only an administrator", status_code=400)
        self.assertNotContains(self.tab(self.manager, "sharing", profile="new"), "mhm_cup_given")
        self.assertContains(self.tab(self.root, "sharing", profile="new"), 'value="mhm_cup_given"')
        self.save(self.root, personal=["mhm_cup_given", "mhm_last_answers"], columns=["mhm_first_cup"])
        profile = Profile.objects.get()
        self.assertEqual((profile.personal, profile.columns), (["mhm_cup_given"], []))

    def test_non_superuser_cannot_change_a_profile_with_personal(self):
        profile = make_profile(name="Special", personal=[self.personal])
        self.assertEqual(self.save(self.manager, profile).status_code, 403)
        profile.refresh_from_db()
        self.assertEqual((profile.name, profile.personal), ("Special", [self.personal]))

    def test_never_keys_are_dropped_on_save(self):
        self.save(self.root, columns=[self.key, "p1_amount", "made_up", self.personal, columns.NEVER_KEYS[0]],
                  groups=[self.group["key"], "invoices", "mhm"])
        profile = Profile.objects.get()
        self.assertEqual((profile.groups, profile.columns), ([self.group["key"]], [self.key]))

    def test_columns_of_an_unticked_group_are_dropped(self):
        self.save(self.root, groups=[])
        self.assertEqual(Profile.objects.get().columns, [])

    def test_a_wrong_number_names_its_field(self):
        for wrong in ("0", "-4", "99999", "many", "1.5"):
            page = self.save(self.root, latest_gap_minutes=wrong, latest_daily_limit=wrong)
            self.assertEqual(page.context["editor"]["errors"], [
                "Minutes between two syncs: type a whole number from 1 to 1440.",
                "Most a person can ask in a day: type a whole number from 1 to 50."], wrong)
        self.assertEqual(self.save(self.root, name="x" * 81).context["editor"]["errors"], ["The name can have 80 letters at most."])

    def test_two_profiles_cannot_share_a_name(self):
        make_profile(name="gis STANDARD")
        self.assertContains(self.save(self.manager), "already a profile", status_code=400)
        self.assertEqual(Profile.objects.count(), 1)

    def test_profile_name_is_escaped_on_the_page(self):
        profile = make_profile(name="<b>bold</b>")
        response = self.tab(self.manager, "sharing", profile=profile.pk)
        self.assertContains(response, "&lt;b&gt;bold&lt;/b&gt;")
        self.assertNotContains(response, "<b>bold</b>")

    def test_get_does_not_change_anything(self):
        profile = make_profile(name="Kept")
        self.as_(self.manager).get(reverse("qgis:tab", args=["sharing"]), {"profile": profile.pk, "name": "Changed"})
        for address in (reverse("qgis:profile_new"), reverse("qgis:profile_save", args=[profile.pk]), reverse("qgis:profile_start"),
                        reverse("qgis:profile_delete", args=[profile.pk]), reverse("qgis:checks_save")):
            self.assert_only_by_post_and_manage(address, self.sent())
        self.assertEqual(list(Profile.objects.values_list("name", flat=True)), ["Kept"])

    def test_starting_profile_only_while_there_is_none(self):
        self.assertContains(self.tab(self.manager, "sharing"), "Make the suggested first profile")
        self.as_(self.manager).post(reverse("qgis:profile_start"))
        self.as_(self.manager).post(reverse("qgis:profile_start"))
        self.assertEqual(Profile.objects.get().personal, [])

    def test_delete_asks_first(self):
        address = reverse("qgis:profile_delete", args=[make_profile(name="Old").pk])
        self.assertContains(self.as_(self.manager).post(address), "Delete the profile Old?")
        self.assertTrue(Profile.objects.exists())
        self.as_(self.manager).post(address, {"confirmed": "1"})
        self.assertFalse(Profile.objects.exists())

    def test_checks_are_saved_and_unknown_ones_ignored(self):
        self.assertContains(self.tab(self.manager, "checks"), "House number used twice")
        self.as_(self.manager).post(reverse("qgis:checks_save"), {"show": ["open_report", "made_up"], "care": []})
        saved = {row.key: (row.show_to_gis, row.needs_care) for row in CheckSetting.objects.all()}
        self.assertEqual(saved["number_used_twice"], (False, False))
        self.assertNotIn("made_up", saved)
