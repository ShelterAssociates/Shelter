import io
import shutil
import tempfile
import zipfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from qgis_link.models import PluginRelease
from qgis_link.tests.support import make_person, make_profile, signed_in
from qgis_link.tests.test_control_access import PageCase

METADATA = "[general]\nname=Shelter\nversion={}\nqgisMinimumVersion=3.34\n"


def plugin_zip(version="1.0.0", folder="shelter_qgis"):
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr(folder + "/metadata.txt", METADATA.format(version))
        archive.writestr(folder + "/__init__.py", "")
    return SimpleUploadedFile("anything-9.9.9.zip", content.getvalue(), content_type="application/zip")


class ReleasePageTests(PageCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        setting = override_settings(QGIS_RELEASE_DIR=folder)
        setting.enable()
        self.addCleanup(setting.disable)
        self.asha = make_person("asha.gis", profile=make_profile(name="GIS standard"))

    def upload(self, file, **data):
        return self.as_(self.root).post(reverse("qgis:release_save"), dict(data, file=file), follow=True)

    def stage(self, release, user=None, **data):
        return self.as_(user or self.root).post(reverse("qgis:release_stage", args=[release.pk]), data, follow=True)

    def test_release_rejects_a_file_that_is_not_a_zip(self):
        self.upload(SimpleUploadedFile("plugin.zip", b"not a zip"))
        self.assertFalse(PluginRelease.objects.exists())

    def test_release_rejects_a_wrong_top_folder(self):
        self.assertContains(self.upload(plugin_zip(folder="other")), "shelter_qgis")
        self.assertFalse(PluginRelease.objects.exists())

    def test_version_is_read_from_the_zip(self):
        self.upload(plugin_zip("1.2.3"), message="<b>New</b>")
        release = PluginRelease.objects.get()
        self.assertEqual((release.version, release.stage, release.pilot_users.count()), ("1.2.3", "pilot", 0))
        self.assertContains(self.tab(self.manager, "plugin"), "&lt;b&gt;New&lt;/b&gt;")

    def test_same_version_cannot_be_uploaded_twice(self):
        self.upload(plugin_zip())
        self.upload(plugin_zip())
        self.assertEqual(PluginRelease.objects.count(), 1)

    def test_compulsory_asks_first_and_can_be_taken_back(self):
        self.upload(plugin_zip("1.1.0"))
        release = PluginRelease.objects.get()
        signed_in(self.asha)
        question = self.stage(release, stage="everyone", compulsory="on")
        self.assertContains(question, "Release version 1.1.0 to everyone, compulsory?")
        self.assertContains(question, "1 laptop is now on an older version")
        self.assertContains(question, 'name="compulsory" value="on"')
        self.assertContains(self.stage(release, stage="everyone", compulsory="on", confirmed="1"), "Must update to 1.1.0")
        release.refresh_from_db()
        self.assertEqual((release.stage, release.min_version), ("everyone", "1.1.0"))
        self.assertContains(self.stage(release, stage="everyone"), "Make version 1.1.0 optional?")
        self.assertContains(self.stage(release, stage="everyone", confirmed="1"), "1.1.0 is waiting")
        release.refresh_from_db()
        self.assertEqual(release.min_version, "")

    def test_the_version_the_team_works_with(self):
        self.assertContains(self.tab(self.root, "plugin"), "No version is released to the team yet")
        for version in ("1.0.0", "1.1.0", "1.2.0"):
            self.upload(plugin_zip(version))
        signed_in(self.asha)
        self.stage(PluginRelease.objects.get(version="1.0.0"), stage="everyone", confirmed="1")
        self.assertContains(self.tab(self.root, "plugin"), "1 of 1 signed-in laptop has it or a newer one.")
        page = self.stage(PluginRelease.objects.get(version="1.1.0"), stage="everyone", compulsory="on", confirmed="1")
        self.assertContains(page, "The team works with version 1.1.0")
        self.assertContains(page, "Compulsory for everyone. 0 of 1 signed-in laptop has it or a newer one.")

    def test_compulsory_for_pilot_people_only(self):
        self.upload(plugin_zip("1.1.0"))
        signed_in(self.asha)
        signed_in(make_person("ravi.gis", profile=make_profile(name="Other")), "GIS-PC-2")
        page = self.stage(PluginRelease.objects.get(), stage="pilot", users=[self.asha.pk], compulsory="on")
        self.assertContains(page, "Must update to 1.1.0", count=1)
        self.assertContains(page, "Up to date", count=1)

    def test_stage_change_needs_post_and_manage(self):
        self.upload(plugin_zip())
        release = PluginRelease.objects.get()
        self.assert_only_by_post_and_manage(reverse("qgis:release_stage", args=[release.pk]), {"stage": "everyone", "confirmed": "1"})
        self.assert_only_by_post_and_manage(reverse("qgis:release_save"))
        release.refresh_from_db()
        self.assertEqual(release.stage, "pilot")

    def test_a_manager_may_only_withdraw(self):
        """A version is code on every laptop, so a manager's sign-in is not enough to give one to people."""
        self.assertEqual(self.as_(self.manager).post(reverse("qgis:release_save"), {"file": plugin_zip()}).status_code, 403)
        self.assertFalse(PluginRelease.objects.exists())
        self.upload(plugin_zip())
        release = PluginRelease.objects.get()
        for data in ({"stage": "pilot", "users": [self.asha.pk]}, {"stage": "everyone", "confirmed": "1"}):
            self.assertEqual(self.stage(release, self.manager, **data).status_code, 403)
        release.refresh_from_db()
        self.assertEqual((release.stage, release.pilot_users.count()), ("pilot", 0))
        page = self.tab(self.manager, "plugin")
        self.assertNotContains(page, 'type="file"')
        self.assertNotContains(page, "Release to everyone")
        self.assertContains(self.tab(self.root, "plugin"), 'type="file"')
        self.stage(release, self.manager, stage="withdrawn")
        release.refresh_from_db()
        self.assertEqual(release.stage, "withdrawn")

    def test_everyone_asks_first(self):
        self.upload(plugin_zip())
        release = PluginRelease.objects.get()
        self.assertContains(self.stage(release, stage="everyone"), "Release version 1.0.0 to everyone?")
        release.refresh_from_db()
        self.assertEqual(release.stage, "pilot")
        self.stage(release, stage="everyone", confirmed="1")
        release.refresh_from_db()
        self.assertEqual(release.stage, "everyone")
        self.stage(release, stage="withdrawn")
        release.refresh_from_db()
        self.assertEqual(release.stage, "withdrawn")

    def test_pilot_people_need_a_profile(self):
        self.upload(plugin_zip())
        release = PluginRelease.objects.get()
        self.stage(release, stage="pilot", users=[self.staff.pk])
        self.assertEqual(release.pilot_users.count(), 0)
        self.stage(release, stage="pilot", users=[self.asha.pk])
        self.assertEqual(list(release.pilot_users.all()), [self.asha])

    def test_install_page_needs_login_and_a_profile(self):
        for name in ("qgis:install", "qgis:install_file"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/accounts/login/"))
            self.assertEqual(self.as_(self.staff).get(reverse(name)).status_code, 403)
        self.assertContains(self.as_(self.asha).get(reverse("qgis:install")), "No version is ready for you yet")
        self.assertEqual(self.as_(self.asha).get(reverse("qgis:install_file")).status_code, 404)

    def test_a_manager_sees_the_install_page_without_a_file(self):
        self.upload(plugin_zip())
        self.stage(PluginRelease.objects.get(), stage="everyone", confirmed="1")
        page = self.as_(self.manager).get(reverse("qgis:install"))
        self.assertContains(page, "This is the page a GIS member sees")
        self.assertNotContains(page, reverse("qgis:install_file"))
        self.assertEqual(self.as_(self.manager).get(reverse("qgis:install_file")).status_code, 403)

    def test_install_file_is_the_version_offered_to_this_person(self):
        self.upload(plugin_zip())
        release = PluginRelease.objects.get()
        self.assertEqual(self.as_(self.asha).get(reverse("qgis:install_file")).status_code, 404)
        self.stage(release, stage="pilot", users=[self.asha.pk])
        response = self.as_(self.asha).get(reverse("qgis:install_file"))
        self.assertIn("shelter_qgis-1.0.0.zip", response["Content-Disposition"])
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(b"".join(response.streaming_content))))
