import datetime
import json

from django.contrib.auth.models import Group

from invoices.tests.support import Case, make_city, make_slum
from mastersheet.models import ToiletConstruction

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
