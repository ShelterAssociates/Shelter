"""Signing in and out with the plugin. The accounts and passwords here are made up."""

import io
import logging
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from avni.tests.support import make_city
from qgis_link.models import Activity, Laptop, PluginRelease, SignIn
from qgis_link.tests.support import PASSWORD, fingerprint_of, headers_for, make_person, only_own_tables, signed_in
from shelter.auth_throttle import USER_LIMIT

SIGN_IN, SIGN_OUT, CITIES = "/qgis/api/sign-in/", "/qgis/api/sign-out/", "/qgis/api/cities/"
WRONG = "not-the-pass-word"
LOCMEM = "django.core.cache.backends.locmem.LocMemCache"
COUNTING = dict(settings.CACHES, auth_throttle={"BACKEND": LOCMEM, "LOCATION": "qgis-throttle-tests"})


@contextmanager
def everything_logged():
    """What every logger of the app writes. Many do not pass their lines on, so each one gets the handler."""
    log = io.StringIO()
    handler = logging.StreamHandler(log)
    loggers = [logging.getLogger()] + [logging.getLogger(name) for name in list(logging.root.manager.loggerDict)]
    for logger in loggers:
        logger.addHandler(handler)
    try:
        yield log
    finally:
        for logger in loggers:
            logger.removeHandler(handler)


@override_settings(QGIS_ENABLED=True)
class SignInCase(TestCase):
    """asha.gis of Thane, whose laptop GIS-PC-1 is approved."""

    def setUp(self):
        caches["qgis"].clear()
        self.city = make_city("Thane")
        make_city("Pune")
        self.asha = make_person("asha.gis", first_name="Asha")
        self.first, self.headers = signed_in(self.asha)

    def sign_in(self, username="asha.gis", password=PASSWORD, **fields):
        body = dict({"username": username, "password": password, "laptop": fingerprint_of("GIS-PC-1"),
                     "laptop_name": "GIS-PC-1", "plugin_version": "1.0.0"}, **fields)
        return self.client.post(SIGN_IN, body, content_type="application/json")

    def assert_answer(self, response, status, kind):
        self.assertEqual((response.status_code, response.json()), (status, {"error": kind}))

    def refusals(self):
        return list(Activity.objects.filter(kind="refused").order_by("pk").values_list("username", "detail"))


