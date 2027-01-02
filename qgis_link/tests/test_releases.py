"""Plugin files: who is offered which one, how it is fetched, and what an uploaded file must be."""

import gzip
import hashlib
import io
import os
import shutil
import stat
import tempfile
import zipfile

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from avni.tests.support import make_city
from qgis_link import releases
from qgis_link.models import Activity, PluginRelease, SignIn
from qgis_link.tests.support import make_person, only_own_tables, signed_in
from qgis_link.tests.test_release_page import METADATA, plugin_zip

PLUGIN, CITIES = "/qgis/api/plugin/", "/qgis/api/cities/"


def file_address(version):
    return "{}{}/file/".format(PLUGIN, version)


def zip_of(entries, name="plugin.zip"):
    """An upload with these (name or ZipInfo, text) entries."""
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        for entry, text in entries:
            archive.writestr(entry, text)
    return SimpleUploadedFile(name, content.getvalue(), content_type="application/zip")


def usual(metadata=None):
    return [("shelter_qgis/metadata.txt", METADATA.format("1.0.0") if metadata is None else metadata),
            ("shelter_qgis/__init__.py", "")]


@override_settings(QGIS_ENABLED=True)
class ReleaseCase(TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        setting = override_settings(QGIS_RELEASE_DIR=folder)
        setting.enable()
        self.addCleanup(setting.disable)
        self.folder = folder
        make_city("Thane")
        self.boss = make_person("boss", profile=False, is_superuser=True)
        self.asha, self.ravi = make_person("asha.gis"), make_person("ravi.gis")
        _, self.headers = signed_in(self.asha)
        _, self.ravis = signed_in(self.ravi, "GIS-PC-2")

    def release(self, version, stage="everyone", users=(), compulsory=False, message=""):
        release = releases.save(plugin_zip(version), message, self.boss, timezone.now())
        return releases.set_stage(release, stage, list(users), self.boss, timezone.now(), compulsory)

    def offer(self, headers=None):
        response = self.client.get(PLUGIN, **(headers or self.headers))
        self.assertEqual(response.status_code, 200)
        return response.json()


class OfferTests(ReleaseCase):
    def test_nothing_is_offered_at_the_start(self):
        self.assertEqual(self.offer(), {"version": "", "min_plugin": "", "message": "", "sha256": "", "size": 0, "withdrawn": []})
        self.assertEqual(self.client.get(file_address("1.0.0"), **self.headers).status_code, 404)

    def test_a_new_upload_is_offered_to_nobody(self):
        releases.save(plugin_zip(), "", self.boss, timezone.now())
        self.assertEqual(self.offer()["version"], "")

    def test_pilot_release_only_for_pilot_users(self):
        self.release("1.0.0")
        self.release("1.1.0", "pilot", [self.asha], compulsory=True)
        self.assertEqual((self.offer()["version"], self.offer()["min_plugin"]), ("1.1.0", "1.1.0"))
        self.assertEqual((self.offer(self.ravis)["version"], self.offer(self.ravis)["min_plugin"]), ("1.0.0", ""))
        self.assertEqual(self.client.get(file_address("1.1.0"), **self.headers).status_code, 200)
        self.assertEqual(self.client.get(file_address("1.1.0"), **self.ravis).status_code, 404)

    def test_withdrawn_release_is_never_offered(self):
        self.release("1.0.0")
        newer = self.release("1.1.0", "pilot", [self.asha])
        releases.set_stage(newer, "withdrawn", None, self.boss, timezone.now())
        self.assertTrue(newer.pilot_users.filter(pk=self.asha.pk).exists())
        self.assertEqual((self.offer()["version"], self.offer()["withdrawn"]), ("1.0.0", ["1.1.0"]))
        self.assertEqual(self.client.get(file_address("1.1.0"), **self.headers).status_code, 404)

    def test_newest_goes_by_number_not_by_text_or_day(self):
        for version in ("1.10.0", "1.9.0", "1.2.10"):
            self.release(version)
        self.assertEqual(self.offer()["version"], "1.10.0")
        self.assertEqual(self.client.get(file_address("1.9.0"), **self.headers).status_code, 404)

    def test_answer_holds_the_message(self):
        self.release("1.0.0", message="  Faster\n<b>downloads</b> ")
        self.assertEqual(self.offer()["message"], "Faster <b>downloads</b>")


class FileTests(ReleaseCase):
    def test_checksum_matches_the_file(self):
        self.release("1.0.0")
        offer = self.offer()
        with only_own_tables():
            response = self.client.get(file_address(offer["version"]), **self.headers)
        content = b"".join(response.streaming_content)
        self.assertEqual(hashlib.sha256(content).hexdigest(), offer["sha256"])
        self.assertEqual((len(content), int(response["Content-Length"])), (offer["size"], offer["size"]))
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("shelter_qgis-1.0.0.zip", response["Content-Disposition"])
        self.assertEqual(releases.inspect(SimpleUploadedFile("a.zip", content))["version"], "1.0.0")

    def test_checksum_is_the_same_when_the_browser_accepts_gzip(self):
        self.release("1.0.0")
        response = self.client.get(file_address("1.0.0"), HTTP_ACCEPT_ENCODING="gzip", **self.headers)
        content = b"".join(response.streaming_content)
        if response.get("Content-Encoding") == "gzip":
            self.assertNotIn("Content-Length", response)
            content = gzip.decompress(content)
        self.assertEqual(hashlib.sha256(content).hexdigest(), self.offer()["sha256"])

    def test_plugin_file_needs_a_key(self):
        self.release("1.0.0")
        for address in (PLUGIN, file_address("1.0.0")):
            for headers in ({}, {"HTTP_AUTHORIZATION": "Token wrong"}):
                response = self.client.get(address, **headers)
                self.assertEqual((response.status_code, response.json()), (401, {"error": "signed_out"}))
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(file_address("1.0.0")).status_code, 401)

    def test_no_media_address_reaches_the_file(self):
        release = self.release("1.0.0")
        self.assertTrue(os.path.exists(os.path.join(self.folder, "shelter_qgis-1.0.0.zip")))
        with self.assertRaises(ValueError):
            release.file.url
        for address in ("/media/shelter_qgis-1.0.0.zip", "/media/qgis_plugin_releases/shelter_qgis-1.0.0.zip"):
            self.assertNotEqual(self.client.get(address).status_code, 200, address)

    def test_old_plugin_can_still_fetch_the_update(self):
        self.release("2.0.0", compulsory=True)
        self.assertEqual(self.client.get(CITIES, **self.headers).status_code, 426)
        offer = self.offer()
        self.assertEqual((offer["version"], offer["min_plugin"]), ("2.0.0", "2.0.0"))
        self.assertEqual(self.client.get(file_address("2.0.0"), **self.headers).status_code, 200)

    def test_a_file_missing_on_the_server_is_not_found(self):
        self.release("1.0.0")
        os.remove(os.path.join(self.folder, "shelter_qgis-1.0.0.zip"))
        response = self.client.get(file_address("1.0.0"), **self.headers)
        self.assertEqual((response.status_code, response.json()), (404, {"error": "not_found"}))

    def test_other_paths_are_not_found(self):
        self.release("1.0.0")
        for version in ("..", "1.0", "01.0.0", "1.0.0/../1.0.0", "%2e%2e%2f", "latest"):
            self.assertEqual(self.client.get(file_address(version), **self.headers).status_code, 404, version)


