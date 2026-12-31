from datetime import timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from qgis_link import changes, keys
from qgis_link.models import ChangeAccess, DayLift, Download, Laptop, PluginRelease, SignIn
from qgis_link.tests.support import make_person, make_profile, signed_in
from qgis_link.tests.test_control_access import PageCase


class PeopleCase(PageCase):
    def setUp(self):
        super().setUp()
        self.profile = make_profile(name="GIS standard")
        self.asha = make_person("asha.gis", profile=self.profile, first_name="Asha")

    def post(self, name, *args, **data):
        user = data.pop("user_", self.manager)
        return self.as_(user).post(reverse("qgis:" + name, args=args), data, follow=True)

    def waiting(self, name="GIS-PC-2"):
        return Laptop.objects.create(user=self.asha, machine_digest=name, name=name, asked_on=timezone.now(), asked_from="10.0.0.7")


class ProfileTests(PeopleCase):
    def test_giving_and_taking_a_profile(self):
        ravi = make_person("ravi.gis", profile=False)
        self.post("person_profile", user=ravi.pk, profile=self.profile.pk)
        self.assertEqual(list(ravi.qgis_profiles.all()), [self.profile])
        self.assertContains(self.post("person_profile", user=ravi.pk, profile=""), "Take the profile away from")
        self.assertEqual(ravi.qgis_profiles.count(), 1)
        self.post("person_profile", user=ravi.pk, profile="", confirmed="1")
        self.assertEqual(ravi.qgis_profiles.count(), 0)

    def test_a_new_profile_replaces_the_old_one(self):
        other = make_profile(name="Other")
        self.post("person_profile", user=self.asha.pk, profile=other.pk)
        self.assertEqual(list(self.asha.qgis_profiles.all()), [other])

    def test_shared_login_cannot_get_a_profile(self):
        shared = make_person("GIS", profile=False)
        self.assertNotIn("GIS", [person["username"] for person in self.tab(self.manager, "people").context["without"]])
        self.assertContains(self.post("person_profile", user=shared.pk, profile=self.profile.pk), "A shared login cannot use the plugin")
        self.assertFalse(shared.qgis_profiles.exists())

    def test_profile_with_personal_details_is_given_by_a_superuser_only(self):
        special = make_profile(name="Special", personal=["phone_number"])
        self.post("person_profile", user=self.asha.pk, profile=special.pk)
        self.assertEqual(list(self.asha.qgis_profiles.all()), [self.profile])
        self.post("person_profile", user=self.asha.pk, profile=special.pk, user_=self.root)
        self.assertEqual(list(self.asha.qgis_profiles.all()), [special])


class LaptopTests(PeopleCase):
    def test_sign_out_laptop_ends_only_that_key(self):
        first, second = signed_in(self.asha)[0], signed_in(self.asha, "GIS-PC-2")[0]
        self.post("sign_in_end", first.pk)
        self.assertIsNotNone(SignIn.objects.get(pk=first.pk).ended_on)
        self.assertIsNone(SignIn.objects.get(pk=second.pk).ended_on)

    def test_approve_refuse_and_lift_need_post_and_manage(self):
        laptop, sign_in = self.waiting(), signed_in(self.asha)[0]
        for name, pk in (("laptop_decide", laptop.pk), ("limit_lift", self.asha.pk), ("laptops_end", self.asha.pk),
                         ("access_save", self.asha.pk), ("sign_in_end", sign_in.pk)):
            self.assert_only_by_post_and_manage(reverse("qgis:" + name, args=[pk]), {"act": "approve", "confirmed": "1"})
        self.assert_only_by_post_and_manage(reverse("qgis:person_profile"), {"user": self.asha.pk})
        laptop.refresh_from_db()
        self.assertEqual(laptop.state, "waiting")
        self.assertFalse(DayLift.objects.exists() or ChangeAccess.objects.exists())

    def test_approve_switches_the_other_laptop_off(self):
        signed_in(self.asha)
        laptop = self.waiting()
        page = self.tab(self.manager, "people")
        self.assertContains(page, "Approve and keep the other laptop")
        self.assertContains(page, "10.0.0.7")
        self.post("laptop_decide", laptop.pk, act="approve")
        self.assertEqual(dict(Laptop.objects.values_list("name", "state")), {"GIS-PC-1": "ended", "GIS-PC-2": "approved"})

    def test_approve_and_keep_the_other_laptop(self):
        signed_in(self.asha)
        self.post("laptop_decide", self.waiting().pk, act="approve_keep")
        self.assertEqual(set(Laptop.objects.values_list("state", flat=True)), {"approved"})

    def test_refuse_and_end_all_ask_first(self):
        laptop, sign_in = self.waiting(), signed_in(self.asha)[0]
        self.assertContains(self.post("laptop_decide", laptop.pk, act="refuse"), "Refuse this laptop")
        self.assertContains(self.post("laptops_end", self.asha.pk), "End all laptops of Asha?")
        laptop.refresh_from_db()
        self.assertEqual((laptop.state, SignIn.objects.get(pk=sign_in.pk).ended_on), ("waiting", None))
        self.post("laptop_decide", laptop.pk, act="refuse", confirmed="1")
        self.post("laptops_end", self.asha.pk, confirmed="1")
        laptop.refresh_from_db()
        self.assertEqual(laptop.state, "refused")
        self.assertIsNotNone(SignIn.objects.get(pk=sign_in.pk).ended_on)

    def test_unknown_act_changes_nothing(self):
        laptop = self.waiting()
        self.post("laptop_decide", laptop.pk, act="everything")
        laptop.refresh_from_db()
        self.assertEqual(laptop.state, "waiting")

    def test_lift_today(self):
        self.assertContains(self.post("limit_lift", self.asha.pk), "limit lifted today")
        self.assertTrue(DayLift.objects.filter(user=self.asha, day=timezone.localdate(), lifted_by=self.manager).exists())

    def test_laptop_behind_the_newest_release_is_marked(self):
        signed_in(self.asha)
        PluginRelease.objects.create(version="1.10.0", stage="everyone", size=1, sha256="0" * 64, created_on=timezone.now())
        self.assertContains(self.tab(self.manager, "people"), "behind 1.10.0")

    def test_laptop_name_is_escaped(self):
        self.waiting("<i>pc</i>")
        self.assertContains(self.tab(self.manager, "people"), "&lt;i&gt;pc&lt;/i&gt;")

    def test_no_key_or_fingerprint_on_the_page(self):
        sign_in = signed_in(self.asha)[0]
        page = self.tab(self.manager, "people")
        self.assertNotContains(page, sign_in.key_digest)
        self.assertNotContains(page, sign_in.laptop.machine_digest)

    def test_query_count_does_not_grow_with_people(self):
        client = self.as_(self.manager)
        address = reverse("qgis:tab", args=["people"])
        client.get(address)
        before = self.queries_of(client, address)
        for number in range(5):
            signed_in(make_person("member{}".format(number), profile=self.profile))
        self.assertLessEqual(self.queries_of(client, address), before + 1)

    def queries_of(self, client, address):
        with CaptureQueriesContext(connection) as found:
            client.get(address)
        return len(found)


