from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from qgis_link import reports
from qgis_link.answers import Refused
from qgis_link.models import Activity, ProblemReport
from qgis_link.tests.support import make_person, only_own_tables, signed_in

REPORTS = "/qgis/api/reports/"


@override_settings(QGIS_ENABLED=True)
class ReportTests(TestCase):
    def setUp(self):
        self.slum = make_slum(make_city("Thane"))
        self.asha = make_person("asha.gis")
        self.reviewer = make_person("data.team", profile=False, permissions=("qgis_link.can_review_qgis_data",))
        self.sign_in, self.headers = signed_in(self.asha)

    def post(self, **fields):
        body = dict({"slum_id": self.slum.pk, "house_number": "0035", "kind": "answer", "column_key": "Date_of_survey",
                     "note": "Wrong <b>date</b>"}, **fields)
        return self.client.post(REPORTS, body, content_type="application/json", **self.headers)

    def test_send_and_list_a_report(self):
        with only_own_tables():
            answer = self.post()
        report = ProblemReport.objects.get()
        self.assertEqual((answer.status_code, answer.json()), (201, {"id": report.pk, "status": "open"}))
        self.assertEqual((report.house_number, report.sent_by), ("35", self.asha))
        row = self.client.get(REPORTS, **self.headers).json()[0]
        self.assertEqual(set(row), {"id", "slum_id", "slum_name", "house_number", "kind", "column_key", "note", "status",
                                    "answer", "sent_on", "answered_on"})
        self.assertEqual((row["slum_name"], row["note"], row["answered_on"]), (self.slum.name, "Wrong <b>date</b>", None))

    @override_settings(QGIS_REPORTS_A_DAY=2)
    def test_day_limit_of_reports(self):
        ravi = make_person("ravi.gis")
        ProblemReport.objects.create(slum=self.slum, kind="other", sent_by=self.asha, sent_on=timezone.now() - timedelta(days=1))
        ProblemReport.objects.create(slum=self.slum, kind="other", sent_by=ravi, sent_on=timezone.now())
        self.assertEqual([self.post().status_code for _ in range(2)], [201, 201])
        answer = self.post()
        self.assertEqual((answer.status_code, answer.json()), (429, {"error": "enough_reports"}))
        self.assertEqual(ProblemReport.objects.filter(sent_by=self.asha).count(), 3)

    def test_answer_reaches_the_plugin(self):
        self.post()
        reports.answer(ProblemReport.objects.get(), self.reviewer, "fixed", "Corrected in AVNI", timezone.now())
        row = self.client.get(REPORTS, **self.headers).json()[0]
        self.assertEqual((row["status"], row["answer"]), ("fixed", "Corrected in AVNI"))
        self.assertTrue(row["answered_on"])

    def test_only_own_reports_are_listed(self):
        self.post()
        _, headers = signed_in(make_person("ravi.gis"), "GIS-PC-2")
        self.assertEqual(self.client.get(REPORTS, **headers).json(), [])

    def test_report_for_a_slum_outside_my_cities_is_refused(self):
        pune = make_slum(make_city("Pune"), name="Janata Nagar", code="JN1")
        answer = self.post(slum_id=pune.pk)
        self.assertEqual((answer.status_code, answer.json()), (403, {"error": "not_allowed"}))
        self.assertEqual(self.post(slum_id=999999).status_code, 404)

    def test_wrong_bodies_are_bad_requests(self):
        for fields in ({"kind": "nonsense"}, {"kind": None}, {"slum_id": "12"}, {"note": "x" * 1001}, {"note": ["x"]},
                       {"house_number": "x" * 61}):
            answer = self.post(**fields)
            self.assertEqual((answer.status_code, answer.json()), (400, {"error": "bad_request"}), fields)
        for body in ("[]", "{", "null", "[" * 5000):
            answer = self.client.post(REPORTS, body, content_type="application/json", **self.headers)
            self.assertEqual(answer.status_code, 400, body[:5])
        self.assertEqual(ProblemReport.objects.count(), 0)

    def test_characters_the_database_refuses_do_not_break_the_route(self):
        self.assertEqual(self.post(note="a\x00b").status_code, 201)
        self.assertEqual(ProblemReport.objects.get().note, "ab")
        broken = '{"slum_id": %d, "kind": "other", "note": "\\ud800"}' % self.slum.pk
        answer = self.client.post(REPORTS, broken, content_type="application/json", **self.headers)
        self.assertEqual(answer.status_code, 400)

    def test_only_a_reviewer_of_that_city_answers(self):
        self.post()
        elsewhere = make_person("data.pune", cities=("Pune",), profile=False, permissions=("qgis_link.can_review_qgis_data",))
        for person in (self.asha, elsewhere):
            with self.assertRaises(Refused):
                reports.answer(ProblemReport.objects.get(), person, "fixed", "", timezone.now())

    def test_usage_lines_hold_no_note(self):
        self.post()
        report = ProblemReport.objects.get()
        reports.answer(report, self.reviewer, "not_a_problem", "Looks right", timezone.now() + timedelta(hours=1))
        self.assertEqual([line.detail for line in Activity.objects.filter(kind="report").order_by("pk")],
                         [{"report": report.pk, "status": "open"},
                          {"report": report.pk, "status": "not_a_problem", "by": self.reviewer.pk}])
