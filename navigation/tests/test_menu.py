import os
from html.parser import HTMLParser

from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.template import engines
from django.test import RequestFactory, TestCase

from navigation.items import ITEMS
from navigation.models import MenuItem

REFERENCE = os.path.join(os.path.dirname(__file__), "reference_menu.html")
AFTER_REFERENCE = {"/monitoring/", "/appraisal/", "/qgis/"}
TRIAL_NOW = {"Invoices: new overview, bills and downloads", "New invoice", "Data verification"}


class Menu(HTMLParser):
    """The menu as a list: ("label", text), ("archived",) and ("item", href, title, icon, name, badge, new tab, exact)."""

    def __init__(self):
        super().__init__()
        self.found, self.item, self.where = [], None, None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "div" and "side-label" in classes:
            self.where = "label"
        elif tag == "button" and attrs.get("id") == "side-archived-toggle":
            self.found.append(("archived",))
        elif tag == "a" and "side-item" in classes:
            self.item = {"href": attrs["href"], "title": attrs.get("title"), "icon": None, "name": "", "badge": "",
                         "tab": attrs.get("target") == "_blank", "exact": "data-exact" in attrs}
        elif tag == "use" and self.item is not None:
            self.item["icon"] = attrs["href"]
        elif tag == "span" and self.item is not None:
            self.where = "badge" if "new-badge" in classes else "name" if "side-text" in classes else None

    def handle_endtag(self, tag):
        if tag == "a" and self.item is not None:
            self.found.append(("item",) + tuple(self.item[key] for key in ("href", "title", "icon", "name", "badge", "tab", "exact")))
            self.item = None
        if tag in ("span", "div"):
            self.where = None if tag == "div" or self.where != "label" else self.where

    def handle_data(self, data):
        if self.where == "label" and data.strip():
            self.found.append(("label", data.strip()))
        elif self.item is not None and self.where in ("name", "badge"):
            self.item[self.where] += data.strip()


def parsed(html):
    menu = Menu()
    menu.feed(html)
    return menu.found


def grant(user, name):
    app, codename = name.split(".")
    kind = ContentType.objects.filter(app_label=app).first()
    permission, made = Permission.objects.get_or_create(codename=codename, content_type=kind, defaults={"name": codename})
    user.user_permissions.add(permission)


class MenuCase(TestCase):
    def render(self, html, user):
        request = RequestFactory().get("/")
        request.user = User.objects.get(pk=user.pk)
        return engines["django"].from_string(html).render({"user": request.user, "request": request}, request)

    def new_menu(self, user):
        return parsed(self.render("{% load side_menu %}{% side_menu %}", user))

    def new_menu_in_reference(self, user):
        """The menu without items added after the reference was taken."""
        kept = [entry for entry in self.new_menu(user) if not (entry[0] == "item" and entry[1] in AFTER_REFERENCE)]
        return [entry for at, entry in enumerate(kept)
                if not (entry[0] == "label" and (at + 1 == len(kept) or kept[at + 1][0] in ("label", "archived")))]

    def user(self, name, groups=(), perms=(), staff=False, superuser=False):
        user = User.objects.create_user(name, is_staff=staff, is_superuser=superuser)
        for group in groups:
            user.groups.add(Group.objects.get_or_create(name=group)[0])
        for perm in perms:
            grant(user, perm)
        return user


class SameAsBeforeTests(MenuCase):
    """The menu drawn from code is the menu the template drew, for every kind of user, apart from the Trial badges."""

    def expected(self, user):
        old = parsed(self.render(open(REFERENCE).read(), user))
        return [entry[:5] + ("Trial",) + entry[6:] if entry[0] == "item" and entry[2] in TRIAL_NOW else entry for entry in old]

    def test_every_kind_of_user(self):
        users = [
            self.user("plain"),
            self.user("super", superuser=True, staff=True),
            self.user("staff", staff=True),
            self.user("accounts", groups=["Account"]),
            self.user("gis", groups=["GIS"]),
            self.user("leader", groups=["Team Leader"]),
            self.user("sheet", perms=["mastersheet.can_view_mastersheet"]),
            self.user("sheet-staff", staff=True, perms=["mastersheet.can_view_mastersheet"]),
            self.user("report", perms=["mastersheet.can_view_mastersheet_report"]),
            self.user("survey", perms=["master.view_survey"]),
            self.user("rim", perms=["master.view_rapid_slum_appraisal"]),
            self.user("kml", perms=["component.can_upload_KML"]),
            self.user("designer", staff=True, groups=["design_studio"]),
            self.user("everything", staff=True, groups=["Account", "GIS", "design_studio"],
                      perms=["mastersheet.can_view_mastersheet", "master.view_survey", "component.can_upload_KML"]),
        ]
        for user in users:
            self.assertEqual(self.new_menu_in_reference(user), self.expected(user), user.username)
        everything = self.new_menu(users[1])
        # The staff appraisal is not for super users as such (appraisal.models.Access).
        self.assertEqual(len([entry for entry in everything if entry[0] == "item"]), len(ITEMS) - 1)
        self.assertEqual({entry[2] for entry in everything if entry[0] == "item" and entry[5] == "Trial"}, TRIAL_NOW)
        self.assertEqual(self.new_menu(users[0]), [("label", "Admin"), ("item", "/accounts/", "Database administration",
                                                                       "#icon-database", "Database administration", "", False, False)])

    def test_monitoring_is_for_team_leaders_the_data_group_and_superusers(self):
        def sees(user):
            return any(entry[0] == "item" and entry[1] == "/monitoring/" for entry in self.new_menu(user))

        self.assertFalse(sees(self.user("plain")))
        self.assertTrue(sees(self.user("leader", groups=["Team leader"])))
        self.assertTrue(sees(self.user("leader2", groups=["Team Leader"])))
        self.assertTrue(sees(self.user("data", groups=["Data"])))
        self.assertFalse(sees(self.user("sheet", perms=["mastersheet.can_view_mastersheet"])))
        self.assertFalse(sees(self.user("acc", groups=["Account"])))
        self.assertTrue(sees(self.user("super", superuser=True, staff=True)))

    def test_the_seed_changes_nothing(self):
        user = self.user("super", superuser=True, staff=True)
        before = self.new_menu(user)
        call_command("seed_menu", stdout=open(os.devnull, "w"))
        self.assertEqual(MenuItem.objects.count(), len(ITEMS))
        self.assertEqual(self.new_menu(user), before)


