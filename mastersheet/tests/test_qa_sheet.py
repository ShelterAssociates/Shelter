"""QA tests for the new mastersheet page: monitoring filter, exports, verification column, form sections, paging,
page markup. Read-only against the repo; runs on its own test database."""

import io
import json
import re
from unittest import mock

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import SimpleTestCase
from django.utils import timezone
from openpyxl import load_workbook

from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from mastersheet.sheet import build, columns, select
from mastersheet.tests.test_sheet import AJAX, SheetCase
from survey.models import Answer, Concept, Record


class Base(SheetCase):
    """SheetCase plus 25 extra households (as ServerSideTests)."""

    def setUp(self):
        super().setUp()
        for number in range(1, 26):
            HouseholdData.objects.create(household_number=str(number), slum=self.slum, city=self.city,
                                         submission_date=timezone.now(),
                                         rhs_data={"Type_of_structure_occupancy": "Locked house"})
        self.client.force_login(self.boss)

    def rows(self, slum=None, **params):
        body = {"slum": (slum or self.slum).id, "draw": 1, "start": 0, "length": 10, "order": "Household_number",
                "dir": "asc", "keys": ["Household_number"]}
        body.update(params)
        response = self.post("/mastersheet/sheet/rows/", body)
        self.assertEqual(response.status_code, 200, response.content[:300])
        return response.json()

    def export(self, **body):
        body.setdefault("slum", self.slum.id)
        return self.client.post("/mastersheet/sheet/export/", body)

    def book(self, response, read_only=True):
        self.assertEqual(response.status_code, 200, response.content[:300])
        return load_workbook(io.BytesIO(response.content), read_only=read_only)

    def legacy_perm(self):
        content_type = ContentType.objects.get_for_model(ToiletConstruction)
        perm, _ = Permission.objects.get_or_create(codename="can_export_mastersheet", content_type=content_type,
                                                   defaults={"name": "Can export mastersheet"})
        return perm


# ---- A1 monitoring filter ------------------------------------------------------------------------

class MonitorFilterTests(Base):
    def test_list_and_comma_text_and_any(self):
        self.assertEqual(self.rows(monitor=["p2:open"])["houses"], ["42"])
        self.assertEqual(self.rows(monitor="p2:open")["houses"], ["42"])
        self.assertEqual(self.rows(monitor=["p1:open"])["houses"], [])
        self.assertEqual(self.rows(monitor=["p1:open", "p2:open"])["houses"], ["42"], "several choices = any")
        self.assertEqual(self.rows(monitor="p1:open,p3:done")["houses"], [])

    def test_given_dates_are_inclusive(self):
        self.assertEqual(self.rows(monitor=["p1:done"], given_from="2026-01-05", given_to="2026-01-05")["houses"],
                         ["42"])
        self.assertEqual(self.rows(monitor=["p1:done"], given_to="2026-01-04")["houses"], [])
        self.assertEqual(self.rows(monitor=["p1:done"], given_from="2026-01-06")["houses"], [])
        self.assertEqual(self.rows(monitor=["p2:open"], given_to="2026-01-09")["houses"], ["42"])

    def test_unknown_values_ignored_and_septic_never_offered(self):
        for junk in (["p1:x", "p9:open"], ["st:open"], ["st:done"], "garbage", ["p1"], [":open"], "p1:open:x"):
            self.assertEqual(self.rows(monitor=junk)["recordsFiltered"], 26, junk)
        self.assertNotIn("st", self.rows()["monitor"])
        self.assertEqual(set(self.rows()["monitor"]), {"p1", "p2", "p3"})

    def test_counts_follow_given_dates(self):
        counts = self.rows(given_from="2026-01-06")["monitor"]
        self.assertEqual((counts["p1"], counts["p2"]), ({"open": 0, "done": 0}, {"open": 1, "done": 0}))
        counts = self.rows(given_to="2026-01-05")["monitor"]
        self.assertEqual((counts["p1"], counts["p2"]), ({"open": 0, "done": 1}, {"open": 0, "done": 0}))

    def test_counts_follow_the_scope(self):
        zero = {"p1": {"open": 0, "done": 0}, "p2": {"open": 0, "done": 0}, "p3": {"open": 0, "done": 0}}
        self.assertEqual(self.rows(**{"from": "2026-02-01"})["monitor"], zero)
        self.assertEqual(self.rows(houses="1-5")["monitor"], zero)
        self.assertEqual(self.rows(houses="42")["monitor"]["p2"], {"open": 1, "done": 0})

    def test_counts_ignore_view_legend_monitor_and_search(self):
        base = self.rows()["monitor"]
        for extra in ({"view": "reached:completed"}, {"legend": ["written_off"]}, {"monitor": ["p1:open"]},
                      {"search": "zzzz"}, {"filters": {"Household_number": "7"}}):
            self.assertEqual(self.rows(**extra)["monitor"], base, extra)

    def test_cached_answers_do_not_mix_monitor_values(self):
        first = self.rows(monitor=["p2:open"])
        self.assertEqual(first["recordsFiltered"], 1)
        self.assertEqual(self.rows(monitor=["p1:open"])["recordsFiltered"], 0)
        self.assertEqual(self.rows(monitor=["p2:open"], given_from="2026-01-10")["recordsFiltered"], 0)
        self.assertEqual(self.rows(monitor=["p2:open"], given_to="2026-01-08")["recordsFiltered"], 0)
        self.assertEqual(self.rows(monitor=["p2:open"])["recordsFiltered"], 1)
        self.assertEqual(self.rows()["recordsFiltered"], 26)
        # page 2 of the same request shape reuses the cached order
        self.assertEqual(self.rows(start=10)["recordsFiltered"], 26)

    def test_monitor_with_view_and_legend_together(self):
        self.assertEqual(self.rows(monitor=["p2:open"], view="reached:p1")["houses"], ["42"])
        self.assertEqual(self.rows(monitor=["p2:open"], view="reached:p3")["houses"], [])

    def test_non_list_monitor_types_do_not_crash(self):
        for odd in (5, {"p1": "open"}, None, True):
            response = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "monitor": odd})
            self.assertEqual(response.status_code, 200, (odd, response.status_code))


