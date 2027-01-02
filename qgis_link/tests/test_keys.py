"""Sign-in keys: how long they live, which refusal a laptop gets, and what a person may reach with one."""

from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from qgis_link import access, api_urls, keys
from qgis_link.answers import Refused
from qgis_link.api import KeyView
from qgis_link.models import Activity, Laptop, SignIn
from qgis_link.tests.support import headers_for, make_person, make_profile, only_own_tables, signed_in

CITIES = "/qgis/api/cities/"
OPEN_ROUTES = ("ping", "sign-in", "not_found")
DAY = timedelta(days=1)


def at(moment):
    """The server's clock stands at `moment`."""
    return mock.patch("django.utils.timezone.now", return_value=moment)


@override_settings(QGIS_ENABLED=True)
class KeyCase(TestCase):
    def setUp(self):
        self.city = make_city("Thane")
        self.asha = make_person("asha.gis")
        self.sign_in, self.headers = signed_in(self.asha)

    def ask(self, **headers):
        return self.client.get(CITIES, **dict(self.headers, **headers))

    def assert_refused(self, kind, response=None):
        response = response or self.ask()
        self.assertEqual((response.status_code, response.json()), (401, {"error": kind}))


class KeyTests(KeyCase):
    def test_plain_key_is_never_stored(self):
        sign_in, plain = keys.start(self.asha, self.sign_in.laptop, "1.0.0", timezone.now())
        self.assertGreaterEqual(len(plain), 40)
        row = SignIn.objects.filter(pk=sign_in.pk).values().get()
        self.assertEqual(row["key_digest"], keys.digest_of(plain))
        for name, value in row.items():
            self.assertNotIn(plain, str(value), name)
        for line in Activity.objects.values():
            self.assertNotIn(plain, str(line))
            self.assertNotIn(row["key_digest"], str(line))

    def test_every_key_is_new(self):
        self.assertEqual(len({keys.new_key()[0] for _ in range(50)}), 50)

    def test_live_key_authenticates_and_slides(self):
        with only_own_tables():
            self.assertEqual(self.ask().status_code, 200)
        self.sign_in.refresh_from_db()
        first = self.sign_in.expires_on
        later = self.sign_in.password_on + 3 * DAY
        with at(later):
            self.assertEqual(self.ask(HTTP_X_SHELTER_PLUGIN="1.2.0").status_code, 200)
        self.sign_in.refresh_from_db()
        self.assertEqual(self.sign_in.last_used_on, later)
        self.assertEqual(self.sign_in.expires_on, later + settings.QGIS_SIGN_IN_DAYS * DAY)
        self.assertGreater(self.sign_in.expires_on, first)
        self.assertEqual(self.sign_in.plugin_version, "1.2.0")

    def test_use_is_written_once_a_minute_at_most(self):
        start = self.sign_in.last_used_on
        with at(start + timedelta(seconds=59)):
            self.ask()
        self.sign_in.refresh_from_db()
        self.assertEqual(self.sign_in.last_used_on, start)
        with at(start + timedelta(seconds=60)):
            self.ask()
        self.sign_in.refresh_from_db()
        self.assertEqual(self.sign_in.last_used_on, start + timedelta(seconds=60))

    def test_expired_key_is_refused(self):
        with at(self.sign_in.expires_on):
            self.assert_refused("signed_out")
        with at(self.sign_in.expires_on - timedelta(seconds=1)):
            self.assertEqual(self.ask().status_code, 200)

    def test_ended_key_is_refused(self):
        keys.end(self.sign_in, self.asha, timezone.now())
        self.assert_refused("ended")
        with at(self.sign_in.expires_on + DAY):
            self.assert_refused("ended")

    def test_key_ends_30_days_after_the_password(self):
        start = self.sign_in.password_on
        for day in range(1, settings.QGIS_SIGN_IN_MAX_DAYS):
            with at(start + day * DAY):
                self.assertEqual(self.ask().status_code, 200, day)
        self.sign_in.refresh_from_db()
        self.assertEqual(self.sign_in.expires_on, start + settings.QGIS_SIGN_IN_MAX_DAYS * DAY)
        with at(start + settings.QGIS_SIGN_IN_MAX_DAYS * DAY):
            self.assert_refused("signed_out")

    def test_missing_and_unknown_keys_are_signed_out(self):
        for value in ("", "Token", "Token wrong", "Token two words", "Basic YXNoYTp4", "Token " + "x" * 5000, "Token \xe9"):
            self.assert_refused("signed_out", self.ask(HTTP_AUTHORIZATION=value))
        self.assert_refused("signed_out", self.client.get(CITIES))

    def test_website_login_is_no_key(self):
        self.client.force_login(self.asha)
        self.assert_refused("signed_out", self.client.get(CITIES))

    def test_new_key_on_a_laptop_lets_the_old_one_run_out(self):
        _, plain = keys.start(self.asha, self.sign_in.laptop, "1.0.0", timezone.now())
        self.assert_refused("signed_out")
        self.assertEqual(self.client.get(CITIES, **headers_for(plain)).status_code, 200)

    def test_no_key_for_a_laptop_that_is_not_approved(self):
        for state, why in (("waiting", "laptop_waiting"), ("ended", "laptop_waiting"), ("refused", "laptop_refused")):
            Laptop.objects.update(state=state)
            with self.assertRaises(Refused) as refusal:
                keys.start(self.asha, self.sign_in.laptop, "1.0.0", timezone.now())
            self.assertEqual((refusal.exception.status_code, refusal.exception.kind), (403, why))
        self.assertEqual(SignIn.objects.count(), 1)


