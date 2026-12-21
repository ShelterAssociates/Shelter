import os
import tempfile
from io import BytesIO, StringIO

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from avni.tests.support import make_city, make_slum
from monitoring.admin import TeamCityAdmin
from monitoring.models import TeamCity
from monitoring.permissions import city_ids
from monitoring.tests.support import DAY, ListCase

CYCLE = "?cycle=2026-12-06"


class AccessCase(ListCase):
    def setUp(self):
        super().setUp()
        self.sample()
        self.other_city = make_city("Pune")
        self.other_slum = make_slum(self.other_city, "Pune Slum", "PS1")
        self.put("hh-50", "p1", DAY(2026, 12, 9), slum=self.other_slum, number="50", city=self.other_city)
        self.second = make_slum(self.city, "Second Slum", "SS1")
        self.put("hh-60", "p1", DAY(2026, 12, 9), slum=self.second, number="60")

    def person(self, name, *groups, superuser=False):
        person = User.objects.create_user(name, email=name + "@x.org", password="pw", is_superuser=superuser)
        for group in groups:
            person.groups.add(Group.objects.get_or_create(name=group)[0])
        return person

    def client_of(self, name):
        client = Client()
        client.login(username=name, password="pw")
        return client

    def leader(self, name="lead", cities=(), *groups):
        person = self.person(name, "Team leader", *groups)
        for city in cities:
            TeamCity.objects.create(user=person, city=city)
        return self.client_of(name)


class MatrixTests(AccessCase):
    def routes(self):
        city = self.city.id
        return [("get", reverse("monitoring:index")), ("get", reverse("monitoring:summary_json")),
                ("get", reverse("monitoring:city_json", args=[city])), ("get", reverse("monitoring:export")),
                ("post", reverse("monitoring:refresh_json", args=[city])), ("post", reverse("monitoring:sync_json", args=[city])),
                ("get", reverse("monitoring:sync_status_json", args=[city]))]

    def statuses(self, client):
        return [getattr(client, method)(url).status_code for method, url in self.routes()]

    def test_anonymous(self):
        self.assertEqual(self.statuses(Client()), [302, 401, 401, 302, 401, 401, 401])

    def test_allowed_roles_open_everything(self):
        self.person("root", superuser=True)
        self.person("dat", "Data")
        self.person("both", "Team leader", "Data")
        self.leader("lead", [self.city])
        for name in ("root", "dat", "both", "lead"):
            codes = self.statuses(self.client_of(name))
            self.assertNotIn(403, codes, name)
            self.assertNotIn(404, codes, name)

    def test_other_staff_are_refused_everywhere(self):
        for name, groups in (("acc", ("Account",)), ("gis", ("GIS",)), ("thane", ("Thane",)), ("none", ())):
            self.person(name, *groups)
            self.assertEqual(set(self.statuses(self.client_of(name))), {403}, name)

    def test_a_mastersheet_permission_no_longer_opens_it(self):
        from django.contrib.auth.models import Permission
        person = self.person("sheet")
        person.user_permissions.add(Permission.objects.get(codename="can_view_mastersheet"))
        self.assertEqual(self.client_of("sheet").get(reverse("monitoring:index")).status_code, 403)

    def test_group_names_are_case_blind(self):
        self.person("low", "data")
        self.assertEqual(self.client_of("low").get(reverse("monitoring:index")).status_code, 200)

    def test_unassigned_route_is_for_the_data_team_only(self):
        self.leader("lead", [self.city])
        self.assertEqual(self.client_of("lead").get(reverse("monitoring:unassigned_json")).status_code, 403)
        self.assertEqual(self.client_of("data").get(reverse("monitoring:unassigned_json")).status_code, 200)