class SignInTests(SignInCase):
    def test_good_sign_in_returns_token_and_cities(self):
        with only_own_tables():
            response = self.sign_in()
        self.assertEqual(response.status_code, 200, response.content)
        answer = response.json()
        self.assertEqual(set(answer), {"token", "expires_on", "user", "cities"})
        self.assertEqual(answer["user"], {"username": "asha.gis", "name": "Asha"})
        self.assertEqual(answer["cities"], [{"id": self.city.pk, "name": "Thane"}])
        days = parse_datetime(answer["expires_on"]) - timezone.now()
        self.assertLess(abs(days - timedelta(days=settings.QGIS_SIGN_IN_DAYS)), timedelta(minutes=1))
        self.assertTrue(answer["expires_on"].endswith("+05:30"))
        self.assertEqual(self.client.get(CITIES, **headers_for(answer["token"])).status_code, 200)
        self.assertEqual(Activity.objects.filter(kind="sign_in", user=self.asha).count(), 1)

    def test_no_session_cookie_is_set(self):
        response = self.sign_in()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("sessionid", response.cookies)
        self.assertNotIn("sessionid", self.client.cookies)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_password_and_token_are_masked_in_the_request_log(self):
        with everything_logged() as log:
            token = self.sign_in().json()["token"]
            self.assertEqual(self.client.get(CITIES, **headers_for(token)).status_code, 200)
            self.sign_in(password=WRONG)
            self.client.post(SIGN_IN, {"username": "asha.gis", "password": PASSWORD, "token": token})
        written = log.getvalue()
        self.assertIn("REQUEST: method=POST path=" + SIGN_IN, written)
        for secret in (PASSWORD, WRONG, token):
            self.assertNotIn(secret, written)

    def test_a_form_body_is_refused(self):
        self.assert_answer(self.client.post(SIGN_IN, {"username": "asha.gis", "password": PASSWORD}), 400, "bad_request")

    def test_wrong_password_says_nothing_more(self):
        make_person("GIS")
        make_person("no.profile", profile=False)
        make_person("left.us", is_active=False)
        for name in ("asha.gis", "nobody", "GIS", "no.profile", "left.us"):
            self.assert_answer(self.sign_in(name, WRONG), 401, "wrong_password")
        self.assertEqual([name for name, _ in self.refusals()], ["asha.gis", "unknown name", "GIS", "no.profile", "left.us"])
        self.assertFalse(Activity.objects.filter(detail__contains="nobody").exists())

    def test_someone_who_left_cannot_sign_in(self):
        self.asha.is_active = False
        self.asha.save()
        self.assert_answer(self.sign_in(), 401, "wrong_password")

    def test_no_profile_is_said_after_the_right_password(self):
        make_person("no.profile", profile=False)
        self.assert_answer(self.sign_in("no.profile"), 403, "no_profile")
        self.assertFalse(Laptop.objects.filter(user__username="no.profile").exists())

    def test_shared_login_is_refused_and_still_opens_the_website(self):
        shared = make_person("GIS", is_staff=True)
        self.assert_answer(self.sign_in("GIS"), 403, "shared_login")
        self.assertFalse(SignIn.objects.filter(user=shared).exists())
        response = self.client.post("/accounts/login/", {"username": "GIS", "password": PASSWORD})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session["_auth_user_id"], str(shared.pk))

    def test_short_password_is_refused(self):
        short = "Sh0rt-pass!"
        self.assertEqual(len(short), settings.QGIS_MIN_PASSWORD - 1)
        make_person("ravi.gis", password=short)
        self.assert_answer(self.sign_in("ravi.gis", short), 403, "weak_password")
        make_person("lata.gis", password=short + "x")
        self.assert_answer(self.sign_in("lata.gis", short + "x"), 403, "laptop_waiting")

    def test_old_plugin_may_sign_in_but_gets_only_its_update(self):
        PluginRelease.objects.create(version="2.0.0", min_version="1.1.0", file="a.zip", sha256="0" * 64, size=1,
                                     stage="everyone", created_on=timezone.now())
        self.assert_answer(self.sign_in(password=WRONG), 401, "wrong_password")
        response = self.sign_in()
        self.assertEqual(response.status_code, 200)
        headers = headers_for(response.json()["token"])
        refused = self.client.get(CITIES, **headers)
        self.assertEqual((refused.status_code, refused.json()), (426, {"error": "update_plugin", "min_plugin": "1.1.0"}))
        self.assertEqual(self.client.get("/qgis/api/plugin/", **headers).json()["version"], "2.0.0")

    def test_unreadable_bodies_are_bad_requests(self):
        for fields in ({"username": None}, {"username": ["asha.gis"]}, {"username": " "}, {"username": "a\x00b"},
                       {"username": "x" * 151}, {"password": ""}, {"password": 12}, {"password": "x" * 1001}, {"laptop": ""},
                       {"laptop": "two words"}, {"laptop": "x" * 201}, {"laptop_name": 5}, {"plugin_version": None}):
            self.assert_answer(self.sign_in(**fields), 400, "bad_request")
        for body in ("", "{", "[]", "null", "[" * 5000, '{"username": "\\ud800"}'):
            self.assert_answer(self.client.post(SIGN_IN, body, content_type="application/json"), 400, "bad_request")

    def test_the_name_may_be_typed_with_spaces_around_it(self):
        self.assertEqual(self.sign_in("  asha.gis ").status_code, 200)

    def test_get_is_no_sign_in(self):
        self.assertEqual(self.client.get(SIGN_IN).status_code, 405)