class MonitorRuleTests(SimpleTestCase):
    def row(self, status, day="2026-11-05"):
        return {"p1_delivered": day, "p1_monitoring": status}

    def test_statuses(self):
        self.assertTrue(select.monitored_as(self.row("Due"), "p1", "open"))
        self.assertTrue(select.monitored_as(self.row("Not required"), "p1", "open"))
        self.assertFalse(select.monitored_as(self.row("Done"), "p1", "open"))
        self.assertTrue(select.monitored_as(self.row("Done"), "p1", "done"))
        for status in ("Cancelled", "Not due", "Not asked", "", None):
            self.assertFalse(select.monitored_as(self.row(status), "p1", "open"), status)
            self.assertFalse(select.monitored_as(self.row(status), "p1", "done"), status)

    def test_not_given_is_never_counted(self):
        self.assertFalse(select.monitored_as({"p1_monitoring": "Due"}, "p1", "open"))

    def test_counts_exclude_cancelled_and_not_due(self):
        rows = [self.row("Due"), self.row("Not required"), self.row("Done"), self.row("Cancelled"), self.row("Not due")]
        self.assertEqual(select.monitor_counts(rows, {})["p1"], {"open": 2, "done": 1})

    def test_timestamp_delivery_day_compared_as_day(self):
        row = {"p1_delivered": "2026-11-05T10:00:00", "p1_monitoring": "Due"}
        self.assertTrue(select.monitored_as(row, "p1", "open", "2026-11-05", "2026-11-05"))


# ---- A2 export --------------------------------------------------------------------------------------

