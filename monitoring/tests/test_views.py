import os
from io import BytesIO
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import Client, override_settings
from django.urls import reverse
from openpyxl import load_workbook

from avni.tests.support import make_city, make_slum
from monitoring.models import Entry, TeamCity
from monitoring.tests.support import DAY, ListCase

CYCLE = "2026-12-06"


class AccessTests(ListCase):
    def leader(self, name="leader", *groups):
        person = User.objects.create_user(name, email=name + "@x.org", password="pw")
        for group in ("Team leader",) + groups:
            person.groups.add(Group.objects.get_or_create(name=group)[0])
        return person

    def test_signed_out_pages_go_to_login_and_json_says_so(self):
        self.assertEqual(self.client.get(reverse("monitoring:index")).status_code, 302)
        response = self.client.get(reverse("monitoring:summary_json"))
        self.assertEqual(response.status_code, 401)
        self.assertIn("error", response.json())
        self.assertEqual(self.client.post(reverse("monitoring:refresh_json", args=[self.city.id])).status_code, 401)

    def test_a_user_with_no_right_is_refused(self):
        User.objects.create_user("nobody", password="pw")
        self.client.login(username="nobody", password="pw")
        self.assertEqual(self.client.get(reverse("monitoring:index")).status_code, 403)
        self.assertEqual(self.client.get(reverse("monitoring:summary_json")).status_code, 403)

    def test_a_team_leader_sees_only_their_city(self):
        self.sample()
        other = make_city("Pune")
        make_slum(other, "Other Slum", "OS1")
        TeamCity.objects.create(user=self.leader("leader", "Thane"), city=self.city)
        self.client.login(username="leader", password="pw")
        self.assertEqual(self.client.get(reverse("monitoring:index")).status_code, 200)
        self.assertEqual(self.client.get(reverse("monitoring:city_json", args=[self.city.id]) + "?cycle=" + CYCLE).status_code, 200)
        response = self.client.get(reverse("monitoring:city_json", args=[other.id]))
        self.assertEqual(response.status_code, 404)
        self.assertIn("error", response.json())
        self.assertEqual(self.client.get(reverse("monitoring:index") + "?city={}".format(other.id)).status_code, 404)
        self.assertEqual(self.client.get(reverse("monitoring:export") + "?city={}".format(other.id)).status_code, 404)
        self.assertEqual(self.client.post(reverse("monitoring:refresh_json", args=[other.id])).status_code, 404)

    def test_refresh_needs_the_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.login(username="data", password="pw")
        self.assertEqual(client.post(reverse("monitoring:refresh_json", args=[self.city.id])).status_code, 403)