class SaveTests(ReleaseCase):
    def test_stages_are_noted(self):
        release = self.release("1.0.0")
        releases.set_stage(release, "withdrawn", None, self.boss, timezone.now())
        found = [line.detail for line in Activity.objects.filter(kind="release", user=self.boss).order_by("pk")]
        self.assertEqual(found, [{"version": "1.0.0", "stage": stage} for stage in ("pilot", "everyone", "withdrawn")])
        with self.assertRaises(ValueError):
            releases.set_stage(release, "all", None, self.boss, timezone.now())

    def test_same_version_is_taken_once(self):
        self.release("1.0.0")
        with self.assertRaisesMessage(ValueError, "Version 1.0.0 was uploaded before"):
            releases.save(plugin_zip("1.0.0"), "", self.boss, timezone.now())
        self.assertEqual((PluginRelease.objects.count(), len(os.listdir(self.folder))), (1, 1))

    def test_compulsory_can_be_switched_on_and_off_later(self):
        release = self.release("1.1.0")
        self.assertEqual((releases.minimum(), self.client.get(CITIES, **self.headers).status_code), ("", 200))
        releases.set_stage(release, "everyone", [], self.boss, timezone.now(), compulsory=True)
        self.assertEqual((releases.minimum(), self.client.get(CITIES, **self.headers).status_code), ("1.1.0", 426))
        self.release("1.2.0")
        self.assertEqual(releases.minimum(), "1.1.0", "a later optional version leaves the earlier one compulsory")
        releases.set_stage(release, "everyone", [], self.boss, timezone.now())
        self.assertEqual((releases.minimum(), self.client.get(CITIES, **self.headers).status_code), ("", 200))

    def test_a_compulsory_pilot_closes_the_older_version_of_its_people_only(self):
        release = releases.save(plugin_zip("1.1.0"), "", self.boss, timezone.now())
        releases.set_stage(release, "pilot", [self.boss], self.boss, timezone.now(), compulsory=True)
        self.assertEqual(self.client.get(CITIES, **self.headers).status_code, 200)
        releases.set_stage(release, "pilot", [self.asha], self.boss, timezone.now(), compulsory=True)
        self.assertEqual((releases.minimum(), self.client.get(CITIES, **self.headers).status_code), ("", 426))

    def test_an_updated_laptop_shows_its_new_version_at_once(self):
        self.client.get(CITIES, **dict(self.headers, HTTP_X_SHELTER_PLUGIN="1.1.0"))
        self.assertEqual(SignIn.objects.get(user=self.asha).plugin_version, "1.1.0")

    def test_withdrawing_ends_compulsory(self):
        release = self.release("1.1.0", compulsory=True)
        releases.set_stage(release, "withdrawn", None, self.boss, timezone.now(), compulsory=True)
        self.assertEqual((releases.minimum(), PluginRelease.objects.get().min_version), ("", ""))

    def test_a_trial_zip_stays_on_the_trial_server(self):
        trial = lambda: zip_of(usual() + [("shelter_qgis/plugin.env", "SERVER_ADDRESS = https://10.0.0.1:8443")])
        with self.assertRaisesMessage(ValueError, "This is a trial zip"):
            releases.save(trial(), "", self.boss, timezone.now())
        with override_settings(QGIS_TRIAL=True):
            with self.assertRaisesMessage(ValueError, "This is the trial server"):
                releases.save(plugin_zip("1.0.0"), "", self.boss, timezone.now())
            self.assertEqual(releases.save(trial(), "", self.boss, timezone.now()).version, "1.0.0")

    def test_a_long_message_is_refused(self):
        with self.assertRaises(ValueError):
            releases.save(plugin_zip(), "x" * 501, self.boss, timezone.now())