class ExportTests(Base):
    def sheet_rows(self, response):
        return list(self.book(response).active.iter_rows(values_only=True))

    def test_view_download_follows_monitor_filter(self):
        self.assertEqual(len(self.sheet_rows(self.export(grid="households", monitor="p2:open"))), 2)
        self.assertEqual(len(self.sheet_rows(self.export(grid="households", monitor="p1:open"))), 1)
        self.assertEqual(len(self.sheet_rows(self.export(grid="households", monitor="p1:open,p2:open"))), 2)
        self.assertEqual(len(self.sheet_rows(self.export(grid="households", monitor="p2:open",
                                                         given_from="2026-01-10"))), 1)
        self.assertEqual(len(self.sheet_rows(self.export(grid="households"))), 27)

    def test_flagged_all_workbook_ignore_monitor(self):
        flagged = self.sheet_rows(self.export(grid="flagged", monitor="p1:open"))
        self.assertIn("42", [r[0] for r in flagged[1:]])
        everyone = self.sheet_rows(self.export(grid="all", monitor="p1:open", given_from="2030-01-01"))
        self.assertEqual(len(everyone), 27)
        book = self.book(self.export(grid="workbook", monitor="p1:open"))
        overview = list(book["Overview"].iter_rows(values_only=True))
        self.assertEqual(len(overview), 27)

    def test_view_download_honours_column_filters_and_order(self):
        body = self.sheet_rows(self.export(grid="households", keys="Household_number",
                                           filters=json.dumps({"Household_number": "2"}),
                                           order="Household_number", dir="desc"))
        self.assertEqual([r[0] for r in body[1:]], ["42", "25", "24", "23", "22", "21", "20", "12", "2"])

    def workbook_names(self, user):
        self.client.force_login(user)
        return self.book(self.export(grid="workbook")).sheetnames

    def test_workbook_sheets_follow_permissions(self):
        names = self.workbook_names(self.boss)
        for name in ("Challans", "Accounts by phase", "Members"):
            self.assertIn(name, names)
        plain = self.user("plain", "city:Thane", perms=("can_view_mastersheet", "can_export_mastersheet_report"))
        names = self.workbook_names(plain)
        for name in ("Challans", "Accounts by phase", "Members"):
            self.assertNotIn(name, names)
        accounts = self.user("acc", "city:Thane", "Account",
                             perms=("can_view_mastersheet", "can_export_mastersheet_report"))
        names = self.workbook_names(accounts)
        self.assertIn("Challans", names)
        self.assertIn("Accounts by phase", names)
        self.assertNotIn("Members", names)
        members = self.user("mem", "city:Thane", perms=("can_view_mastersheet", "can_export_mastersheet_report",
                                                        "can_view_mastersheet_members"))
        names = self.workbook_names(members)
        self.assertIn("Members", names)
        self.assertNotIn("Challans", names)

    def test_amounts_stay_out_of_non_accounts_workbook(self):
        plain = self.user("plain2", "city:Thane", perms=("can_view_mastersheet", "can_export_mastersheet_report"))
        self.client.force_login(plain)
        book = self.book(self.export(grid="workbook"))
        headers = set()
        for ws in book.worksheets:
            first = next(ws.iter_rows(values_only=True), ())
            headers.update(str(h) for h in first if h)
        leaked = [h for h in headers if "amount" in h.lower() or "₹" in h]
        self.assertEqual(leaked, [], "money columns in a non-accounts workbook")
        everyone = self.book(self.export(grid="all"))
        first = next(everyone.active.iter_rows(values_only=True))
        self.assertEqual([h for h in first if h and ("amount" in str(h).lower() or "₹" in str(h))], [],
                         "money columns in a non-accounts all-columns export")

    def test_legacy_export_permission_downloads_every_kind(self):
        person = self.user("old", "city:Thane")
        person.user_permissions.add(self.legacy_perm())
        self.client.force_login(person)
        for grid in ("households", "flagged", "all", "workbook"):
            self.assertEqual(self.export(grid=grid).status_code, 200, grid)

    def test_no_export_permission_keeps_only_the_side_grids_of_ones_own_access(self):
        """As on the old page: the accounts team and members readers download their own grids; the household
        downloads need an export permission."""
        person = self.user("nox", "city:Thane", "Account",
                           perms=("can_view_mastersheet", "can_view_mastersheet_members"))
        self.client.force_login(person)
        found = {grid: self.export(grid=grid).status_code
                 for grid in ("households", "flagged", "all", "workbook", "accounts", "challans", "members")}
        self.assertEqual(found, {"households": 403, "flagged": 403, "all": 403, "workbook": 403,
                                 "accounts": 200, "challans": 200, "members": 200})
        plain = self.user("plain", "city:Thane", perms=("can_view_mastersheet",))
        self.client.force_login(plain)
        for grid in ("accounts", "challans", "members"):
            self.assertEqual(self.export(grid=grid).status_code, 403, grid)

    def test_other_city_cannot_export(self):
        person = self.user("pune", "city:Pune", perms=("can_view_mastersheet", "can_export_mastersheet_report"))
        self.client.force_login(person)
        for grid in ("households", "workbook", "all", "flagged"):
            self.assertEqual(self.export(grid=grid).status_code, 403, grid)

    def test_export_needs_post_and_login(self):
        self.assertEqual(self.client.get("/mastersheet/sheet/export/", {"slum": self.slum.id}).status_code, 405)
        self.client.logout()
        response = self.export(grid="all")
        self.assertIn(response.status_code, (302, 403))

    def test_bad_slum_values(self):
        self.assertEqual(self.export(slum="abc").status_code, 403)
        self.assertEqual(self.export(slum="999999").status_code, 404)


