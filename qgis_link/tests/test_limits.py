"""How often a laptop may ask, how much it may send, and which plugin version gets an answer."""

import os
import tempfile
from unittest import mock

from django.conf import settings
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from qgis_link import api_urls
from qgis_link.api import BODY_AT_MOST
from qgis_link.models import PluginRelease, ProblemReport
from qgis_link.tests.support import PASSWORD, fingerprint_of, make_person, signed_in

CITIES, PING, SIGN_IN = "/qgis/api/cities/", "/qgis/api/ping/", "/qgis/api/sign-in/"
REPORTS, PLUGIN = "/qgis/api/reports/", "/qgis/api/plugin/"


@override_settings(QGIS_ENABLED=True)
class LimitCase(TestCase):
    def setUp(self):
        caches["qgis"].clear()
        self.city = make_city("Thane")
        self.asha = make_person("asha.gis")
        self.sign_in, self.headers = signed_in(self.asha)

    def ask(self, address=CITIES, **headers):
        return self.client.get(address, **dict(self.headers, **headers))

    def release(self, version, min_version="", stage="everyone"):
        return PluginRelease.objects.create(version=version, min_version=min_version, stage=stage, file="a.zip",
                                            sha256="0" * 64, size=1, created_on=timezone.now())

    def sign_in_answer(self):
        return self.client.post(SIGN_IN, {"username": "asha.gis", "password": PASSWORD, "laptop": fingerprint_of("GIS-PC-1"),
                                          "laptop_name": "GIS-PC-1", "plugin_version": "1.0.0"},
                                content_type="application/json")


@override_settings(QGIS_REQUESTS_PER_MINUTE=3)
class RequestLimitTests(LimitCase):
    def test_over_the_limit_is_429_too_many(self):
        self.assertEqual([self.ask().status_code for _ in range(3)], [200] * 3)
        response = self.ask()
        self.assertEqual(response.status_code, 429)
        answer = response.json()
        self.assertEqual((set(answer), answer["error"]), ({"error", "retry_after"}, "too_many"))
        self.assertTrue(1 <= answer["retry_after"] <= 60, answer)

    def test_every_route_counts_together(self):
        for address in (CITIES, "/qgis/api/groups/", PLUGIN):
            self.assertEqual(self.ask(address).status_code, 200)
        self.assertEqual(self.ask(REPORTS).json()["error"], "too_many")

    def test_each_laptop_has_its_own_limit(self):
        _, other = signed_in(self.asha, "GIS-PC-2")
        for _ in range(4):
            self.ask()
        self.assertEqual(self.client.get(CITIES, **other).status_code, 200)

    def test_the_limit_ends_after_a_minute(self):
        for _ in range(4):
            response = self.ask()
        self.assertEqual(response.status_code, 429)
        with mock.patch("rest_framework.throttling.SimpleRateThrottle.timer", side_effect=lambda: timezone.now().timestamp() + 61):
            self.assertEqual(self.ask().status_code, 200)

    def test_a_wrong_key_is_not_told_about_the_limit(self):
        for _ in range(5):
            self.assertEqual(self.client.get(CITIES, HTTP_AUTHORIZATION="Token wrong").json(), {"error": "signed_out"})