class ScopeTests(AccessCase):
    def numbers(self, client, query=""):
        body = client.get(reverse("monitoring:city_json", args=[self.city.id]) + CYCLE + query).json()
        return sorted(house["number"] for slum in body["slums"] for house in slum["houses"])

    def test_data_and_superuser_see_all(self):
        self.person("root", superuser=True)
        self.assertIsNone(city_ids(User.objects.get(username="root")))
        self.assertEqual(self.numbers(self.client_of("data")), ["12", "14", "60", "7"])
        self.assertEqual(self.numbers(self.client_of("root")), ["12", "14", "60", "7"])
        cities = self.client_of("data").get(reverse("monitoring:summary_json") + CYCLE).json()["cities"]
        self.assertEqual({row["name"] for row in cities}, {"Thane", "Pune"})

    def test_leader_sees_every_slum_of_their_city_and_nothing_else(self):
        client = self.leader("lead", [self.city])
        self.assertEqual(self.numbers(client), ["12", "14", "60", "7"])
        cities = client.get(reverse("monitoring:summary_json") + CYCLE).json()["cities"]
        self.assertEqual([row["name"] for row in cities], ["Thane"])
        self.assertEqual(cities[0]["slums"], 2)

    def test_leader_with_two_cities(self):
        client = self.leader("lead", [self.city, self.other_city])
        cities = client.get(reverse("monitoring:summary_json") + CYCLE).json()["cities"]
        self.assertEqual({row["name"] for row in cities}, {"Thane", "Pune"})
        self.assertEqual(client.get(reverse("monitoring:city_json", args=[self.other_city.id]) + CYCLE).status_code, 200)

    def test_a_city_may_have_several_leaders(self):
        self.leader("one", [self.city])
        self.leader("two", [self.city])
        self.assertEqual(self.numbers(self.client_of("one")), ["12", "14", "60", "7"])
        self.assertEqual(self.numbers(self.client_of("two")), ["12", "14", "60", "7"])

    def test_team_leader_who_is_also_data_sees_all(self):
        client = self.leader("both", [self.city], "Data")
        cities = client.get(reverse("monitoring:summary_json") + CYCLE).json()["cities"]
        self.assertEqual({row["name"] for row in cities}, {"Thane", "Pune"})
        self.assertIsNone(city_ids(User.objects.get(username="both")))

    def test_dropdowns_follow_scope(self):
        client = self.leader("lead", [self.city])
        html = client.get(reverse("monitoring:index") + "?city={}".format(self.city.id)).content.decode()
        self.assertIn("Second Slum", html)
        self.assertIn("Lokmanya Nagar", html)
        self.assertNotIn("Pune", html)
        self.assertNotIn("mo-unassigned", html)
        self.assertEqual(client.get(reverse("monitoring:index") + "?city={}".format(self.other_city.id)).status_code, 404)

    def test_export_scope_for_both_scopes(self):
        client = self.leader("lead", [self.other_city])
        for query, name in (("", "Remaining"), ("&scope=view", "This view")):
            sheet = load_workbook(BytesIO(client.get(reverse("monitoring:export") + CYCLE + query).content))
            self.assertEqual([row[2] for row in sheet[name].iter_rows(min_row=2, values_only=True)], ["50"])
            self.assertNotIn("No team leader", sheet.sheetnames)
        self.assertEqual(client.get(reverse("monitoring:export") + CYCLE + "&city={}".format(self.city.id)).status_code, 404)

    def test_refresh_and_sync_only_in_their_cities(self):
        client = self.leader("lead", [self.city])
        self.assertEqual(client.post(reverse("monitoring:refresh_json", args=[self.other_city.id])).status_code, 404)
        self.assertEqual(client.post(reverse("monitoring:sync_json", args=[self.other_city.id])).status_code, 404)
        self.assertEqual(client.get(reverse("monitoring:sync_status_json", args=[self.other_city.id])).status_code, 404)
        self.assertEqual(client.post(reverse("monitoring:refresh_json", args=[self.city.id])).status_code, 200)

    def test_leader_without_cities_sees_the_message(self):
        client = self.leader("lead")
        html = client.get(reverse("monitoring:index")).content.decode()
        self.assertIn("No cities are assigned to you yet. Ask the data team.", html)
        self.assertNotIn("monitoring.js", html)
        self.assertEqual(client.get(reverse("monitoring:summary_json") + CYCLE).json()["cities"], [])
        self.assertEqual(client.get(reverse("monitoring:city_json", args=[self.city.id])).status_code, 404)


class UnassignedTests(AccessCase):
    def test_lists_cities_without_a_leader_with_their_houses(self):
        self.leader("lead", [self.city])
        body = self.client_of("data").get(reverse("monitoring:unassigned_json")).json()
        self.assertEqual(body["cities"], [{"city": "Pune", "houses": 1}])
        self.leader("other", [self.other_city])
        self.assertEqual(self.client_of("data").get(reverse("monitoring:unassigned_json")).json()["cities"], [])

    def test_data_page_and_excel_carry_the_section(self):
        html = self.client_of("data").get(reverse("monitoring:index")).content.decode()
        self.assertIn('id="mo-unassigned" hidden', html)
        sheet = load_workbook(BytesIO(self.client_of("data").get(reverse("monitoring:export") + CYCLE).content))["No team leader"]
        self.assertEqual(sorted(row[0] for row in sheet.iter_rows(min_row=2, values_only=True)), ["Pune", "Thane"])


