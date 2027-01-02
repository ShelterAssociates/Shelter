"""Get latest: the checks before a sync is queued, and what the plugin is told while it runs. AVNI is never called."""

from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from avni.jobs import manual_sync
from avni.tests.support import located, location_of, make_city, make_slum
from notification.models import JobRequest, JobRun
from notification.services import registry
from qgis_link import jobs, latest
from qgis_link.models import Activity, LatestRequest
from qgis_link.tests.support import make_person, make_profile, signed_in
from survey.models import Record

LATEST = "/qgis/api/latest/"


@override_settings(QGIS_ENABLED=True, QGIS_LATEST_MAX_SLUMS=2)
class LatestCase(TestCase):
    def setUp(self):
        self.city = make_city("Thane")
        self.first, self.second = (located(make_slum(self.city, name="Slum " + code, code=code)) for code in ("A1", "B1"))
        self.profile = make_profile(name="GIS", may_get_latest=True, latest_gap_minutes=60, latest_daily_limit=3)
        self.asha = make_person("asha.gis", profile=self.profile)
        self.sign_in, self.headers = signed_in(self.asha)
        self.now = timezone.now()
        evening = mock.patch("monitoring.services.pull.nightly_close", return_value=False)
        evening.start()
        self.addCleanup(evening.stop)

    def refusal(self, slums, sign_in=None, now=None):
        with self.assertRaises(latest.Refused) as caught:
            latest.ask(sign_in or self.sign_in, [slum.pk for slum in slums], now or self.now)
        return caught.exception

    def post(self, slum_ids):
        return self.client.post(LATEST, {"slum_ids": slum_ids}, content_type="application/json", **self.headers)


class AskTests(LatestCase):
    def test_ask_queues_one_job_with_the_right_params(self):
        with mock.patch("notification.services.queue.enqueue",
                        return_value=JobRequest.objects.create(job_key=latest.JOB)) as enqueue:
            latest.ask(self.sign_in, [self.second.pk, self.first.pk, self.first.pk], self.now)
        (key, params, user), extra = enqueue.call_args
        yesterday = timezone.localtime(self.now).date() - timedelta(days=1)
        self.assertEqual((key, user), ("qgis_latest", self.asha))
        self.assertEqual(params, {"from_date": yesterday.isoformat(), "subject_types": list(manual_sync.HOUSEHOLD_SUBJECT_TYPES),
                                  "locations": [location_of(self.first), location_of(self.second)]})
        self.assertEqual(extra["dedupe_key"], "qgis_latest:{},{}".format(self.first.pk, self.second.pk))
        self.assertEqual(LatestRequest.objects.get().slum_ids, [self.first.pk, self.second.pk])
        self.assertEqual(Activity.objects.get(kind="latest").detail["slums"], 2)

    def test_the_route_answers_202(self):
        answer = self.post([self.first.pk])
        self.assertEqual((answer.status_code, answer.json()), (202, {"id": LatestRequest.objects.get().pk}))

    def test_refusals(self):
        third = make_slum(self.city, name="Slum C1", code="C1")
        self.assertEqual(self.refusal([third]).kind, "not_mapped")
        self.assertEqual(self.refusal([self.first, self.second, third]).kind, "too_many_slums")
        latest.ask(self.sign_in, [self.first.pk], self.now)
        JobRequest.objects.update(status="done")
        again = self.refusal([self.first, self.second], now=self.now + timedelta(minutes=10))
        self.assertEqual((again.kind, again.again_at), ("too_soon", self.now + timedelta(minutes=60)))
        self.profile.may_get_latest = False
        self.profile.save()
        self.assertEqual(self.refusal([self.second]).kind, "not_allowed_latest")
        answer = self.post([self.second.pk])
        self.assertEqual((answer.status_code, answer.json()), (429, {"error": "not_allowed_latest", "again_at": None}))

    def test_daily_limit(self):
        self.profile.latest_daily_limit = 1
        self.profile.save()
        latest.ask(self.sign_in, [self.first.pk], self.now)
        refused = self.refusal([self.second])
        self.assertEqual(refused.kind, "daily_limit")
        self.assertEqual(timezone.localtime(refused.again_at).strftime("%H:%M"), "00:00")

    def test_refused_while_the_nightly_sync_runs(self):
        JobRun.objects.create(job_key="avni_daily_sync", status="running")
        self.assertEqual(self.refusal([self.first]).kind, "night_sync")

    def test_same_slums_twice_share_one_run(self):
        ravi, _ = signed_in(make_person("ravi.gis", profile=self.profile), "GIS-PC-2")
        latest.ask(self.sign_in, [self.first.pk, self.second.pk], self.now)
        latest.ask(ravi, [self.second.pk, self.first.pk], self.now)
        self.assertEqual((JobRequest.objects.count(), LatestRequest.objects.count()), (1, 2))

    def test_a_failed_run_may_be_asked_for_again(self):
        latest.ask(self.sign_in, [self.first.pk], self.now)
        JobRequest.objects.update(status="failed")
        latest.ask(self.sign_in, [self.first.pk], self.now)
        self.assertEqual(JobRequest.objects.count(), 2)

    def test_other_city_and_wrong_bodies_are_refused(self):
        pune = located(make_slum(make_city("Pune"), name="Janata Nagar", code="P1"))
        self.assertEqual(self.post([self.first.pk, pune.pk]).status_code, 403)
        self.assertEqual(self.post([999999]).status_code, 404)
        for wrong in ([], "12", [True], ["1"], [None], [2 ** 40], None):
            self.assertEqual(self.post(wrong).status_code, 400, wrong)
        self.assertEqual(JobRequest.objects.count(), 0)


