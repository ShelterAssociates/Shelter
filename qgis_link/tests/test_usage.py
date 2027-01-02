import io
from datetime import datetime, timedelta

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from openpyxl import load_workbook

from avni.tests.support import make_city, make_slum
from graphs.models import HouseholdData
from notification.models import JobRequest
from qgis_link import activity, usage, workbook
from qgis_link.models import Activity, ChangeRequest, Download, Laptop, LatestRequest, UsageMonth
from qgis_link.tests.support import make_person, only_own_tables, signed_in

USAGE = "/qgis/api/usage/"
MARKERS = ("Marker Head Name", "9876501234", "123412341234", "marker comment")


def noon(day):
    return timezone.make_aware(datetime(day.year, day.month, day.day, 12))


@override_settings(QGIS_ENABLED=True, QGIS_USAGE_MONTHS=12)
class UsageCase(TestCase):
    def setUp(self):
        self.city = make_city("Thane")
        self.slum = make_slum(self.city)
        self.asha, self.ravi = make_person("asha.gis"), make_person("ravi.gis")
        self.sign_in, self.headers = signed_in(self.asha)
        self.now = timezone.now()
        self.today = timezone.localtime(self.now).date()
        self.all = usage.Filters()

    def line(self, kind, user=None, days=0, slum=None, detail=None):
        return activity.note(kind, user or self.asha, slum=slum, detail=detail, happened_on=self.now - timedelta(days=days))

    def download(self, slum=None, kind="data", rows=10, personal=False, days=0, sign_in=None):
        slum = slum or self.slum
        return Download.objects.create(sign_in=sign_in or self.sign_in, slum=slum, slum_name=slum.name, kind=kind, rows=rows,
                                       groups=["rhs"] if kind == "data" else [], has_personal=personal,
                                       created_on=self.now - timedelta(days=days))

    def change(self, state, days=0):
        return ChangeRequest.objects.create(
            user=self.asha, username="asha.gis", slum=self.slum, house_no="1", group="rhs", column_key="k", column_title="K",
            old_value="marker comment", new_value="b", reason="r", sent_on=self.now - timedelta(days=days), state=state)


