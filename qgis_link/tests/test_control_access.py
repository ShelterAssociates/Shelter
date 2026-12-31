"""The control page's frame: who opens it, which tabs they get, and the switch. PageCase is the base of the other page tests."""

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from avni.tests.support import make_city, make_slum
from qgis_link.tests.support import PASSWORD, make_person
from qgis_link.views_base import TABS, grouped, version_key, whole

ALL_TABS = [key for key, title, need in TABS]
REVIEW_TABS = ["changes", "houses", "verdicts", "reports"]
NOTICE = "QGIS link is switched off on this server."


@override_settings(QGIS_ENABLED=True)
class PageCase(TestCase):
    """Two cities with a slum each, a manager, a reviewer of Thane, someone from management, and a superuser."""

    def setUp(self):
        self.city, self.other_city = make_city("Thane"), make_city("Pune")
        self.slum = make_slum(self.city, "Shivaji Nagar", "SN1")
        self.other_slum = make_slum(self.other_city, "Janata Vasahat", "JV1")
        self.manager = self.person("manager", "can_manage_qgis")
        self.reviewer = self.person("reviewer", "can_review_qgis_data")
        self.viewer = self.person("viewer", "can_view_qgis_usage")
        self.staff = self.person("staff")
        self.root = User.objects.create_superuser("root", "root@example.org", PASSWORD)

    def person(self, name, *permissions):
        return make_person(name, cities=("Thane",), profile=False, is_staff=True,
                           permissions=["qgis_link." + permission for permission in permissions])

    def as_(self, user, **options):
        client = Client(**options)
        client.force_login(user)
        return client

    def tab(self, user, name, **query):
        return self.as_(user).get(reverse("qgis:tab", args=[name]), query)

    def assert_only_by_post_and_manage(self, address, data=None):
        """GET changes nothing and goes to a tab, a missing CSRF token is refused, and so is everyone who does not manage."""
        opened = self.as_(self.root).get(address, follow=True)
        self.assertEqual((len(opened.redirect_chain), opened.status_code), (1, 200))
        self.assertContains(opened, "Nothing was changed. Press the button here once more.")
        for user in (self.staff, self.viewer, self.reviewer):
            self.assertEqual(self.as_(user).get(address).status_code, 403, user.username)
        self.assertEqual(self.as_(self.root, enforce_csrf_checks=True).post(address, data or {}).status_code, 403)
        for user in (self.staff, self.viewer, self.reviewer):
            self.assertEqual(self.as_(user).post(address, data or {}).status_code, 403, user.username)
        self.assertEqual(Client().post(address, data or {}).status_code, 302)


class AccessTests(PageCase):
    def test_signed_out_goes_to_login(self):
        for address in [reverse("qgis:control")] + [reverse("qgis:tab", args=[key]) for key in ALL_TABS]:
            response = self.client.get(address)
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/accounts/login/"))

    def test_staff_without_permission_is_403(self):
        for key in ALL_TABS:
            self.assertEqual(self.tab(self.staff, key).status_code, 403, key)
        self.assertEqual(self.as_(self.staff).get(reverse("qgis:control")).status_code, 403)

    def test_reviewer_sees_only_review_tabs(self):
        for key in ALL_TABS:
            self.assertEqual(self.tab(self.reviewer, key).status_code, 200 if key in REVIEW_TABS else 403, key)
        page = self.as_(self.reviewer).get(reverse("qgis:control"))
        self.assertEqual([item["key"] for item in page.context["tabs"]], REVIEW_TABS)
        self.assertEqual(page.context["tab"], "changes")

    def test_manager_without_review_has_only_changes_of_the_review_tabs(self):
        for key in REVIEW_TABS:
            self.assertEqual(self.tab(self.manager, key).status_code, 200 if key == "changes" else 403, key)

    def test_every_tab_opens_empty_for_a_superuser(self):
        for key in ALL_TABS:
            self.assertEqual(self.tab(self.root, key).status_code, 200, key)
        self.assertEqual(self.as_(self.root).get(reverse("qgis:control")).context["tab"], "usage")

    def test_unknown_tab_is_not_found(self):
        self.assertContains(self.tab(self.root, "nothing"), "This is not here any more", status_code=404)
        self.assertContains(self.tab(self.viewer, "nothing"), "/qgis/usage/", status_code=404)

    def test_switch_off_shows_only_the_notice(self):
        with override_settings(QGIS_ENABLED=False):
            for address in [reverse("qgis:control")] + [reverse("qgis:tab", args=[key]) for key in ALL_TABS]:
                for user in (self.root, self.reviewer):
                    response = self.as_(user).get(address)
                    self.assertContains(response, NOTICE, status_code=200)
                    self.assertNotContains(response, "ql-tabs")
            self.assertEqual(self.as_(self.staff).get(reverse("qgis:control")).status_code, 403)

    def test_link_only_for_permission_holders(self):
        link = 'href="{}"'.format(reverse("qgis:control"))
        self.assertNotContains(self.as_(self.staff).get("/admin/"), link)
        self.assertContains(self.as_(self.viewer).get("/admin/"), link)

    def test_staff_home_still_renders(self):
        for on in (True, False):
            with override_settings(QGIS_ENABLED=on):
                self.assertEqual(self.as_(self.staff).get("/admin/").status_code, 200)

    def test_pages_are_never_kept_by_a_browser(self):
        self.assertIn("no-store", self.tab(self.root, "usage")["Cache-Control"])

    def test_no_script_or_handler_inside_a_page(self):
        """The site's CSP refuses them. The base template's own scripts carry the nonce."""
        for key in ALL_TABS:
            page = self.tab(self.root, key).content.decode()
            page = page[page.index('class="ql-page"'):page.index("qgis_link/control.js")]
            for word in ("<script>", "javascript:", " onclick=", " onchange=", " onsubmit=", " style="):
                self.assertNotIn(word, page, key)


class HelperTests(TestCase):
    def test_numbers_and_versions(self):
        self.assertEqual([grouped(0), grouped(295), grouped(1234567)], ["0", "295", "12,34,567"])
        self.assertEqual([whole("12"), whole("\u00b2"), whole("-1"), whole(""), whole("1" * 12)], [12, None, None, None, None])
        self.assertLess(version_key("1.9.0"), version_key("1.10.0"))
        self.assertEqual(version_key("beta"), ())

    def test_the_shared_login_is_named(self):
        self.assertIn("GIS", settings.QGIS_SHARED_LOGINS)
