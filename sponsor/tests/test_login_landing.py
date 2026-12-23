"""Wherever a sponsor signs in from, they land on their own sponsor page. Everyone else lands where they did before."""

import io
import re
from html import unescape
from urllib.parse import quote, unquote

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import Client, TestCase

from avni.tests.support import make_city
from component.cipher import AESCipher
from sponsor.models import ProjectImages, Sponsor
from sponsor.tests.support import SponsorFixtureMixin
from sponsor.tests.test_private_downloads import PrivateDownloadCase

LOGIN, HOME, PAGE = "/accounts/login/", "/home/", "/sponsor/"
CITY = "/city::Pune"
FORBIDDEN_FOR_SPONSORS = ("/admin/", "/admin/report/", "/mastersheet/show/mastersheet/", "/accounts/", "/reports/")
OTHER_SITES = ("https://attacker.com/", "//attacker.com/", "///attacker.com", "https:attacker.com", "javascript:alert(1)",
               "/\\attacker.com", "http://[", "https://attacker.com/sponsor/files/document/1/")


class LandingCase(SponsorFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.group = Group.objects.get(name="sponsor")

    def user(self, name, *groups, **kwargs):
        user = User.objects.create_user(name, password="x", **kwargs)
        for group in groups:
            user.groups.add(Group.objects.get_or_create(name=group)[0])
        return user

    def sign_in(self, user, next_page=None, in_address=False):
        """The login form as the page sends it: ?next= comes back as a hidden field."""
        data = {"username": user.username, "password": "x"}
        if in_address:
            return Client().post(LOGIN + "?next=" + next_page, data)
        if next_page is not None:
            data["next"] = next_page
        return Client().post(LOGIN, data)

    def signed_in(self, user):
        client = Client()
        client.force_login(user)
        return client

    def assert_lands(self, response, target, note=None):
        self.assertEqual(response.status_code, 302, note)
        self.assertEqual(response["Location"], target, note)


class SponsorSignsInTests(LandingCase):
    def test_login_page_without_next(self):
        self.assert_lands(self.sign_in(self.owner), PAGE)
        self.assert_lands(self.sign_in(self.owner, ""), PAGE)

    def test_login_button_on_the_home_map_and_on_a_city_map(self):
        for page in ("/", CITY, CITY + "/Some slum", "/dashboard/city::Pune"):
            self.assert_lands(self.sign_in(self.owner, page), PAGE, page)
            self.assert_lands(self.sign_in(self.owner, page, in_address=True), PAGE, page)

    def test_the_whole_way_from_the_map_button_to_the_sponsor_page(self):
        browser = Client()
        form = browser.get(LOGIN, {"next": "/"})
        self.assertContains(form, 'name="next" value="/"')
        response = browser.post(LOGIN, {"username": "hdfclife", "password": "x", "next": "/"}, follow=True)
        self.assertEqual(response.redirect_chain, [(PAGE, 302)])
        self.assertContains(response, "Toilet facilitation")

    def test_a_staff_page_opened_while_signed_out(self):
        for page in FORBIDDEN_FOR_SPONSORS:
            self.assert_lands(self.sign_in(self.owner, page), PAGE, page)

    def test_another_site_is_never_followed(self):
        for target in OTHER_SITES:
            self.assert_lands(self.sign_in(self.owner, target), PAGE, target)

    def test_after_the_session_check_ends_a_session_on_the_map(self):
        browser = Client(HTTP_USER_AGENT="Firefox")
        browser.post(LOGIN, {"username": "hdfclife", "password": "x"})
        ended = browser.get("/", HTTP_USER_AGENT="Chrome")
        self.assertEqual(ended["Location"], LOGIN + "?next=/")
        self.assert_lands(self.sign_in(self.owner, "/"), PAGE)

    def test_old_login_address(self):
        response = Client().get("/admin/user_login/")
        self.assert_lands(response, LOGIN)

    def test_wrong_password_still_shows_the_form(self):
        response = Client().post(LOGIN, {"username": "hdfclife", "password": "wrong", "next": "/"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", response.wsgi_request.session)

    def test_taking_over_a_browser_where_staff_is_signed_in(self):
        browser = self.signed_in(self.admin)
        response = browser.post(LOGIN, {"username": "hdfclife", "password": "x", "next": "/admin/"})
        self.assert_lands(response, PAGE)


class SponsorAlreadySignedInTests(LandingCase):
    def test_login_page_goes_to_the_sponsor_page_and_never_to_403(self):
        browser = self.signed_in(self.owner)
        self.assert_lands(browser.get(LOGIN), PAGE)
        for page in ("/", CITY) + FORBIDDEN_FOR_SPONSORS + OTHER_SITES:
            self.assert_lands(browser.get(LOGIN, {"next": page}), PAGE, page)

    def test_home_link_goes_to_the_sponsor_page(self):
        browser = self.signed_in(self.owner)
        for page in ("", "/", "/admin/", "https://attacker.com/"):
            self.assert_lands(browser.get(HOME, {"next": page}), PAGE, page)
        self.assert_lands(browser.get(HOME), PAGE)

    def test_opening_a_staff_page_ends_on_the_sponsor_page(self):
        response = self.signed_in(self.owner).get("/admin/report/", follow=True)
        self.assertEqual(response.redirect_chain[-1], (PAGE, 302))
        self.assertEqual(response.status_code, 200)

    def test_the_home_map_itself_stays_open(self):
        self.assertEqual(self.signed_in(self.owner).get("/").status_code, 200)


class OwnFilesTests(PrivateDownloadCase):
    """A link to one of the sponsor's own files still opens after the login."""

    def sign_in(self, user, next_page):
        return Client().post(LOGIN, {"username": user.username, "password": "x", "next": next_page})

    def setUp(self):
        super().setUp()
        document = self.stored_document("report.pdf", b"%PDF-1.4 report")
        image = ProjectImages.objects.create(sponsor_project=self.project, image="sponsor_project/site.png")
        self.files = (
            "/sponsor/files/document/%d/" % document.pk,
            "/sponsor/files/image/%d/" % image.pk,
            "/sponsor/ffreport/%d/" % self.sub.pk,
        )

    def test_own_files_are_kept_and_the_document_opens(self):
        for link in self.files:
            self.assertEqual(self.sign_in(self.owner, link)["Location"], link)
        browser = Client()
        self.assertEqual(browser.get(self.files[0])["Location"], LOGIN + "?next=" + self.files[0])
        response = browser.post(LOGIN, {"username": "hdfclife", "password": "x", "next": self.files[0]}, follow=True)
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.4 report")

    def test_already_signed_in_own_file_is_kept(self):
        browser = Client()
        browser.force_login(self.owner)
        self.assertEqual(browser.get(LOGIN, {"next": self.files[0]})["Location"], self.files[0])

    def test_another_sponsors_file_goes_to_the_sponsor_page(self):
        for link in self.files:
            self.assertEqual(self.sign_in(self.other, link)["Location"], PAGE, link)

    def test_odd_file_addresses_go_to_the_sponsor_page(self):
        odd = (
            "/sponsor/files/document/999999/", "/sponsor/files/document/99999999999999999999999/",
            "/sponsor/ffreport/99999999999999999999999/", "/sponsor/files/document/%s/" % ("9" * 5000), "/sponsor/files/other/1/", "/sponsor/files/document/1",
            "/sponsor/../admin/", self.files[0] + "../../../../admin/", "/sponsor/%2e%2e/admin/", "/sponsor/Some slum/",
            "/admin" + self.files[0], "https://attacker.com" + self.files[0],
        )
        for link in odd:
            self.assertEqual(self.sign_in(self.owner, link)["Location"], PAGE, link)


    def test_the_address_is_rebuilt_and_not_repeated(self):
        for extra in ("\n", "?a=1", "#part"):
            self.assertEqual(self.sign_in(self.owner, self.files[0] + extra)["Location"], self.files[0], repr(extra))
        self.assertEqual(self.sign_in(self.owner, "http://testserver" + self.files[0])["Location"], self.files[0])

    def test_sponsor_page_opens_when_a_slum_has_no_household_list(self):
        type(self.details).objects.filter(pk=self.details.pk).update(household_code=None)
        response = Client().post(LOGIN, {"username": "hdfclife", "password": "x", "next": "/"}, follow=True)
        self.assertEqual(response.redirect_chain, [(PAGE, 302)])
        self.assertContains(response, "Households Impacted: 0")


    def test_other_users_after_a_sponsor_logs_out_from_a_sponsor_address(self):
        for name, staff in (("plain", False), ("staffer", True)):
            User.objects.create_user(name, password="x", is_staff=staff)
            for page in (PAGE, "/sponsor/Some slum/", "/sponsor/files/document/x/") + self.files:
                browser = Client()
                browser.force_login(self.owner)
                form = browser.get("/accounts/logout/", {"next": page}, follow=True)
                self.assertEqual(unquote(form.context["next"]), page)
                target = page if staff and page in self.files else "/"
                response = browser.post(LOGIN, {"username": name, "password": "x", "next": page})
                self.assertEqual(response["Location"], target, (name, page))
                self.assertEqual(browser.get(LOGIN, {"next": page})["Location"], target, (name, page))


class SpecialAccountTests(LandingCase):
    def test_sponsor_who_is_also_in_the_ulb_or_mlg_group(self):
        for name in ("ulb", "MLG"):
            user = self.user("both" + name, "sponsor", name)
            for page in (None, "/", "/admin/"):
                self.assert_lands(self.sign_in(user, page), PAGE, name)
            self.assert_lands(self.signed_in(user).get(HOME), PAGE, name)

    def test_inactive_sponsor_cannot_sign_in(self):
        User.objects.filter(pk=self.owner.pk).update(is_active=False)
        self.assertEqual(self.sign_in(self.owner, "/").status_code, 200)

    def test_group_without_a_sponsor_record_sees_a_note(self):
        lonely = self.user("lonely", "sponsor")
        for page in (None, "/", "/admin/"):
            self.assert_lands(self.sign_in(lonely, page), PAGE, page)
        self.assertContains(self.signed_in(lonely).get(PAGE), "No projects are linked to this account yet")

    def test_the_note_is_not_shown_to_a_sponsor_with_projects(self):
        self.assertNotContains(self.signed_in(self.owner).get(PAGE), "No projects are linked")

    def test_more_than_one_sponsor_record(self):
        Sponsor.objects.create(organization_name="HDFC second", address="Pune", user=self.owner)
        for page in (None, "/", "/admin/"):
            self.assert_lands(self.sign_in(self.owner, page), PAGE, page)
        self.assertEqual(self.signed_in(self.owner).get(PAGE).status_code, 200)

    def test_sponsor_record_without_the_group(self):
        self.owner.groups.clear()
        for page in (None, "/", "/admin/"):
            self.assert_lands(self.sign_in(self.owner, page), PAGE, page)
        self.assert_lands(self.signed_in(self.owner).get(HOME), PAGE)

    def test_sponsor_group_and_marked_as_staff(self):
        User.objects.filter(pk=self.owner.pk).update(is_staff=True)
        for page in (None, "/", "/admin/"):
            self.assert_lands(self.sign_in(self.owner, page), PAGE, page)


class EveryoneElseTests(LandingCase):
    """The same places as before this rule."""

    def test_staff_and_superusers(self):
        staff = self.user("staffer", is_staff=True)
        linked = self.user("linked", is_staff=True)
        Sponsor.objects.create(organization_name="Entered by staff", address="Pune", user=linked)
        in_group = self.user("boss", "sponsor", is_staff=True, is_superuser=True)
        for user in (staff, linked, self.admin, in_group):
            self.assert_lands(self.sign_in(user), HOME, user)
            for page in ("/", CITY, "/admin/report/"):
                self.assert_lands(self.sign_in(user, page), page, user)
                self.assert_lands(self.signed_in(user).get(LOGIN, {"next": page}), page, user)
            for target in OTHER_SITES:
                self.assert_lands(self.sign_in(user, target), HOME, target)
        for user in (staff, linked, self.admin):
            self.assert_lands(self.signed_in(user).get(HOME), "/admin/", user)
        self.assert_lands(self.signed_in(in_group).get(HOME), PAGE)

    def test_plain_ulb_and_mlg_users(self):
        landings = (
            (self.user("plain"), "/"),
            (self.user("ulbuser", "ulb"), "/city::B5+A2nt050dP4nC55nmuYx9/MPi6RFp2cgBUKxRkedE="),
            (self.user("mlguser", "MLG"), "/city::Mohanlalganj%20City"),
        )
        for user, home in landings:
            self.assert_lands(self.sign_in(user), HOME, user)
            self.assert_lands(self.sign_in(user, CITY), CITY, user)
            browser = self.signed_in(user)
            self.assert_lands(browser.get(HOME), home, user)
            self.assert_lands(browser.get(LOGIN), HOME, user)
            self.assertEqual(browser.get(LOGIN, {"next": "/admin/report/"}).status_code, 403, user)

    def test_the_sponsor_page_sends_them_to_the_home_map(self):
        users = [self.user("plain"), self.user("staffer", is_staff=True), self.user("ulbuser", "ulb"),
                 self.user("mlguser", "MLG"), self.admin]
        for user in users:
            self.assert_lands(self.signed_in(user).get(PAGE), "/", user)
            data = {"username": user.username, "password": "x", "next": PAGE}
            response = Client().post(LOGIN, data, follow=True)
            self.assertEqual(response.redirect_chain, [("/", 302)], user)
            self.assertEqual(response.status_code, 200, user)
            self.assert_lands(self.signed_in(user).get(LOGIN, {"next": PAGE}), "/", user)

    def test_accounts_with_a_sponsor_page_still_open_it(self):
        linked = self.user("linked", is_staff=True)
        Sponsor.objects.create(organization_name="Entered by staff", address="Pune", user=linked)
        for user in (linked, self.user("boss", "sponsor", is_staff=True, is_superuser=True), self.owner):
            self.assertEqual(self.signed_in(user).get(PAGE).status_code, 200, user)

    def test_login_and_logout_buttons_on_a_city_map_come_back_to_that_map(self):
        """From the button's own address, as the browser follows it: the '+' of a coded city must survive."""
        city = make_city()
        coded = next(key for key in iter(lambda: AESCipher().encrypt(str(city.id)), None) if "+" in key)
        slum_page = "/city::%s/Some slum & more" % city.name.city_name
        for page in ("/", "/city::" + city.name.city_name, "/city::" + coded, slum_page):
            for user in (self.user("plain"), self.user("staffer", is_staff=True)):
                browser = Client()
                html = browser.get(quote(page)).content.decode()
                button = unescape(re.search(r'href ?= ?"(/accounts/login/[^"]*)"', html).group(1))
                field = re.search(r'name="next" value="([^"]*)"', browser.get(button).content.decode())
                response = browser.post(LOGIN, {"username": user.username, "password": "x",
                                                "next": unescape(field.group(1))})
                self.assertEqual(unquote(response["Location"]), page, user)
                html = browser.get(response["Location"]).content.decode()
                button = unescape(re.search(r'href ?= ?"(/accounts/logout/[^"]*)"', html).group(1))
                self.assertEqual(unquote(browser.get(button)["Location"]), page, user)
                user.delete()

    def test_signed_out_visitor(self):
        self.assertEqual(Client().get(LOGIN).status_code, 200)
        self.assert_lands(Client().get(HOME), "/admin/")
        self.assert_lands(Client().get(PAGE), LOGIN + "?next=" + PAGE)


class CheckAccountsCommandTests(LandingCase):
    def test_lists_unusual_accounts_and_changes_nothing(self):
        self.user("both", "sponsor", is_staff=True)
        self.user("boss", "sponsor", is_staff=True, is_superuser=True)
        for name, staff in (("nogroup", False), ("staffer", True)):
            user = self.user(name, is_staff=staff)
            for number in range(2):
                Sponsor.objects.create(organization_name="%s %d" % (name, number), address="Pune", user=user)
        out = io.StringIO()
        call_command("check_sponsor_accounts", stdout=out)
        sections = [part.splitlines() for part in out.getvalue().replace("\n  ", "|").splitlines()]
        found = [line[0].split(": ", 1)[1] for line in sections]
        self.assertEqual(found, ["1|both", "1|boss", "2|boss|both", "1|nogroup", "1|staffer"])


class StaleLoginFormTests(LandingCase):
    """A login form posted with an out-of-date token goes back to the login page, never to a CSRF 403."""

    def login_form(self, client, address):
        page = client.get(address).content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1)
        return {"csrfmiddlewaretoken": token, "username": self.owner.username, "password": "x", "next": "/"}

    def test_form_sent_twice_lands_where_the_first_did(self):
        client, address = Client(enforce_csrf_checks=True), LOGIN + "?next=/"
        data = self.login_form(client, address)
        self.assert_lands(client.post(address, data), PAGE)
        second = client.post(address, data)
        self.assert_lands(second, address)
        self.assert_lands(client.get(second["Location"]), PAGE)

    def test_out_of_date_form_when_signed_out_shows_a_fresh_form_with_a_note(self):
        client, address = Client(enforce_csrf_checks=True), LOGIN + "?next=/"
        data = self.login_form(client, address)
        client.cookies[settings.CSRF_COOKIE_NAME] = "x" * 32
        response = client.post(address, data)
        self.assert_lands(response, address)
        page = client.get(address)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "sign-in page had expired")
        self.assertFalse(page.wsgi_request.user.is_authenticated)

    def test_other_pages_still_refuse_a_missing_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertEqual(client.post("/accounts/logout/").status_code, 403)