class PanelTests(UsageCase):
    def fill(self):
        self.line("sign_in")
        self.line("check", self.ravi, days=3)
        self.line("sign_in", make_person("meera.gis"), days=20)
        make_person("old.gis")
        make_person("left.gis", is_active=False)
        self.line("sign_in", make_person("late.gis"), days=45)
        self.line("refused", detail={"why": "wrong_password"})
        self.line("download", slum=self.slum, detail={"what": "data", "groups": ["rhs"], "rows": 10, "personal": False})
        self.line("open_slum", self.ravi, days=3, slum=self.slum)
        self.download()
        self.download(kind="houses", rows=50)
        self.download(rows=5, personal=True)
        Laptop.objects.create(user=self.ravi, machine_digest="x", name="New", state="waiting", asked_on=self.now)
        for state in ("waiting", "data_changed", "accepted", "done", "refused", "withdrawn"):
            self.change(state)
        for status in ("done", "failed"):
            LatestRequest.objects.create(sign_in=self.sign_in, slum_ids=[self.slum.pk], created_on=self.now,
                                         job_request=JobRequest.objects.create(job_key="qgis_latest", status=status))

    def test_overview_figures(self):
        self.fill()
        self.assertEqual(usage.overview(self.all, self.now), {
            "active_today": 1, "active_7": 2, "active_30": 3, "laptops_waiting": 1, "slums_downloaded": 1,
            "rows_downloaded": 15, "latest_runs": 2, "latest_failed": 1, "changes_waiting": 2, "changes_accepted": 2,
            "changes_refused": 1, "refused_sign_ins": 1, "personal_downloads": 1, "quiet_people": ["late.gis", "old.gis"]})

    def test_figures_use_no_sql_newer_than_the_server(self):
        """Production has PostgreSQL 9.3; FILTER (WHERE ...) and WITH ORDINALITY came with 9.4."""
        self.fill()
        with CaptureQueriesContext(connection) as queries:
            for filters in (self.all, self.all._replace(city_id=self.city.pk)):
                usage.overview(filters, self.now)
                usage.in_use(filters)
        self.assertNotRegex(" ".join(query["sql"] for query in queries), r"FILTER \(|ORDINALITY")

    def test_query_count_is_fixed(self):
        self.fill()

        def count():
            with CaptureQueriesContext(connection) as queries:
                usage.overview(self.all, self.now)
                usage.in_use(self.all)
                [usage.sentence(line) for line in usage.lines(self.all)]
            return len(queries)
        before = count()
        for number in range(5):
            slum = make_slum(self.city, name="Slum {}".format(number), code="S{}".format(number))
            person = make_person("person{}".format(number))
            sign_in, _ = signed_in(person, "PC-{}".format(number))
            self.line("download", person, slum=slum, detail={"rows": 1})
            self.download(slum=slum, sign_in=sign_in)
        self.assertEqual(count(), before)
        self.assertLessEqual(before, 15)

    def test_filters(self):
        self.fill()
        pune = make_slum(make_city("Pune"), name="Janata Nagar", code="JN1")
        self.line("download", days=2, slum=pune, detail={"rows": 3})
        found = usage.lines(usage.Filters(city_id=pune.electoral_ward.administrative_ward.city_id))
        self.assertEqual([line.slum for line in found], [pune])
        self.assertEqual({line.username for line in usage.lines(usage.Filters(user_id=self.ravi.pk))}, {"ravi.gis"})
        self.assertEqual({line.kind for line in usage.lines(usage.Filters(kind="check"))}, {"check"})
        three_days_ago = self.today - timedelta(days=3)
        self.assertEqual(usage.lines(usage.Filters(start=three_days_ago, end=three_days_ago)).count(), 2)
        self.assertEqual(usage.overview(usage.Filters(city_id=self.city.pk), self.now)["active_30"], 2)

    def test_in_use(self):
        self.fill()
        found = usage.in_use(self.all)
        self.assertEqual([(row["name"], row["people"]) for row in found["cities"]], [("Thane", 2)])
        self.assertEqual([(row["name"], row["city"], row["people"]) for row in found["slums"]], [(self.slum.name, "Thane", 2)])
        self.assertEqual([(row["key"], row["people"]) for row in found["groups"]], [("rhs", 1)])

    def test_every_kind_has_a_sentence(self):
        for kind, _ in activity.KINDS:
            self.assertTrue(usage.sentence(self.line(kind)), kind)
            self.assertIn(kind, usage.WORDS)

    def test_sentences_name_no_key_and_no_empty_profile(self):
        register = usage.group_titles()["rhs"]
        for kind, detail, expected in (
                ("sharing", {"profile": "", "act": "checks", "changed": 3}, "Changed which data checks are shown (3 checks)"),
                ("sharing", {"profile": "GIS", "act": "made"}, "Sharing profile GIS: made"),
                ("laptop", {"state": "limit_lifted"}, "The daily limit of slums was lifted for that day"),
                ("sign_out", {}, "Signed out"), ("sign_out", {"by": "manager"}, "Was signed out by an administrator"),
                ("refused", {"why": "other_machine"}, "Refused: sign-in used on another computer, so it was ended"),
                ("download", {"what": "data", "groups": ["rhs", "gone"], "rows": 2},
                 "Downloaded household data of a slum that is no longer listed, 2 rows ({}, gone)".format(register))):
            self.assertEqual(usage.sentence(self.line(kind, detail=detail)), expected)
        self.assertNotEqual(register, "rhs")

    def test_sentences_say_who_decided_and_where(self):
        names, by = usage.usernames(), {"by": self.ravi.pk}
        until = timezone.make_aware(datetime(2027, 1, 1, 0, 2)).isoformat()
        for kind, detail, expected in (
                ("change", dict(by, request=7, state="accepted"), "Change request 7 in {}: accepted by ravi.gis"),
                ("change", {"request": 7, "state": "refused", "by": 0}, "Change request 7 in {}: refused by the data team"),
                ("change", {"request": 7, "state": "waiting"}, "Change request 7 in {}: sent"),
                ("report", dict(by, report=3, status="fixed"), "Problem report 3 in {}: answered by ravi.gis, fixed"),
                ("access", dict(by, until=until), "Sending changes was switched on by ravi.gis until 1 Jan 2027, 12:02 AM"),
                ("access", dict(by, ended=True), "Sending changes was switched off by ravi.gis"),
                ("laptop", dict(by, state="approved"), "Laptop approved by ravi.gis"),
                ("laptop", {"state": "approved"}, "Laptop approved"),
                ("sharing", dict(by, profile="GIS", act="given"), "Sharing profile GIS: given by ravi.gis"),
                ("release", {"version": "1.1.0", "stage": "everyone"}, "Plugin version 1.1.0 offered to everyone"),
                ("latest", {"slums": 1}, "Asked for the latest field data of {}"),
                ("tool", {"tool": "find"}, "Used the tool: find a house, {}")):
            self.assertEqual(usage.sentence(self.line(kind, slum=self.slum, detail=detail), names), expected.format(self.slum.name))
        self.assertEqual(usage.sentence(self.line("latest", detail={"slums": 3}), names), "Asked for the latest field data of 3 slums")

    def test_person_page_facts(self):
        self.change("waiting")
        found = usage.person(self.asha, self.now)
        self.assertEqual((found["cities"], found["profile"], found["access"]), (["Thane"], "Test profile", None))
        self.assertEqual((found["laptops"].count(), found["sign_ins"].count(), found["requests"].count()), (1, 1, 1))

    def test_excel_equals_the_screen(self):
        self.fill()
        name, content, _ = workbook.usage_workbook(self.all, self.now)
        book = load_workbook(io.BytesIO(content))
        self.assertEqual(book.sheetnames, ["Overview", "Cities", "Slums", "Data groups", "Lines"])
        figures = usage.overview(self.all, self.now)
        shown = {row[0].value: row[1].value for row in book["Overview"].iter_rows(min_row=2)}
        for key, title in usage.OVERVIEW_TITLES:
            self.assertEqual(shown[title], ", ".join(figures[key]) if key == "quiet_people" else figures[key], key)
        self.assertEqual([row[4].value for row in book["Lines"].iter_rows(min_row=2)],
                         [usage.sentence(line) for line in usage.lines(self.all)])
        self.assertTrue(name.endswith(".xlsx"))

    def test_excel_cannot_start_a_formula(self):
        for start in ("=", "+", "-", "@", "\t"):
            Activity.objects.create(username=start + "cmd", laptop_name=start + "1+1", kind="sign_in",
                                    happened_on=self.now, received_on=self.now)
        _, content, _ = workbook.usage_workbook(self.all, self.now)
        for page in load_workbook(io.BytesIO(content)):
            for row in page.iter_rows():
                for cell in row:
                    self.assertNotEqual(cell.data_type, "f")
                    self.assertFalse(str(cell.value or "").startswith(("=", "+", "-", "@", "\t")), cell.value)

    def test_no_personal_value_in_the_log(self):
        HouseholdData.objects.create(household_number="1", slum=self.slum, city=self.city, submission_date=self.now, rhs_data={
            "group_og5bx85/Full_name_of_the_head_of_the_household": MARKERS[0],
            "group_el9cl08/Enter_the_10_digit_mobile_number": MARKERS[1], "group_el9cl08/Aadhar_number": MARKERS[2]})
        self.fill()
        _, content, _ = workbook.usage_workbook(self.all, self.now)
        cells = " ".join(str(cell.value) for page in load_workbook(io.BytesIO(content)) for row in page.iter_rows() for cell in row)
        logged = " ".join(str(line.detail) for line in Activity.objects.all())
        for marker in MARKERS:
            self.assertNotIn(marker, cells)
            self.assertNotIn(marker, logged)