class PersonTests(KeyCase):
    def test_profile_removed_means_signed_out(self):
        self.asha.qgis_profiles.get().users.remove(self.asha)
        self.assert_refused("no_profile")

    def test_deleted_profile_is_no_profile(self):
        self.asha.qgis_profiles.all().delete()
        self.assert_refused("no_profile")

    def test_switching_an_account_on_again_does_not_bring_its_key_back(self):
        for active in (False, True):
            self.asha.is_active = active
            self.asha.save()
        self.assertEqual(self.client.get("/qgis/api/cities/", **self.headers).json(), {"error": "ended"})

    def test_inactive_user_gets_ended(self):
        self.asha.is_active = False
        self.asha.save()
        self.assert_refused("ended")
        with at(self.sign_in.expires_on + DAY):
            self.assert_refused("ended")

    def test_shared_login_has_no_profile(self):
        shared = make_person("gis")
        self.assertEqual(shared.qgis_profiles.count(), 1)
        self.assertTrue(access.is_shared(shared))
        self.assertIsNone(access.profile_for(shared))
        _, headers = signed_in(shared, "GIS-PC-2")
        self.assert_refused("no_profile", self.client.get(CITIES, **headers))

    def test_first_of_two_profiles_counts(self):
        first = self.asha.qgis_profiles.get()
        make_profile(name="A second one").users.add(self.asha)
        self.assertEqual(access.profile_for(self.asha), first)


class SlumTests(KeyCase):
    def houses(self, slum_id):
        response = self.client.get("/qgis/api/slums/{}/houses/".format(slum_id), **self.headers)
        return response.status_code, response.json().get("error")

    def test_slum_for_other_city_is_refused(self):
        own, other = make_slum(self.city), make_slum(make_city("Pune"), "Janata Nagar", "JN1")
        self.assertEqual(access.slum_for(self.asha, own.pk), own)
        self.assertEqual(self.houses(own.pk), (200, None))
        self.assertEqual(self.houses(other.pk), (403, "not_allowed"))

    def test_slum_with_no_ward_is_not_found(self):
        slum = make_slum(self.city)
        type(slum).objects.filter(pk=slum.pk).update(electoral_ward=None)
        self.assertEqual(self.houses(slum.pk), (404, "not_found"))
        self.assertEqual(self.houses(999999), (404, "not_found"))


@override_settings(QGIS_ENABLED=True)
class RouteTests(TestCase):
    def test_every_api_route_needs_a_key(self):
        """Walks the list of routes, so a route added later is covered without a change here."""
        closed = [route for route in api_urls.urlpatterns if route.name not in OPEN_ROUTES]
        self.assertGreater(len(closed), 15)
        self.assertEqual(api_urls.urlpatterns[-1].name, "not_found")
        for route in closed:
            self.assertTrue(issubclass(route.callback.cls, KeyView), route.name)
            values = {name: "1.0.0" if name == "version" else "1" for name in route.pattern.regex.groupindex}
            address = reverse("qgis:" + route.name, kwargs=values)
            self.assertTrue(address.startswith("/qgis/api/"), address)
            for method in ("get", "post", "put", "patch", "delete", "options"):
                response = getattr(self.client, method)(address)
                self.assertEqual((response.status_code, response.json()), (401, {"error": "signed_out"}), (method, address))
            self.assertEqual(self.client.head(address).status_code, 401, address)

    def test_open_routes_are_the_three_known_ones(self):
        found = [route.name for route in api_urls.urlpatterns if not issubclass(route.callback.cls, KeyView)]
        self.assertEqual(sorted(found), sorted(OPEN_ROUTES))