class ReleaseFolderTests(SimpleTestCase):
    def test_release_folder_is_outside_media(self):
        media, folder = (os.path.realpath(path) for path in (settings.MEDIA_ROOT, settings.QGIS_RELEASE_DIR))
        self.assertNotEqual(os.path.commonpath([media, folder]), media)
        self.assertNotEqual(os.path.commonpath([media, folder]), folder)
        for path in [settings.STATIC_ROOT] + [path for path in settings.STATICFILES_DIRS if isinstance(path, str)]:
            if path:
                static = os.path.realpath(path)
                self.assertNotEqual(os.path.commonpath([static, folder]), static)


class InspectTests(SimpleTestCase):
    def assert_refused(self, file, words):
        with self.assertRaises(releases.NotAPlugin) as problem:
            releases.inspect(file)
        self.assertIn(words, str(problem.exception))

    def test_version_and_qgis_version_are_read(self):
        self.assertEqual(releases.inspect(zip_of(usual())), {"version": "1.0.0", "qgis_minimum": "3.34"})

    def test_paths_that_leave_the_folder(self):
        for name in ("shelter_qgis/../evil.py", "../evil.py", "/etc/evil", "shelter_qgis/C:/evil.py", "shelter_qgis//evil.py"):
            with self.assertRaises(releases.NotAPlugin, msg=name):
                releases.inspect(zip_of(usual() + [(name, "x")]))
        self.assert_refused(zip_of(usual() + [("other/evil.py", "x")]), "one folder named shelter_qgis")

    def test_links_and_twins_are_refused(self):
        link = zipfile.ZipInfo("shelter_qgis/link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.assert_refused(zip_of(usual() + [(link, "/etc/passwd")]), "link")
        self.assert_refused(zip_of(usual() + [("shelter_qgis/METADATA.txt", "x")]), "twice")

    def test_metadata_that_says_too_little(self):
        for metadata in ("", "[general]\nname=x\n", METADATA.format("1.0"), METADATA.format("1.0.0-beta"),
                         "[general]\nversion=1.0.0\nqgisMinimumVersion=3.16\n",
                         "[general]\nversion=1.0.0\nqgisMinimumVersion=new\n", "x" * (releases.METADATA_AT_MOST + 1)):
            with self.assertRaises(releases.NotAPlugin, msg=metadata[:60]):
                releases.inspect(zip_of(usual(metadata)))
        self.assert_refused(zip_of(usual()[:1]), "__init__.py")

    def test_damaged_and_unpacked_too_large(self):
        whole = zip_of(usual() + [("shelter_qgis/a.py", "abcdefgh" * 50)]).read()
        damaged = whole.replace(b"abcdefgh", b"abcdefgX", 1)
        self.assert_refused(SimpleUploadedFile("a.zip", damaged), "damaged")
        self.assert_refused(SimpleUploadedFile("a.zip", b"PK\x05\x06" + b"\x00" * 18), "metadata.txt")
        self.assert_refused(zip_of(usual() + [("shelter_qgis/{}.py".format(n), "") for n in range(releases.ENTRIES_AT_MOST)]),
                            "too large")

    def test_versions_compare_by_number(self):
        self.assertTrue(releases.older("1.9.0", "1.10.0"))
        self.assertFalse(releases.older("1.10.0", "1.9.0"))
        self.assertFalse(releases.older("", ""))
        self.assertTrue(releases.older("abc", "0.0.1"))
        self.assertIsNone(releases.version_key("1.0.0\n"))