class PluginLineTests(UsageCase):
    def send(self, items, status=204):
        answer = self.client.post(USAGE, items, content_type="application/json", **self.headers)
        self.assertEqual(answer.status_code, status)
        return Activity.objects.filter(source="plugin")

    def opened(self, days=0, **fields):
        return dict({"kind": "open_slum", "slum_id": self.slum.pk, "tool": "", "day": (self.today - timedelta(days=days)).isoformat()},
                    **fields)

    def test_plugin_cannot_report_for_someone_else(self):
        with only_own_tables():
            lines = self.send([self.opened(user="ravi.gis", username="ravi.gis", user_id=self.ravi.pk)])
        line = lines.get()
        self.assertEqual((line.user, line.username, line.laptop_name, line.city), (self.asha, "asha.gis", "GIS-PC-1", self.city))

    def test_same_day_line_is_kept_once(self):
        tool = {"kind": "tool", "slum_id": None, "tool": "find", "day": self.today.isoformat()}
        self.send([self.opened(), self.opened(), self.opened(days=1), tool, tool])
        self.assertEqual(self.send([self.opened(), self.opened(days=1), tool, dict(tool, tool="guide")]).count(), 4)

    def test_late_lines_are_marked(self):
        line = self.send([self.opened(days=2)]).get()
        self.assertEqual(timezone.localtime(line.happened_on).date(), self.today - timedelta(days=2))
        self.assertTrue(usage.sentence(line).endswith("(sent later)"))

    def test_wrong_lines_are_dropped(self):
        pune = make_slum(make_city("Pune"), name="Janata Nagar", code="JN1")
        lines = self.send([
            self.opened(days=15), self.opened(days=-1), self.opened(day="yesterday"), self.opened(slum_id=pune.pk),
            self.opened(slum_id=None), self.opened(slum_id=999999), self.opened(kind="sign_in"), self.opened(kind="access"),
            {"kind": "tool", "tool": "=cmd", "day": self.today.isoformat()}, "text", None, 5, [], self.opened(days=14),
        ])
        self.assertEqual(lines.count(), 1)

    def test_at_most_500_lines(self):
        self.send([self.opened()] * 501, status=400)
        self.send({"kind": "open_slum"}, status=400)
        self.assertEqual(self.send([self.opened()] * 500).count(), 1)