class FormulaTests(Base):
    def setUp(self):
        super().setUp()
        HouseholdData.objects.filter(household_number="3").update(rhs_data={
            "Type_of_structure_occupancy": "=1+1",
            "group_og5bx85/Full_name_of_the_head_of_the_household": "+HYPERLINK(\"http://x\")",
            "group_og5bx85/Last_name": "-2+3",
            "group_og5bx85/Mobile_number": "@SUM(1)",
        })
        encounter = Record.objects.create(
            provider="avni", kind="encounter", external_id="evil-1", subject_external_id="hh-3",
            subject_type="Household", encounter_type="Evil Form", slum=self.slum, city=self.city,
            household_number="3", record_datetime=timezone.now())
        concept = Concept.objects.create(key="evil-q", name="=HYPERLINK(\"http://evil\",\"x\")")
        Answer.objects.create(record=encounter, question=concept, value_text="=cmd|' /C calc'!A0")
        build.renew(self.slum.id)

    def formulas(self, response):
        book = self.book(response, read_only=False)
        found = []
        for ws in book.worksheets:
            for row in ws.iter_rows():
                for c in row:
                    if c.data_type == "f" or (isinstance(c.value, str) and c.value.startswith("=")):
                        found.append((ws.title, c.coordinate, c.value))
        return found

    def form_key(self):
        data = self.client.get("/mastersheet/sheet/data/", {"slum": self.slum.id}, **AJAX).json()
        return [f["key"] for f in data["forms"] if f["name"] == "Evil Form"][0]

    def test_no_live_formulas_in_any_download(self):
        key = self.form_key()
        found = {grid: self.formulas(self.export(grid=grid, forms=key)) for grid in ("households", "flagged", "all", "workbook")}
        self.assertEqual({k: v for k, v in found.items() if v}, {})

    def test_view_download_with_form_columns(self):
        key = self.form_key()
        found = self.client.get("/mastersheet/sheet/form/", {"slum": self.slum.id, "key": key}, **AJAX).json()
        keys = "\n".join(["Household_number"] + [c["data"] for c in found["group"]["columns"]])
        self.assertEqual(self.formulas(self.export(grid="households", forms=key, keys=keys)), [])


# ---- A3 data verification column ------------------------------------------------------------------

class VerificationColumnTests(Base):
    def test_overview_tab_lists_verification(self):
        groups = columns.tab_groups("overview", [])
        self.assertEqual(groups, ["overview"])
        data = self.client.get("/mastersheet/sheet/data/", {"slum": self.slum.id}, **AJAX).json()
        overview = [g for g in data["groups"] if g["key"] == "overview"][0]
        self.assertIn("verification", [c["data"] for c in overview["columns"]])

    def test_rows_carry_verification_when_asked(self):
        with mock.patch("mastersheet.sheet.build.readiness.by_number", return_value={"42": "Ready"}):
            build.renew(self.slum.id)
            body = self.rows(keys=["Household_number", "verification"], houses="42")
        self.assertEqual(body["data"][0].get("verification"), "Ready")
        build.renew(self.slum.id)

    def test_verification_in_all_columns_export(self):
        with mock.patch("mastersheet.sheet.build.readiness.by_number", return_value={"42": "Not ready: x"}):
            build.renew(self.slum.id)
            rows = list(self.book(self.export(grid="all")).active.iter_rows(values_only=True))
        header = list(rows[0])
        self.assertIn("Data verification", header)
        line = [r for r in rows if r[0] == "42"][0]
        self.assertEqual(line[header.index("Data verification")], "Not ready: x")
        build.renew(self.slum.id)


# ---- A4 sheet_form --------------------------------------------------------------------------------