class AdminAndCommandTests(AccessCase):
    def test_admin_is_for_the_data_team(self):
        from django.contrib import admin
        model_admin = TeamCityAdmin(TeamCity, admin.site)
        request = type("R", (), {"user": User.objects.get(username="data")})()
        self.assertTrue(model_admin.has_change_permission(request))
        request.user = self.person("acc", "Account")
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_module_permission(request))
        self.assertIn("user__username", model_admin.search_fields)

    def test_unique_per_user_and_city(self):
        from django.db import IntegrityError, transaction
        person = self.person("lead", "Team leader")
        TeamCity.objects.create(user=person, city=self.city)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TeamCity.objects.create(user=person, city=self.city)

    def sheet(self, rows):
        book = Workbook()
        for row in rows:
            book.active.append(row)
        handle, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(handle)
        book.save(path)
        self.addCleanup(os.remove, path)
        return path

    def run_command(self, **options):
        out = StringIO()
        call_command("monitoring_team_cities", stdout=out, **options)
        return out.getvalue()

    def test_load_with_dry_run_and_problems(self):
        self.person("lead", "Team leader")
        self.person("plain")
        path = self.sheet([["User", "City"], ["lead", "Thane"], ["LEAD", "thane"], ["ghost", "Thane"], ["plain", "Thane"],
                           ["lead", "Nowhere"], ["lead", "Pune"]])
        said = self.run_command(load=path, dry_run=True)
        self.assertIn("would add 3", said)
        self.assertEqual(TeamCity.objects.count(), 0)
        said = self.run_command(load=path)
        self.assertIn("added 3, already there 1, problems 2", said)
        self.assertIn("no user ghost", said)
        self.assertIn("0 city(ies) named Nowhere", said)
        self.assertIn("not in group Team leader (they cannot open the page): plain", said)
        self.assertEqual(TeamCity.objects.count(), 3)
        self.assertIn("added 0, already there 4", self.run_command(load=path).replace("problems 2", ""))

    def test_export_writes_assignments_and_cities_without_a_leader(self):
        person = self.person("lead", "Team leader")
        TeamCity.objects.create(user=person, city=self.city)
        handle, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(handle)
        self.addCleanup(os.remove, path)
        self.run_command(export=path)
        book = load_workbook(path)
        self.assertEqual(list(book["Assignments"].iter_rows(min_row=2, values_only=True)), [("lead", "Thane")])
        self.assertEqual(list(book["No team leader"].iter_rows(min_row=2, values_only=True)), [("Pune", 1)])

    def test_one_of_load_or_export_is_required(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            self.run_command()


class CheckChallanTests(AccessCase):
    def links(self, client, query=""):
        body = client.get(reverse("monitoring:city_json", args=[self.city.id]) + CYCLE + query).json()
        return {house["number"]: house.get("challan_url") for slum in body["slums"] for house in slum["houses"]}

    def test_data_team_gets_the_link_for_unchecked_houses(self):
        self.put("hh-70", "p1", DAY(2026, 12, 9), number="70", challan="checked")
        self.put("hh-71", "p1", DAY(2026, 12, 9), number="71", challan="sent_back")
        self.put("hh-72", "p1", DAY(2026, 12, 9), number="72/A", challan="no_challan")
        self.person("root-data", "Data", superuser=True)
        for name in ("data", "root-data"):
            found = self.links(self.client_of(name))
            self.assertEqual(found["12"], reverse("verification:household", args=[self.slum.id, "12"]))
            self.assertIsNone(found["70"])
            self.assertIn("/verification/household/", found["71"])
            self.assertIsNone(found["72/A"])

    def test_a_superuser_outside_the_data_group_gets_no_link(self):
        self.person("root", superuser=True)
        self.assertEqual(set(self.links(self.client_of("root")).values()), {None})

    def test_team_leaders_never_get_it(self):
        client = self.leader("lead", [self.city])
        self.assertEqual(set(self.links(client).values()), {None})

    def test_the_data_group_can_open_data_verification(self):
        from verification.permissions import can_view
        self.assertTrue(can_view(User.objects.get(username="data")))

    def test_the_script_draws_the_button_only_with_a_link(self):
        path = os.path.join(os.path.dirname(__file__), "..", "static", "monitoring", "monitoring.js")
        script = open(path).read()
        self.assertIn("house.challan_url ?", script)
        self.assertIn("Check challan", script)


class ChallanFilterTests(AccessCase):
    def test_filter_values(self):
        self.put("hh-70", "p1", DAY(2026, 12, 9), number="70", challan="checked")
        self.put("hh-71", "p1", DAY(2026, 12, 9), number="71", challan="no_challan")
        client = self.client_of("data")
        url = reverse("monitoring:city_json", args=[self.city.id]) + CYCLE

        def numbers(value):
            body = client.get(url + "&challan=" + value).json()
            return sorted(house["number"] for slum in body["slums"] for house in slum["houses"])
        self.assertEqual(numbers("checked"), ["70"])
        self.assertEqual(numbers("no_challan"), ["71"])
        self.assertEqual(numbers("not_checked"), ["12", "14", "60", "7"])
        self.assertEqual(numbers("sent_back"), [])
        self.assertEqual(len(numbers("bogus")), 6)

    def test_the_view_export_follows_the_filter_and_remaining_does_not(self):
        self.put("hh-70", "p1", DAY(2026, 12, 9), number="70", challan="checked")
        client = self.client_of("data")
        view = load_workbook(BytesIO(client.get(reverse("monitoring:export") + CYCLE + "&scope=view&challan=checked").content))
        self.assertEqual([row[2] for row in view["This view"].iter_rows(min_row=2, values_only=True)], ["70"])
        whole = load_workbook(BytesIO(client.get(reverse("monitoring:export") + CYCLE + "&challan=checked").content))
        self.assertEqual(whole["Remaining"].max_row, 7)

    def test_the_page_offers_the_filter(self):
        html = self.client_of("data").get(reverse("monitoring:index") + "?challan=sent_back").content.decode()
        self.assertIn('name="challan"', html)
        self.assertIn('value="sent_back" selected', html)


class HouseAddressTests(TestCase):
    def test_numbers_with_a_dash_or_underscore_reach_the_household_page_and_a_slash_cannot(self):
        from django.urls import reverse
        from monitoring.views import HOUSE_URL
        for number in ("2_old", "12-A", "541", "7B"):
            self.assertTrue(HOUSE_URL.match(number))
            self.assertTrue(reverse("verification:household", args=[1, number]).endswith("/{}/".format(number)))
        self.assertIsNone(HOUSE_URL.match("12/A"))

class CheckVisitTests(AccessCase):
    def visits(self, client):
        body = client.get(reverse("monitoring:city_json", args=[self.city.id]) + CYCLE).json()
        return {house["number"]: house.get("visit_url") for slum in body["slums"]
                for house in slum["houses"] + slum["monitored_houses"]}

    def test_data_team_gets_a_link_to_the_visit_waiting_for_check(self):
        self.put("hh-80", "p1", DAY(2026, 12, 9), number="80", state="waiting", visit_day=DAY(2026, 12, 12))
        self.put("hh-81", "p1", DAY(2026, 12, 9), number="81", state="ok", visit_day=DAY(2026, 12, 12))
        self.put("hh-82", "p1", DAY(2026, 12, 9), number="82/A", state="waiting", visit_day=DAY(2026, 12, 12))
        self.person("root-data", "Data", superuser=True)
        self.person("root", superuser=True)
        self.assertEqual(set(self.visits(self.client_of("root")).values()), {None}, "a superuser outside the Data group")
        for name in ("data", "root-data"):
            found = self.visits(self.client_of(name))
            self.assertEqual(found["80"], reverse("verification:household", args=[self.slum.id, "80"]) + "#papers")
            self.assertIsNone(found["81"])
            self.assertIsNone(found["82/A"])

    def test_team_leaders_never_get_it(self):
        self.put("hh-80", "p1", DAY(2026, 12, 9), number="80", state="waiting", visit_day=DAY(2026, 12, 12))
        client = self.leader("lead", [self.city])
        self.assertEqual(set(self.visits(client).values()), {None})

    def test_the_script_draws_the_visit_button_only_with_a_link(self):
        path = os.path.join(os.path.dirname(__file__), "..", "static", "monitoring", "monitoring.js")
        script = open(path).read()
        self.assertIn("house.visit_url ?", script)
        self.assertIn("Check visit", script)