class ClearTests(UsageCase):
    def test_old_lines_become_totals_and_change_lines_stay(self):
        old = noon(usage.months_back(self.today, 14))
        for kind in ("sign_in", "sign_in", "download", "change", "access"):
            activity.note(kind, self.asha, slum=self.slum if kind == "download" else None, happened_on=old)
        kept = activity.note("sign_in", self.asha, happened_on=noon(usage.months_back(self.today, 12)))
        with only_own_tables():
            self.assertEqual(usage.clear_old(self.now), 3)
            self.assertEqual(usage.clear_old(self.now), 0)
        self.assertEqual(sorted(Activity.objects.values_list("kind", flat=True)), ["access", "change", "sign_in"])
        self.assertTrue(Activity.objects.filter(pk=kept.pk).exists())
        self.assertEqual(sorted(UsageMonth.objects.values_list("kind", "city_id", "count")),
                         [("download", self.city.pk, 1), ("sign_in", None, 2)])

    def test_a_later_line_of_a_cleared_month_is_added_to_its_total(self):
        old = noon(usage.months_back(self.today, 14))
        for _ in range(2):
            activity.note("sign_in", self.asha, happened_on=old)
            usage.clear_old(self.now)
        self.assertEqual(UsageMonth.objects.get().count, 2)