class SwitchTests(PeopleCase):
    def test_everyone_is_read_only_at_the_start(self):
        page = self.tab(self.manager, "people")
        self.assertContains(page, "Allow changes for 1 day")
        self.assertContains(page, 'aria-checked="false"')
        self.assertNotContains(page, 'aria-checked="true"')

    def test_switch_on_shows_its_end_time_and_ends_now(self):
        response = self.post("access_save", self.asha.pk, act="on")
        given = changes.access_of(self.asha, timezone.now())
        self.assertAlmostEqual(given.ends_on, timezone.now() + timedelta(hours=24), delta=timedelta(minutes=1))
        self.assertContains(response, 'aria-checked="true"')
        self.assertContains(response, "On until")
        self.post("access_save", self.asha.pk, act="off")
        self.assertIsNone(changes.access_of(self.asha, timezone.now()))

    def test_the_page_says_why_there_is_no_switch(self):
        make_person("houses.only", profile=self.profile, mastersheet=False)
        make_person("left.us", profile=self.profile, is_active=False)
        page = self.tab(self.manager, "people")
        self.assertContains(page, "It has no household data to change.", count=1)
        self.assertContains(page, "The account is switched off.", count=1)
        self.assertNotContains(page, "A profile is needed first.")
        self.assertContains(page, 'role="switch"', count=1)

    def test_no_switch_for_someone_without_household_data(self):
        person = make_person("houses.only", profile=self.profile, mastersheet=False)
        self.assertContains(self.post("access_save", person.pk, act="on"), "nothing to change")
        self.assertEqual(ChangeAccess.objects.count(), 0)

    def test_only_a_person_with_a_profile_gets_it(self):
        ravi = make_person("ravi.gis", profile=False)
        self.post("access_save", ravi.pk, act="on")
        self.assertFalse(ChangeAccess.objects.exists())


class DownloadTests(PeopleCase):
    def setUp(self):
        super().setUp()
        self.sign_in, _ = signed_in(self.asha)
        now = timezone.now()
        for number, (slum, personal) in enumerate(((self.slum, False), (self.other_slum, True), (self.slum, False))):
            Download.objects.create(sign_in=self.sign_in, slum=slum, slum_name=slum.name, kind="data", groups=["rhs"], rows=10 + number,
                                    has_personal=personal, created_on=now - timedelta(hours=number))

    def rows(self, **query):
        return [line["row"].rows for line in self.tab(self.manager, "downloads", **query).context["lines"]]

    def test_downloads_are_listed_newest_first(self):
        self.assertEqual(self.rows(), [10, 11, 12])

    def test_filter_personal(self):
        self.assertEqual(self.rows(personal="1"), [11])

    def test_filter_city_and_person(self):
        self.assertEqual(self.rows(city=self.city.pk), [10, 12])
        self.assertEqual(self.rows(person=self.reviewer.pk), [])

    def test_filter_days(self):
        Download.objects.filter(rows=12).update(created_on=timezone.now() - timedelta(days=9))
        today, old = timezone.localdate(), timezone.localdate() - timedelta(days=9)
        self.assertEqual(self.rows(end=old.isoformat()), [12])
        self.assertEqual(self.rows(start=today.isoformat(), end=old.isoformat()), [10, 11, 12])
        self.assertEqual(self.rows(start="0001-01-01"), [10, 11, 12])

    def test_ended_key_keeps_its_downloads(self):
        keys.end(self.sign_in, self.manager, timezone.now())
        self.assertEqual(len(self.rows()), 3)