class PageTests(ListCase):
    def setUp(self):
        super().setUp()
        self.client.login(username="data", password="pw")
        self.sample()

    def test_summary_shape(self):
        body = self.client.get(reverse("monitoring:summary_json") + "?cycle=" + CYCLE).json()
        self.assertEqual(body["cycle"]["label"], "6-20 Dec 2026")
        row = body["cities"][0]
        self.assertEqual((row["name"], row["remaining"], row["carried"], row["combos"]), ("Thane", 3, 1, {"p1": 1, "p2": 1, "p1+p2": 1}))

    def test_city_shape_and_changed_first(self):
        self.put("hh-99", "p1", DAY(2026, 12, 18), changed=True, previous_given=DAY(2026, 12, 8))
        body = self.client.get(reverse("monitoring:city_json", args=[self.city.id]) + "?cycle=" + CYCLE).json()
        self.assertEqual([house["number"] for house in body["changed"]], ["99"])
        houses = body["slums"][0]["houses"]
        self.assertEqual(houses[0]["number"], "99")
        self.assertEqual(houses[0]["phases"][0]["was"], "8 Dec")
        carried = [house for house in houses if house["carried"]]
        self.assertEqual([house["number"] for house in carried], ["7"])

    def test_filters_reach_the_json(self):
        url = reverse("monitoring:city_json", args=[self.city.id]) + "?cycle=" + CYCLE
        houses = self.client.get(url + "&carried=1").json()["slums"][0]["houses"]
        self.assertEqual([house["number"] for house in houses], ["7"])
        houses = self.client.get(url + "&phase=p1&q=14").json()["slums"][0]["houses"]
        self.assertEqual([house["number"] for house in houses], ["14"])
        slum = self.client.get(url + "&show=both").json()["slums"][0]
        self.assertEqual((len(slum["houses"]), len(slum["monitored_houses"])), (3, 1))

    def test_show_options_split_the_houses(self):
        url = reverse("monitoring:city_json", args=[self.city.id]) + "?cycle=" + CYCLE

        def listed(query=""):
            found = self.client.get(url + query).json()["slums"]
            if not found:
                return [], []
            slum = found[0]
            return [house["number"] for house in slum["houses"]], [house["number"] for house in slum["monitored_houses"]]
        self.assertEqual(listed(), (["7", "12", "14"], ["20"]))
        self.assertEqual(listed("&show=both"), (["7", "12", "14"], ["20"]))
        self.assertEqual(listed("&show=todo"), (["7", "12", "14"], []))
        self.assertEqual(listed("&show=done"), ([], ["20"]))
        self.assertEqual(listed("&show=nonsense"), (["7", "12", "14"], ["20"]))
        self.assertEqual(listed("&show=done&phase=p1"), ([], ["20"]))
        self.assertEqual(listed("&show=done&phase=p2"), ([], []))
        self.assertEqual(listed("&challan=not_checked&show=done"), ([], ["20"]))

    def test_a_house_with_one_phase_done_stays_to_monitor_and_shows_both_statuses(self):
        self.put("hh-30", "p1", DAY(2026, 12, 8), state="ok", visit_day=DAY(2026, 12, 12))
        self.put("hh-30", "p2", DAY(2026, 12, 9))
        slum = self.client.get(reverse("monitoring:city_json", args=[self.city.id]) + "?cycle=" + CYCLE).json()["slums"][0]
        house = [house for house in slum["houses"] if house["number"] == "30"][0]
        self.assertEqual([row["status"] for row in house["phases"]], ["Monitored 12 Dec", "Not monitored"])
        self.assertEqual(house["combo"], "p2")

    def test_status_words_per_phase(self):
        self.put("hh-31", "p1", DAY(2026, 12, 8), state="waiting")
        self.put("hh-31", "p2", DAY(2026, 12, 9), state="exception")
        self.put("hh-31", "p3", DAY(2026, 12, 10), state="ok")
        slum = self.client.get(reverse("monitoring:city_json", args=[self.city.id]) + "?cycle=" + CYCLE + "&show=done").json()["slums"][0]
        house = [house for house in slum["monitored_houses"] if house["number"] == "31"][0]
        self.assertEqual([row["status"] for row in house["phases"]],
                         ["Visit waiting for check", "Accepted without a visit", "Monitored"])

    def test_the_city_row_counts_to_monitor_and_monitored_houses_and_has_no_cycle_done(self):
        row = self.client.get(reverse("monitoring:summary_json") + "?cycle=" + CYCLE).json()["cities"][0]
        self.assertEqual((row["remaining"], row["monitored"]), (3, 1))
        self.assertNotIn("done", row)
        self.assertNotIn("total", row)
        row = self.client.get(reverse("monitoring:summary_json") + "?cycle=" + CYCLE + "&show=todo").json()["cities"][0]
        self.assertEqual((row["remaining"], row["monitored"]), (3, 1))

    def test_the_help_promises_a_mail_only_while_mails_go_out(self):
        for on in (True, False):
            with override_settings(ROUTINE_EMAILS_DEFAULT=on):
                html = self.client.get(reverse("monitoring:index")).content.decode()
            self.assertEqual("get the list by mail on" in html, on)
            self.assertEqual("Scheduled mails are off" in html, not on)

    def test_the_page_offers_three_show_options_and_no_cycle_done_column(self):
        html = self.client.get(reverse("monitoring:index")).content.decode()
        self.assertIn('<option value="both" selected>', html)
        self.assertIn('value="todo"', html)
        self.assertIn('value="done"', html)
        path = os.path.join(os.path.dirname(__file__), "..", "static", "monitoring", "monitoring.js")
        script = open(path).read()
        self.assertNotIn("Cycle done", script)
        self.assertIn(">Monitored</th>", script)

    def test_a_bad_cycle_or_city_value_falls_back(self):
        self.assertEqual(self.client.get(reverse("monitoring:summary_json") + "?cycle=nonsense&city=x").status_code, 200)

    def test_the_page_escapes_a_slum_name(self):
        slum = make_slum(self.city, "<b>Bold</b>", "BB1")
        self.put("hh-77", "p1", DAY(2026, 12, 9), slum=slum)
        html = self.client.get(reverse("monitoring:index") + "?city={}".format(self.city.id)).content.decode()
        self.assertNotIn("<b>Bold</b>", html)
        self.assertIn("&lt;b&gt;Bold&lt;/b&gt;", html)

    def test_the_page_follows_the_security_rules(self):
        html = self.client.get(reverse("monitoring:index")).content.decode()
        self.assertNotIn(" onclick=", html)
        self.assertIn('id="mo-config"', html)

    def test_export_is_an_excel_of_what_remains(self):
        response = self.client.get(reverse("monitoring:export") + "?cycle=" + CYCLE)
        self.assertEqual(response["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertIn("monitoring-all-cities-6-20-dec-2026.xlsx", response["Content-Disposition"])
        sheet = load_workbook(BytesIO(response.content))["Remaining"]
        self.assertEqual(sheet.max_row, 4)
        view = self.client.get(reverse("monitoring:export") + "?cycle=" + CYCLE + "&scope=view&carried=1")
        self.assertEqual(load_workbook(BytesIO(view.content))["This view"].max_row, 2)

    def test_the_view_export_has_a_status_per_phase_and_the_remaining_export_stays_remaining_only(self):
        self.put("hh-30", "p1", DAY(2026, 12, 8), state="ok", visit_day=DAY(2026, 12, 12))
        self.put("hh-30", "p2", DAY(2026, 12, 9))
        url = reverse("monitoring:export") + "?cycle=" + CYCLE
        sheet = load_workbook(BytesIO(self.client.get(url + "&scope=view").content))["This view"]
        rows = [[cell.value for cell in row] for row in sheet.iter_rows()]
        self.assertEqual(rows[0][-1], "Status per phase")
        status = {row[2]: row[-1] for row in rows[1:]}
        self.assertEqual(status["30"], "P1 Monitored 12 Dec; P2 Not monitored")
        self.assertEqual(status["20"], "P1 Monitored")
        self.assertEqual(status["12"], "P1 Not monitored; P2 Not monitored")
        done = load_workbook(BytesIO(self.client.get(url + "&scope=view&show=done").content))["This view"]
        self.assertEqual([row[2] for row in done.iter_rows(min_row=2, values_only=True)], ["20"])
        todo = load_workbook(BytesIO(self.client.get(url + "&scope=view&show=todo").content))["This view"]
        self.assertNotIn("20", [row[2] for row in todo.iter_rows(min_row=2, values_only=True)])
        remaining = load_workbook(BytesIO(self.client.get(url + "&show=done").content))["Remaining"]
        self.assertEqual([cell.value for cell in remaining[1]][-1], "Last changed on")
        self.assertNotIn("20", [row[2] for row in remaining.iter_rows(min_row=2, values_only=True)])

    def test_refresh_rebuilds_the_city_from_the_local_copy(self):
        with mock.patch("monitoring.views.build.refresh_city", return_value={"new": 2}) as rebuilt:
            response = self.client.post(reverse("monitoring:refresh_json", args=[self.city.id]))
        self.assertEqual(response.json()["rows"], 2)
        rebuilt.assert_called_once()

    def test_the_cycle_list_starts_at_the_floor(self):
        html = self.client.get(reverse("monitoring:index")).content.decode()
        self.assertIn("21 Nov-5 Dec 2026", html)
        self.assertNotIn("21 Oct", html)


class PageLayoutTests(ListCase):
    def setUp(self):
        super().setUp()
        self.client.login(username="data", password="pw")
        self.sample()

    def leader_user(self):
        person = User.objects.create_user("lead9", email="l9@x.org", password="pw")
        person.groups.add(Group.objects.get_or_create(name="Team leader")[0])
        return person

    def html(self):
        return self.client.get(reverse("monitoring:index")).content.decode()

    def test_excel_menu_and_help_panel(self):
        html = self.html()
        self.assertIn('class="mo-menu"', html)
        self.assertIn('id="mo-export-remaining"', html)
        self.assertIn("Everything still to monitor", html)
        self.assertIn('id="mo-export-view"', html)
        self.assertIn("Only what is on screen", html)
        self.assertIn('<details class="mo-help">', html)
        self.assertIn("How to read this", html)

    def test_kpi_tiles_and_no_permanent_sync_hint(self):
        html = self.html()
        for key in ("todo", "done", "carried", "changed"):
            self.assertIn('id="mo-kpi-{}"'.format(key), html)
        self.assertNotIn("The sync starts within", html)
        self.assertNotIn("Go</button>", html)

    def test_unassigned_notice_starts_hidden_until_the_script_finds_cities(self):
        self.assertIn('id="mo-unassigned" hidden', self.html())
        TeamCity.objects.create(user=self.leader_user(), city=self.city)
        self.assertEqual(self.client.get(reverse("monitoring:unassigned_json")).json()["cities"], [])


class ModelTests(ListCase):
    def test_one_entry_per_household_and_phase(self):
        from django.db import IntegrityError, transaction
        self.put("hh-1", "p1", DAY(2026, 12, 8))
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.put("hh-1", "p1", DAY(2026, 12, 9))
        self.assertEqual(Entry.objects.count(), 1)