class ChangedPasswordTests(SignInCase):
    """A password that leaked is changed, and the key made with it stops at once."""

    def change(self, new):
        self.asha.set_password(new)
        self.asha.save()

    def test_changed_password_signs_out_until_a_new_sign_in(self):
        self.assertEqual(self.client.get(CITIES, **self.headers).status_code, 200)
        self.change("An0ther-pass-word!")
        for _ in range(3):
            self.assert_answer(self.client.get(CITIES, **self.headers), 401, "signed_out")
        self.assertEqual(self.refusals(), [("asha.gis", {"why": "password_changed"})])
        self.assert_answer(self.sign_in(), 401, "wrong_password")
        response = self.sign_in(password="An0ther-pass-word!")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(CITIES, **headers_for(response.json()["token"])).status_code, 200)
        self.assert_answer(self.client.get(CITIES, **self.headers), 401, "signed_out")

    def test_the_old_password_again_does_not_wake_the_key(self):
        self.change("An0ther-pass-word!")
        self.client.get(CITIES, **self.headers)
        self.change(PASSWORD)
        self.assert_answer(self.client.get(CITIES, **self.headers), 401, "signed_out")

    def test_other_changes_of_the_account_keep_the_key(self):
        self.asha.first_name = "Asha K"
        self.asha.save()
        self.assertEqual(self.client.get(CITIES, **self.headers).status_code, 200)


class SignOutTests(SignInCase):
    def test_sign_out_ends_the_key(self):
        with only_own_tables():
            response = self.client.post(SIGN_OUT, **self.headers)
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.first.refresh_from_db()
        self.assertEqual(self.first.ended_by, self.asha)
        self.assertEqual(Activity.objects.filter(kind="sign_out", user=self.asha).count(), 1)
        self.assert_answer(self.client.get(CITIES, **self.headers), 401, "ended")

    def test_sign_out_ends_only_this_laptop(self):
        _, other = signed_in(self.asha, "GIS-PC-2")
        self.client.post(SIGN_OUT, **self.headers)
        self.assertEqual(self.client.get(CITIES, **other).status_code, 200)

    def test_sign_out_works_with_an_old_plugin(self):
        PluginRelease.objects.create(version="2.0.0", min_version="2.0.0", file="a.zip", sha256="0" * 64, size=1,
                                     stage="everyone", created_on=timezone.now())
        self.assertEqual(self.client.get(CITIES, **self.headers).status_code, 426)
        self.assertEqual(self.client.post(SIGN_OUT, **self.headers).status_code, 204)
        self.first.refresh_from_db()
        self.assertIsNotNone(self.first.ended_on)

    def test_sign_out_needs_post(self):
        self.assertEqual(self.client.get(SIGN_OUT, **self.headers).status_code, 405)
        self.assertEqual(self.client.get(CITIES, **self.headers).status_code, 200)


@override_settings(CACHES=COUNTING)
class LockTests(SignInCase):
    """The website's own counters, which the test settings switch off."""

    def setUp(self):
        super().setUp()
        caches["auth_throttle"].clear()

    def fail(self, times, username="asha.gis"):
        for _ in range(times):
            self.assert_answer(self.sign_in(username, WRONG), 401, "wrong_password")

    def test_five_wrong_tries_lock(self):
        self.assertEqual(USER_LIMIT, 5)
        self.fail(USER_LIMIT)
        self.assert_answer(self.sign_in(password=WRONG), 429, "locked")
        self.assert_answer(self.sign_in(), 429, "locked")
        self.assertEqual([detail["why"] for _, detail in self.refusals()], ["wrong_password"] * USER_LIMIT + ["locked"])

    def test_an_unknown_name_locks_in_the_same_way(self):
        self.fail(USER_LIMIT, "nobody")
        self.assert_answer(self.sign_in("nobody", WRONG), 429, "locked")

    def test_capitals_and_spaces_give_no_extra_tries(self):
        for name in ("asha.gis", "ASHA.GIS", " asha.gis", "Asha.Gis ", "asha.giS"):
            self.assert_answer(self.sign_in(name, WRONG), 401, "wrong_password")
        self.assert_answer(self.sign_in(), 429, "locked")

    def test_good_sign_in_clears_the_count(self):
        for _ in range(2):
            self.fail(USER_LIMIT - 1)
            self.assertEqual(self.sign_in().status_code, 200)

    def test_the_lock_is_the_same_on_the_website_and_in_the_plugin(self):
        self.fail(USER_LIMIT)
        response = self.client.post("/accounts/login/", {"username": "asha.gis", "password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_lock_leaves_signed_in_laptops_alone(self):
        self.fail(USER_LIMIT)
        self.assertEqual(self.client.get(CITIES, **self.headers).status_code, 200)