class BrokenCacheTests(LimitCase):
    """The cache's folder is a file, as when the disk or its rights are wrong."""

    def setUp(self):
        super().setUp()
        handle, path = tempfile.mkstemp()
        os.close(handle)
        self.addCleanup(os.remove, path)
        broken = {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache", "LOCATION": path}
        setting = override_settings(CACHES=dict(settings.CACHES, qgis=broken), QGIS_REQUESTS_PER_MINUTE=2)
        setting.enable()
        self.addCleanup(setting.disable)

    def test_a_cache_error_lets_the_request_through_and_is_logged(self):
        with self.assertRaises(OSError):
            caches["qgis"].set("a", 1)
        with self.assertLogs("qgis_link.api", "ERROR") as log:
            self.assertEqual([self.ask().status_code for _ in range(4)], [200] * 4)
        self.assertEqual(len(log.output), 4)
        self.assertNotIn("asha", "".join(log.output))

    def test_a_cache_error_does_not_stop_a_sign_in(self):
        self.assertEqual(self.sign_in_answer().status_code, 200)

    def test_a_cache_error_does_not_stop_the_slum_list(self):
        make_slum(self.city)
        self.assertEqual(self.ask("/qgis/api/cities/{}/slums/".format(self.city.pk)).status_code, 200)


class BodySizeTests(LimitCase):
    def post_routes(self):
        for route in api_urls.urlpatterns:
            if hasattr(route.callback.cls, "post"):
                yield reverse("qgis:" + route.name, kwargs={name: "1" for name in route.pattern.regex.groupindex})

    def test_a_too_big_body_is_refused_on_every_post_route(self):
        addresses = list(self.post_routes())
        self.assertGreaterEqual(len(addresses), 7)
        self.assertIn(SIGN_IN, addresses)
        body = '{"note": "' + "x" * BODY_AT_MOST + '"}'
        for address in addresses:
            response = self.client.post(address, body, content_type="application/json", **self.headers)
            self.assertEqual((response.status_code, response.json()), (413, {"error": "too_big"}), address)

    def test_the_size_is_known_before_the_body_is_read(self):
        with mock.patch("qgis_link.api.PlainJSONParser.parse", side_effect=AssertionError("the body was read")):
            response = self.client.post(SIGN_IN, "{}", content_type="application/json", CONTENT_LENGTH=str(BODY_AT_MOST + 1))
        self.assertEqual((response.status_code, response.json()), (413, {"error": "too_big"}))

    def test_the_largest_allowed_body_is_read(self):
        start, end = '{"slum_id": 1, "kind": "other", "note": "', '"}'
        body = start + "x" * (BODY_AT_MOST - len(start) - len(end)) + end
        self.assertEqual(len(body), BODY_AT_MOST)
        response = self.client.post(REPORTS, body, content_type="application/json", **self.headers)
        self.assertEqual((response.status_code, response.json()), (400, {"error": "bad_request"}))
        self.assertFalse(ProblemReport.objects.exists())

    def test_a_size_that_is_no_number_is_a_bad_request(self):
        for length in ("-1", "abc", "1e9"):
            response = self.client.post(SIGN_IN, "{}", content_type="application/json", CONTENT_LENGTH=length)
            self.assertEqual((response.status_code, response.json()), (400, {"error": "bad_request"}), length)


class VersionTests(LimitCase):
    def test_old_plugin_is_told_to_update(self):
        self.release("1.2.0", "1.1.0")
        for version in ("1.0.0", "0.9.9", "", "abc", "1.1", "1.1.0-beta"):
            response = self.ask(HTTP_X_SHELTER_PLUGIN=version)
            self.assertEqual((response.status_code, response.json()),
                             (426, {"error": "update_plugin", "min_plugin": "1.1.0"}), version)
        for version in ("1.1.0", "1.2.0", "1.10.0", "2.0.0"):
            self.assertEqual(self.ask(HTTP_X_SHELTER_PLUGIN=version).status_code, 200, version)

    def test_no_release_means_no_check(self):
        for version in ("0.0.1", "", "abc"):
            self.assertEqual(self.ask(HTTP_X_SHELTER_PLUGIN=version).status_code, 200, version)
        self.release("1.2.0")
        self.assertEqual(self.ask(HTTP_X_SHELTER_PLUGIN="0.0.1").status_code, 200)

    def test_pilot_and_withdrawn_releases_force_nobody(self):
        self.release("1.2.0", "1.2.0", "pilot")
        self.release("1.3.0", "1.3.0", "withdrawn")
        self.assertEqual(self.ask().status_code, 200)
        self.assertEqual(self.client.get(PING).json()["min_plugin"], "")

    def test_the_highest_minimum_counts(self):
        self.release("1.10.0", "1.10.0")
        self.release("1.9.0", "1.9.0")
        self.assertEqual(self.client.get(PING).json()["min_plugin"], "1.10.0")
        self.assertEqual(self.ask(HTTP_X_SHELTER_PLUGIN="1.9.0").json()["min_plugin"], "1.10.0")

    def test_a_wrong_key_comes_before_the_version(self):
        self.release("1.2.0", "1.2.0")
        self.assertEqual(self.client.get(CITIES, HTTP_X_SHELTER_PLUGIN="1.0.0").status_code, 401)