class JobTests(LatestCase):
    def test_job_calls_only_the_two_existing_syncs(self):
        params, recorder = {"locations": ["loc-A1"]}, object()
        with mock.patch.object(manual_sync, "rhs_sync") as rhs, mock.patch.object(manual_sync, "household_encounter_sync") as visits:
            registry.resolve("qgis_latest")(recorder, params)
        self.assertIs(registry.resolve("qgis_latest"), jobs.latest)
        rhs.assert_called_once_with(recorder, params)
        visits.assert_called_once_with(recorder, params)

    def progress(self, pk, headers=None):
        return self.client.get("{}{}/".format(LATEST, pk), **(headers or self.headers))

    def test_progress_reads_the_job_run(self):
        asked = latest.ask(self.sign_in, [self.first.pk, self.second.pk], self.now)
        for status, state in (("queued", "waiting"), ("running", "running"), ("failed", "failed"), ("cancelled", "failed")):
            JobRequest.objects.update(status=status)
            self.assertEqual(self.progress(asked.pk).json(), {"state": state, "synced_on": None, "changed": {}})
        run = JobRun.objects.create(job_key="qgis_latest", status="success", started_on=self.now,
                                    finished_on=self.now + timedelta(minutes=4))
        for number, minutes in (("1", 1), ("2", 2), ("3", -5), ("4", 9)):
            Record.objects.create(provider="avni", kind="encounter", external_id="visit-" + number, slum=self.first,
                                  synced_on=self.now + timedelta(minutes=minutes))
        JobRequest.objects.update(status="done", job_run=run)
        done = self.progress(asked.pk).json()
        self.assertEqual((done["state"], done["changed"]), ("done", {str(self.first.pk): 2, str(self.second.pk): 0}))
        self.assertTrue(done["synced_on"].endswith("+05:30"))

    def test_progress_is_own_only(self):
        asked = latest.ask(self.sign_in, [self.first.pk], self.now)
        _, headers = signed_in(make_person("ravi.gis", profile=self.profile), "GIS-PC-2")
        self.assertEqual(self.progress(asked.pk, headers).status_code, 404)

    def test_recent_reads_a_fixed_number_of_queries(self):
        for slum in (self.first, self.second):
            latest.ask(self.sign_in, [slum.pk], self.now)
        with self.assertNumQueries(2):
            rows = latest.recent(10)
        self.assertEqual([(row["username"], row["state"]) for row in rows], [("asha.gis", "waiting")] * 2)
        self.assertEqual(rows[0]["slums"], [self.second.name])