class FormSectionTests(Base):
    def setUp(self):
        super().setUp()
        self.q = Concept.objects.create(key="colour-q", name="Colour")
        self.add_visit(self.slum, self.city, "42", "fv-a", "Red")
        HouseholdData.objects.create(household_number="42", slum=self.other, city=self.other.electoral_ward.administrative_ward.city,
                                     submission_date=timezone.now(), rhs_data={})
        self.add_visit(self.other, self.other.electoral_ward.administrative_ward.city, "42", "fv-b", "Blue")

    def add_visit(self, slum, city, house, uuid, colour):
        rec = Record.objects.create(provider="avni", kind="encounter", external_id=uuid, subject_external_id="s-" + uuid,
                                    subject_type="Household", encounter_type="Colour Survey", slum=slum, city=city,
                                    household_number=house, record_datetime=timezone.now())
        Answer.objects.create(record=rec, question=self.q, value_text=colour)

    def key(self, slum):
        data = self.client.get("/mastersheet/sheet/data/", {"slum": slum.id}, **AJAX).json()
        return [f["key"] for f in data["forms"] if f["name"] == "Colour Survey"][0]

    def form(self, slum, key, **extra):
        return self.client.get("/mastersheet/sheet/form/", {"slum": slum.id, "key": key}, **dict(AJAX, **extra))

    def test_columns_and_merge(self):
        key = self.key(self.slum)
        group = self.form(self.slum, key).json()["group"]
        titles = [c["title"] for c in group["columns"]]
        self.assertEqual(titles[:2], ["Visits", "Last visit"])
        self.assertIn("Colour", titles)
        colour_key = [c["data"] for c in group["columns"] if c["title"] == "Colour"][0]
        body = self.rows(forms=[key], keys=["Household_number", colour_key], houses="42")
        self.assertEqual(body["data"][0][colour_key], "Red")
        body = self.rows(keys=["Household_number", colour_key], houses="42")
        self.assertNotIn(colour_key, body["data"][0], "key without forms is not served")

    def test_no_leak_between_slums(self):
        key = self.key(self.slum)
        self.assertEqual(self.key(self.other), key, "same form, same key in both slums")
        group = self.form(self.slum, key).json()["group"]
        colour_key = [c["data"] for c in group["columns"] if c["title"] == "Colour"][0]
        self.assertEqual(self.rows(forms=[key], keys=["Household_number", colour_key], houses="42")["data"][0][colour_key], "Red")
        other = self.rows(slum=self.other, forms=[key], keys=["Household_number", colour_key], houses="42")
        self.assertEqual(other["data"][0][colour_key], "Blue")
        self.assertEqual(self.rows(forms=[key], keys=["Household_number", colour_key], houses="42")["data"][0][colour_key], "Red")

    def test_form_only_in_one_slum_is_404_in_the_other(self):
        rec = Record.objects.create(provider="avni", kind="encounter", external_id="only-a", subject_external_id="x",
                                    subject_type="Household", encounter_type="Only Here", slum=self.slum, city=self.city,
                                    household_number="5", record_datetime=timezone.now())
        Answer.objects.create(record=rec, question=self.q, value_text="Green")
        data = self.client.get("/mastersheet/sheet/data/", {"slum": self.slum.id}, **AJAX).json()
        key = [f["key"] for f in data["forms"] if f["name"] == "Only Here"][0]
        self.assertEqual(self.form(self.slum, key).status_code, 200)
        self.assertEqual(self.form(self.other, key).status_code, 404)
        body = self.rows(slum=self.other, forms=[key], keys=["Household_number"])
        self.assertEqual(body["recordsTotal"], 1)

    def test_permissions(self):
        key = self.key(self.slum)
        self.assertEqual(self.client.get("/mastersheet/sheet/form/", {"slum": self.slum.id, "key": key}).status_code, 403,
                         "needs the ajax header")
        self.assertEqual(self.form(self.slum, "nope").status_code, 404)
        self.assertEqual(self.form(self.slum, "").status_code, 404)
        self.client.force_login(self.user("viewer", "city:Thane"))
        self.assertEqual(self.form(self.slum, key).status_code, 200)
        self.assertEqual(self.form(self.other, key).status_code, 403, "other city")
        self.client.force_login(self.user("noview", "city:Thane", perms=()))
        self.assertEqual(self.form(self.slum, key).status_code, 403)
        self.client.logout()
        self.assertIn(self.form(self.slum, key).status_code, (302, 403))

    def test_max_forms_and_duplicates(self):
        key = self.key(self.slum)
        body = self.rows(forms=[key, key, key], keys=["Household_number"], houses="42")
        self.assertEqual(body["recordsFiltered"], 1)
        body = self.rows(forms="not-a-list", keys=["Household_number"])
        self.assertEqual(body["recordsTotal"], 26)