class ChangedInAdminTests(MenuCase):
    def setUp(self):
        call_command("seed_menu", stdout=open(os.devnull, "w"))
        self.admin = self.user("super", superuser=True, staff=True)

    def change(self, key, **fields):
        MenuItem.objects.filter(key=key).update(**fields)

    def items(self):
        return [entry for entry in self.new_menu(self.admin) if entry[0] == "item"]

    def find(self, href):
        return next(entry for entry in self.items() if entry[1] == href)

    def test_name_badge_and_icon(self):
        self.change("reports", name="Reports <b>", badge="other", badge_text="Soon", icon="clock")
        html = self.render("{% load side_menu %}{% side_menu %}", self.admin)
        self.assertIn("Reports &lt;b&gt;", html)
        self.assertEqual(self.find("/reports")[2:6], ("Reports <b>", "#icon-clock", "Reports <b>", "Soon"))
        self.change("reports", badge="")
        self.assertEqual(self.find("/reports")[5], "")

    def test_archived_hidden_and_moved(self):
        self.change("digipin", placement="archived")
        menu = self.new_menu(self.admin)
        self.assertGreater(menu.index(("item",) + self.find("/helpers/digipin_generate/")[1:]), menu.index(("archived",)))
        self.change("digipin", placement="hidden")
        self.assertNotIn("/helpers/digipin_generate/", [entry[1] for entry in self.items()])
        self.change("digipin", placement="menu", section="admin", position=1)
        menu = self.new_menu(self.admin)
        self.assertEqual(menu[menu.index(("label", "Admin")) + 1][1], "/helpers/digipin_generate/")

    def test_hidden_items_stay_hidden_and_empty_sections_go(self):
        plain = self.user("plain")
        self.change("survey_mapping", placement="menu")
        self.assertNotIn("/admin/surveymapping/", [entry[1] for entry in self.new_menu(plain) if entry[0] == "item"])
        for key in ("reports", "factsheet_data"):
            self.change(key, placement="hidden")
        self.assertNotIn(("label", "Reports"), self.new_menu(self.admin))

    def test_seed_never_overwrites(self):
        self.change("reports", badge="old")
        call_command("seed_menu", stdout=open(os.devnull, "w"))
        self.assertEqual(MenuItem.objects.get(key="reports").badge, "old")

    def test_admin_is_for_superusers(self):
        self.client.force_login(self.admin)
        row = MenuItem.objects.get(key="reports")
        page = self.client.get("/accounts/navigation/menuitem/")
        self.assertEqual(page.status_code, 200)
        response = self.client.post("/accounts/navigation/menuitem/{}/change/".format(row.pk), {
            "name": "", "badge": "other", "badge_text": "", "placement": "menu", "section": "reports", "position": 10,
            "icon": "file-chart"})
        self.assertContains(response, "Write the badge&#x27;s words")
        response = self.client.post("/accounts/navigation/menuitem/{}/change/".format(row.pk), {
            "name": "", "badge": "trial", "badge_text": "", "placement": "menu", "section": "reports", "position": 10,
            "icon": "not-an-icon"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(MenuItem.objects.get(key="reports").icon, "file-chart")
        staff = self.user("staff", staff=True)
        self.client.force_login(staff)
        self.assertIn(self.client.get("/accounts/navigation/menuitem/").status_code, (302, 403))


class NoRequestTests(TestCase):
    def test_a_page_without_a_request_draws_no_menu(self):
        html = engines["django"].from_string("{% load side_menu %}{% side_menu %}").render({})
        self.assertNotIn("side-item", html)
