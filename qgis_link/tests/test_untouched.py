"""The QGIS routes sit beside the web app: switched off they are closed, and every old address answers as before."""

from django.test import TestCase, override_settings
from django.urls import resolve
from rest_framework.authtoken.views import obtain_auth_token

PING = "/qgis/api/ping/"
# The old router is mounted as url("api/", ...) with no ^, so it also matches the end of these addresses.
OLD_ROUTER_NAMES = ("/qgis/api/", "/qgis/api/city/", "/qgis/api/metadata/", "/qgis/api/nothing/here/")


def owner(address):
    return resolve(address).func.cls.__module__


class SwitchTests(TestCase):
    @override_settings(QGIS_ENABLED=False)
    def test_switch_off_closes_every_route(self):
        for address in (PING,) + OLD_ROUTER_NAMES:
            response = self.client.get(address)
            self.assertEqual(response.status_code, 503, address)
            self.assertEqual(response.json(), {"error": "disabled"}, address)

    @override_settings(QGIS_ENABLED=False)
    def test_switch_off_answers_before_the_key_is_read(self):
        response = self.client.get(PING, HTTP_AUTHORIZATION="Token not-a-key")
        self.assertEqual(response.status_code, 503)

    @override_settings(QGIS_ENABLED=True)
    def test_switch_on_ping(self):
        response = self.client.get(PING)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"min_plugin": "", "refresh_hours": 24, "keep_days": 2, "max_mb": 500,
                                           "offline_days": 7})


@override_settings(QGIS_ENABLED=True)
class AddressTests(TestCase):
    def test_qgis_address_is_not_taken_by_old_api(self):
        self.assertTrue(owner(PING).startswith("qgis_link"))
        for address in OLD_ROUTER_NAMES:
            self.assertTrue(owner(address).startswith("qgis_link"), address)
            response = self.client.get(address)
            self.assertEqual(response.status_code, 404, address)
            self.assertEqual(response.json(), {"error": "not_found"}, address)

    def test_old_routes_still_answer(self):
        self.assertIn(self.client.get("/api/city/").status_code, (401, 403))
        self.assertFalse(owner("/api/city/").startswith("qgis_link"))
        self.assertIs(resolve("/api-token-auth/").func, obtain_auth_token)
