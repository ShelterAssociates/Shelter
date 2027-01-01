import datetime
import json

from django.contrib.auth.models import Group
from django.utils import timezone

from invoices.tests.support import Case, make_city, make_slum
from mastersheet.models import ToiletConstruction
from master import home_insights
from mastersheet.sheet import legacy
from reports.services import autofill
from survey.models import Answer, Concept, Record

DAY = datetime.date
START, END = "2026-12-06", "2026-12-20"
IN, BEFORE, AFTER = DAY(2026, 12, 15), DAY(2026, 12, 5), DAY(2026, 12, 24)


class ReportCountsTests(Case):
    """Every column of the mastersheet report counts houses by the column's own date."""

    def setUp(self):
        super().setUp()
        for name in (str(self.city), "Thane"):
            Group.objects.get_or_create(name=name)  # the report lists only cities that have a group
        self.client.force_login(self.admin)

    def house(self, number, slum=None, **dates):
        return ToiletConstruction.objects.create(slum=slum or self.slum, household_number=number, **dates)

    def report(self, name="report_table", tag="slum", start=START, end=END, slums=None):
        body = {"tag": tag, "keys": [slum.id for slum in slums or [self.slum]], "startDate": start, "endDate": end}
        response = self.client.post("/mastersheet/{}/".format(name), json.dumps(body), content_type="application/json",
                                    HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_each_phase_is_counted_by_its_own_date(self):
        self.house("1", agreement_date=BEFORE, phase_one_material_date=BEFORE, phase_two_material_date=IN)
        self.house("2", agreement_date=IN, phase_one_material_date=IN, phase_two_material_date=AFTER)
        self.house("3", agreement_date=IN, phase_one_material_date=BEFORE, phase_two_material_date=BEFORE,
                   phase_three_material_date=IN, septic_tank_date=IN, completion_date=AFTER)
        row, = self.report()
        self.assertEqual([row.get(key) for key in ("total_ad", "total_p1", "total_p2", "total_p3", "total_st", "total_c")],
                         [2, 1, 1, 1, 1, None])
        row, = self.report("report_table_accounts")
        self.assertEqual([row.get("total_date_phase_{}".format(phase)) for phase in (1, 2, 3)], [1, 1, 1])

    def test_a_house_with_only_a_later_phase_in_the_period_is_listed(self):
        self.house("1", phase_one_material_date=BEFORE, phase_three_material_date=IN)
        row, = self.report()
        self.assertEqual((row["level"], row["total_p3"], row.get("total_p1")), (str(self.slum.name), 1, None))

    def test_first_and_last_day_count_and_no_dates_means_everything(self):
        self.house("1", phase_two_material_date=DAY(2026, 12, 6))
        self.house("2", phase_two_material_date=DAY(2026, 12, 20))
        self.house("3", phase_two_material_date=DAY(2020, 1, 1))
        self.assertEqual(self.report()[0]["total_p2"], 2)
        self.assertGreaterEqual(self.report(start="2001-01-01", end="2026-12-31")[0]["total_p2"], 3)
        self.assertGreaterEqual(self.report(start=None, end=None)[0]["total_p2"], 1)

    def test_cancelled_and_written_off_houses(self):
        self.house("1", phase_one_material_date=IN, phase_two_material_date=IN, agreement_cancelled=True)
        self.house("2", phase_one_material_date=IN, phase_two_material_date=IN, status="7")
        self.house("3", phase_one_material_date=IN, phase_two_material_date=IN)
        row, = self.report()
        self.assertEqual((row["total_p1"], row["total_p2"], row["write_off_cases"]), (1, 1, 1))

    def write_off(self, number, uuid, written_off_on=None, **fields):
        """A write-off from AVNI, with its entry in the copy."""
        record = Record.objects.create(provider="avni", kind="program_encounter", external_id=uuid, slum=self.slum)
        question, _ = Concept.objects.get_or_create(key="written-off-on", defaults={"name": "Date material written off"})
        if written_off_on is not None:      # as AVNI keeps a day: midnight in India
            moment = timezone.make_aware(datetime.datetime.combine(written_off_on, datetime.time()))
            Answer.objects.create(record=record, question=question, value_date=moment, value_text=moment.isoformat())
        return self.house(number, **dict(fields, status="7", written_off_uuid=uuid, agreement_cancelled=False))

    def test_a_write_off_without_a_phase_one_date_counts_on_its_write_off_date(self):
        self.write_off("1", "e-1", DAY(2026, 12, 20), septic_tank_date=BEFORE)
        self.write_off("2", "e-2", AFTER)
        self.write_off("3", "e-3")                                              # no date at all
        self.write_off("4", "e-4", IN, phase_one_material_date=BEFORE)          # its phase one date counts
        self.house("5", status="7")                                             # an old one without a date, as before
        self.assertEqual(self.report()[0]["write_off_cases"], 1)
        self.assertEqual(self.report(start="2026-12-21", end="2026-12-31")[0]["write_off_cases"], 1)
        self.assertEqual(self.report(start="2026-12-01", end="2026-12-05")[0]["write_off_cases"], 1)
        self.assertEqual(self.report(start="2001-01-01", end="2026-12-31")[0]["write_off_cases"], 3)

    def test_every_reader_shows_a_new_write_off_as_it_shows_an_old_one(self):
        other = make_slum(self.city, name="Bhim Nagar", code="BN9")
        dates = {"agreement_date": IN, "phase_one_material_date": IN, "phase_two_material_date": IN, "agreement_cancelled": False}
        self.house("1", slum=other, status="7", **dates)
        self.write_off("1", "e-1", AFTER, **dates)

        def without_names(rows):
            return [{key: value for key, value in row.items() if key not in ("level", "level_id")} for row in rows]

        for name in ("report_table", "report_table_accounts"):
            self.assertEqual(without_names(self.report(name)), without_names(self.report(name, slums=[other])))
        self.assertEqual(self.report()[0]["write_off_cases"], 1)
        shown = [{key: value for key, value in legacy.toilet_rows(slum.id)["1"].items() if key not in ("id", "slum", "slum__name")}
                 for slum in (self.slum, other)]
        # A written-off house is never late; only the old ones keep the colour the old page always gave them.
        self.assertEqual([row.pop("delay_flag") for row in shown], ["", "#aaf9a4"])
        self.assertEqual(shown[0], shown[1])
        self.assertEqual(shown[0]["status"], "Written-off")
        for slum in (self.slum, other):
            figures, notes = autofill.SlumRecords(slum.id).count(["1"], BEFORE, AFTER)
            self.assertEqual((notes["written_off"], figures["agreements"], figures["material"]), (1, 0, 0))
        rows = ToiletConstruction.objects.filter(slum__in=(self.slum, other))
        part = home_insights.after([], [home_insights.Toilet(1, row.status, *[None] * 8) for row in rows], {1: "Pune"})
        self.assertEqual((part["agreements"], part["cancelled_total"]), (2, 0))

    def test_periods_add_up(self):
        for number, day in enumerate((4, 9, 14, 19, 24), start=1):
            self.house(str(number), phase_one_material_date=DAY(2026, 12, 1), phase_two_material_date=DAY(2026, 12, day))
        halves = [self.report(start="2026-12-01", end="2026-12-14")[0]["total_p2"],
                  self.report(start="2026-12-15", end="2026-12-28")[0]["total_p2"]]
        self.assertEqual((halves, self.report(start="2026-12-01", end="2026-12-28")[0]["total_p2"]), ([3, 2], 5))

    def test_city_row_is_the_sum_of_its_slums(self):
        other = make_slum(self.city, name="Bhim Nagar", code="BN9")
        far = make_slum(make_city("Thane"), name="Far", code="FR9")
        self.house("1", phase_three_material_date=IN)
        self.house("1", slum=other, phase_three_material_date=IN)
        self.house("1", slum=far, phase_three_material_date=IN)
        slums = [self.slum, other, far]
        self.assertEqual(sorted(row["total_p3"] for row in self.report(slums=slums)), [1, 1, 1])
        self.assertEqual(sorted(row["total_p3"] for row in self.report(tag="city", slums=slums)), [1, 2])