# ---- A5 page length ---------------------------------------------------------------------------------

class PageLengthTests(Base):
    def test_all_and_default(self):
        self.assertEqual(len(self.rows(length=-1)["data"]), 26)
        body = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "keys": ["Household_number"]}).json()
        self.assertEqual(len(body["data"]), 26)
        self.assertEqual(select.window({}), (0, 100))
        self.assertEqual(select.window({"length": -1, "start": 3}), (3, select.MAX_PAGE))
        self.assertEqual(select.window({"length": 0}), (0, 100))
        self.assertEqual(select.window({"length": "x"}), (0, 100))
        self.assertEqual(select.window({"length": 10 ** 9}), (0, select.MAX_PAGE))
        self.assertEqual(select.window({"start": -5, "length": 5}), (0, 5))

    def test_all_capped(self):
        with mock.patch.object(select, "MAX_PAGE", 7):
            self.assertEqual(len(self.rows(length=-1)["data"]), 7)

    def test_odd_draw_and_keys(self):
        response = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "draw": "abc"})
        self.assertEqual(response.status_code, 200, "non-numeric draw")
        response = self.post("/mastersheet/sheet/rows/", {"slum": self.slum.id, "keys": "Household_number"})
        self.assertEqual(response.status_code, 200)


# ---- A6 page markup -------------------------------------------------------------------------------

class PageMarkupTests(Base):
    def page(self, user):
        self.client.force_login(user)
        response = self.client.get("/mastersheet/sheet/")
        self.assertEqual(response.status_code, 200)
        return response.content.decode("utf-8")

    def test_one_download_menu_for_a_viewer(self):
        html = self.page(self.user("viewer", "city:Thane", perms=("can_view_mastersheet", "can_export_mastersheet_report")))
        self.assertEqual(html.count('id="ms-download"'), 1)
        menu = html[html.index('id="ms-download"'):html.index('id="ms-actions"')]
        self.assertEqual(html.count("data-export="), menu.count("data-export="))
        for kind in ("view", "flagged", "all", "workbook"):
            self.assertIn('data-export="{}"'.format(kind), menu)
        self.assertNotIn('data-export="accounts"', html)
        self.assertNotIn('data-export="members"', html)

    def test_viewer_without_export(self):
        html = self.page(self.user("look", "city:Thane"))
        self.assertEqual(html.count("data-export="), 0)
        self.assertIn("Can export mastersheet report", html)

    def test_no_other_download_buttons(self):
        html = self.page(self.boss)
        outside = html[:html.index('id="ms-download"')] + html[html.index('id="ms-actions"'):]
        hits = [m.group(0) for m in re.finditer(r"<(button|a)[^>]*>[^<]*(Download|download|Export|export)[^<]*<", outside)]
        self.assertEqual(hits, [], "download/export buttons outside the Download menu")

    def test_csp_nonce_and_no_inline_handlers(self):
        html = self.page(self.boss)
        for tag in re.findall(r"<script\b[^>]*>", html):
            if "src=" in tag or 'type="application/json"' in tag or "application/ld+json" in tag:
                continue
            self.assertIn("nonce=", tag, tag)
        self.assertEqual(re.findall(r"\son[a-z]+\s*=", html), [])


# ---- other server checks --------------------------------------------------------------------------

class SlumScopeTests(Base):
    def test_rows_other_city_and_draw(self):
        self.client.force_login(self.user("tl", "city:Thane"))
        self.assertEqual(self.post("/mastersheet/sheet/rows/", {"slum": self.other.id}).status_code, 403)

    def test_houses_list_is_full_order(self):
        body = self.rows(start=10, length=10)
        self.assertIsNone(body["houses"])


class FormulaValueTests(SimpleTestCase):
    def test_plus_minus_at_values_are_written_as_plain_text(self):
        from mastersheet.sheet_views import workbook
        values = ["=1+1", "+HYPERLINK(1)", "-2+3", "@SUM(1)", "\t=1", " =1"]
        cols = [{"data": "v%d" % i, "title": "T%d" % i} for i in range(len(values))]
        content = workbook("x", cols, [{"v%d" % i: v for i, v in enumerate(values)}])
        ws = load_workbook(io.BytesIO(content)).active
        found = [(c.value, c.data_type) for c in ws[2]]
        self.assertEqual([t for _, t in found], ["s"] * len(values), found)
