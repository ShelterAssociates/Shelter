import datetime
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from monitoring import jobs
from monitoring.models import TeamCity
from monitoring.services import pull
from monitoring.tests.support import DAY, NOW, ListCase, at, monitoring_visit
from notification.models import JobRequest, JobRun, JobStep
from notification.services import queue, registry, reporting
from survey.models import SlumAlias

NOON = at(2026, 12, 20, 12, 0)


class PullCase(ListCase):
    def setUp(self):
        super().setUp()
        self.client.login(username="data", password="pw")
        SlumAlias.objects.create(slum=self.slum, provider="avni", external_id="loc-1", is_primary=True)

    def post(self, city=None, client=None):
        return (client or self.client).post(reverse("monitoring:sync_json", args=[(city or self.city).id]))

    def queued(self, status="queued", city=None, **fields):
        return JobRequest.objects.create(job_key=pull.JOB, params={"city_id": (city or self.city).id}, status=status,
                                         dedupe_key=pull.key_of(city or self.city), **fields)


class QueueTests(PullCase):
    def test_a_post_queues_one_request_for_the_city_and_runs_no_avni_call(self):
        with mock.patch("monitoring.jobs.manual_sync.household_encounter_sync") as sync:
            response = self.post()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["state"], "queued")
        sync.assert_not_called()
        row = JobRequest.objects.get()
        self.assertEqual((row.job_key, row.status, row.params, row.requested_by.username),
                         ("monitoring_sync", "queued", {"city_id": self.city.id}, "data"))

    def test_the_job_is_registered(self):
        self.assertTrue(callable(registry.resolve("monitoring_sync")))

    def test_get_is_refused_and_csrf_is_required(self):
        self.assertEqual(self.client.get(reverse("monitoring:sync_json", args=[self.city.id])).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        strict.login(username="data", password="pw")
        self.assertEqual(self.post(client=strict).status_code, 403)
        self.assertEqual(JobRequest.objects.count(), 0)

    def test_a_waiting_or_running_request_blocks_a_second_with_a_plain_message(self):
        self.assertEqual(self.post().status_code, 202)
        again = self.post()
        self.assertEqual(again.status_code, 409)
        self.assertIn("already queued", again.json()["error"])
        self.assertIn("this city", again.json()["error"])
        self.assertEqual(JobRequest.objects.count(), 1)
        JobRequest.objects.update(status="running", started_on=timezone.now())
        self.assertIn("already running", self.post().json()["error"])

    def test_one_at_a_time_overall_other_city_is_blocked_too(self):
        other = make_city("Pune")
        self.queued(city=other)
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assertIn("another city", response.json()["error"])

    def test_an_old_stuck_queued_request_does_not_block_for_ever(self):
        row = self.queued()
        JobRequest.objects.filter(pk=row.pk).update(created_on=timezone.now() - datetime.timedelta(hours=5))
        self.assertEqual(self.post().status_code, 202)

    def test_cooldown_after_a_finished_sync_then_allowed(self):
        self.queued("done", finished_on=timezone.now() - datetime.timedelta(minutes=4))
        response = self.post()
        self.assertEqual(response.status_code, 429)
        self.assertIn("minute", response.json()["error"])
        with override_settings(MONITORING_SYNC_COOLDOWN_MINUTES=3):
            self.assertEqual(self.post().status_code, 202)

    def test_cooldown_counts_a_failed_one_and_is_per_city(self):
        other = make_city("Pune")
        self.data.groups.add(Group.objects.get_or_create(name="Pune")[0])
        self.queued("failed", finished_on=timezone.now() - datetime.timedelta(minutes=1))
        self.assertEqual(self.post().status_code, 429)
        self.assertEqual(self.post(other).status_code, 202)

    def test_not_while_the_nightly_sync_runs_or_is_about_to(self):
        JobRun.objects.create(job_key="avni_daily_sync", status="running")
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assertIn("Tonight's AVNI sync", response.json()["error"])
        JobRun.objects.all().delete()
        self.assertTrue(pull.nightly_close(at(2026, 12, 20, 21, 50)))
        self.assertFalse(pull.nightly_close(at(2026, 12, 20, 21, 40)))
        self.assertFalse(pull.nightly_close(at(2026, 12, 20, 22, 5)))
        with mock.patch("monitoring.services.pull.nightly_close", return_value=True):
            self.assertEqual(self.post().status_code, 409)
        self.assertEqual(JobRequest.objects.count(), 0)


class AllCitiesTests(PullCase):
    def post_all(self, client=None):
        return (client or self.client).post(reverse("monitoring:sync_json", args=[0]))

    def test_an_all_cities_sync_blocks_a_city_sync_and_the_other_way_round(self):
        self.assertEqual(self.post_all().status_code, 202)
        blocked = self.post()
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("all cities", blocked.json()["error"])
        JobRequest.objects.all().delete()
        self.assertEqual(self.post().status_code, 202)
        again = self.post_all()
        self.assertEqual(again.status_code, 409)
        self.assertIn("another city", again.json()["error"])

    def test_cooldown_an_all_cities_sync_covers_its_cities_but_a_city_sync_does_not_cover_all(self):
        self.queued("done", finished_on=timezone.now() - datetime.timedelta(minutes=1))
        self.assertEqual(self.post_all().status_code, 202)
        JobRequest.objects.all().delete()
        JobRequest.objects.create(job_key=pull.JOB, status="done", dedupe_key=pull.ALL_KEY, params={"city_id": 0, "city_ids": [self.city.id]},
                                  finished_on=timezone.now() - datetime.timedelta(minutes=1))
        self.assertEqual(self.post().status_code, 429)
        self.assertEqual(self.post_all().status_code, 429)
        other = make_city("Pune")
        self.assertEqual(self.post(other).status_code, 202)

    def test_guards_apply_to_all_cities_too(self):
        JobRun.objects.create(job_key="avni_daily_sync", status="running")
        self.assertEqual(self.post_all().status_code, 409)
        JobRun.objects.all().delete()
        strict = Client(enforce_csrf_checks=True)
        strict.login(username="data", password="pw")
        self.assertEqual(self.post_all(strict).status_code, 403)
        self.assertEqual(self.client.get(reverse("monitoring:sync_json", args=[0])).status_code, 405)
        self.assertEqual(Client().post(reverse("monitoring:sync_json", args=[0])).status_code, 401)
        self.assertEqual(JobRequest.objects.count(), 0)

    def test_a_team_leader_syncs_only_their_cities_and_none_without(self):
        make_city("Pune")
        leader = User.objects.create_user("lead", email="l@x.org", password="pw")
        for name in ("Team leader", "Thane"):
            leader.groups.add(Group.objects.get_or_create(name=name)[0])
        mine = Client()
        mine.login(username="lead", password="pw")
        empty = self.post_all(mine)
        self.assertEqual(empty.status_code, 404)
        self.assertIn("error", empty.json())
        TeamCity.objects.create(user=leader, city=self.city)
        self.assertEqual(self.post_all(mine).status_code, 202)
        self.assertEqual(JobRequest.objects.get().params["city_ids"], [self.city.id])

    def test_status_works_for_all_cities(self):
        url = reverse("monitoring:sync_status_json", args=[0])
        self.assertEqual(self.client.get(url).json()["state"], "idle")
        self.post_all()
        self.assertEqual(self.client.get(url).json()["state"], "queued")
        self.assertEqual(self.client.get(reverse("monitoring:sync_status_json", args=[self.city.id])).json()["state"], "queued")
        JobRequest.objects.update(status="done", finished_on=timezone.now())
        self.assertEqual(self.client.get(url).json()["state"], "done")


class AccessTests(PullCase):
    def test_signed_out_and_no_right(self):
        guest = Client()
        self.assertEqual(self.post(client=guest).status_code, 401)
        self.assertEqual(guest.get(reverse("monitoring:sync_status_json", args=[self.city.id])).status_code, 401)
        User.objects.create_user("nobody", password="pw")
        nobody = Client()
        nobody.login(username="nobody", password="pw")
        self.assertEqual(self.post(client=nobody).status_code, 403)
        self.assertEqual(nobody.get(reverse("monitoring:sync_status_json", args=[self.city.id])).status_code, 403)

    def test_a_team_leader_may_sync_their_city_only(self):
        other = make_city("Pune")
        leader = User.objects.create_user("lead", email="l@x.org", password="pw")
        for name in ("Team leader", "Thane"):
            leader.groups.add(Group.objects.get_or_create(name=name)[0])
        TeamCity.objects.create(user=leader, city=self.city)
        mine = Client()
        mine.login(username="lead", password="pw")
        self.assertEqual(self.post(client=mine).status_code, 202)
        self.assertEqual(self.post(other, client=mine).status_code, 404)
        self.assertEqual(mine.get(reverse("monitoring:sync_status_json", args=[other.id])).status_code, 404)
        self.assertEqual(JobRequest.objects.count(), 1)


class StatusTests(PullCase):
    def state(self):
        return self.client.get(reverse("monitoring:sync_status_json", args=[self.city.id])).json()

    def test_idle_queued_running(self):
        self.assertEqual(self.state()["state"], "idle")
        row = self.queued()
        body = self.state()
        self.assertEqual(body["state"], "queued")
        self.assertRegex(body["text"], r"^Queued \d\d:\d\d$")
        JobRequest.objects.filter(pk=row.pk).update(status="running", started_on=timezone.now())
        self.assertEqual(self.state()["state"], "running")

    def test_done_shows_the_time_and_new_visits(self):
        run = JobRun.objects.create(job_key=pull.JOB, status="success")
        JobStep.objects.create(run=run, name="build", status="success", extras={"new_visits": "3"})
        self.queued("done", job_run=run, finished_on=timezone.now())
        body = self.state()
        self.assertEqual(body["state"], "done")
        self.assertEqual(body["new_visits"], 3)
        self.assertRegex(body["text"], r"^Done \d\d:\d\d · Monitoring Form 3 new, Toilet construction no change$")

    def test_done_says_what_was_read_for_both_kinds(self):
        run = JobRun.objects.create(job_key=pull.JOB, status="success")
        JobStep.objects.create(run=run, name="build", status="success",
                               extras={"new_visits": 3, "changed_visits": 1, "new_toilet": 0, "changed_toilet": 2})
        self.queued("done", job_run=run, finished_on=timezone.now())
        self.assertRegex(self.state()["text"], r"^Done \d\d:\d\d · Monitoring Form 3 new and 1 changed, Toilet construction 2 changed$")

    def test_an_old_finished_request_is_not_shown(self):
        self.queued("done", finished_on=timezone.now() - datetime.timedelta(hours=3))
        self.assertEqual(self.state()["state"], "idle")

    def test_failed_says_the_plain_error_of_the_check_and_hides_other_exceptions(self):
        run = JobRun.objects.create(job_key=pull.JOB, status="failed")
        JobStep.objects.create(run=run, name="check", status="failed", error="No AVNI locations are mapped for Thane.")
        self.queued("failed", job_run=run, finished_on=timezone.now())
        self.assertEqual(self.state()["text"], "Failed: No AVNI locations are mapped for Thane.")
        JobRequest.objects.all().delete()
        run = JobRun.objects.create(job_key=pull.JOB, status="failed")
        JobStep.objects.create(run=run, name="encounters:Monitoring Form", status="failed", error="AvniError: 500 http://secret")
        self.queued("failed", job_run=run, finished_on=timezone.now())
        text = self.state()["text"]
        self.assertTrue(text.startswith("Failed: The sync did not finish"))
        self.assertNotIn("secret", text)

    def test_last_synced_comes_from_the_nightly_or_the_button(self):
        self.assertEqual(self.state()["last_synced"], "")
        run = JobRun.objects.create(job_key="avni_daily_sync", status="partial")
        JobStep.objects.create(run=run, name="household_encounters", status="success", finished_on=NOON)
        self.assertEqual(self.state()["last_synced"], "Monitoring Form 20 Dec 12:00")
        JobStep.objects.create(run=run, name="toilet_tracking", status="success", finished_on=NOON - datetime.timedelta(days=1))
        self.assertEqual(self.state()["last_synced"], "Monitoring Form 20 Dec 12:00, Toilet construction 19 Dec 12:00")


class FromDayTests(PullCase):
    """The pure rule: one day before the older of the two last good reads, at most three days back."""

    now = at(2026, 12, 20, 13, 0)

    def test_none_is_yesterday(self):
        self.assertEqual(pull.from_day(self.now, None, None), DAY(2026, 12, 19))

    def test_only_one_kind_read(self):
        self.assertEqual(pull.from_day(self.now, at(2026, 12, 19, 9, 0), None), DAY(2026, 12, 18))
        self.assertEqual(pull.from_day(self.now, None, at(2026, 12, 20, 9, 0)), DAY(2026, 12, 19))

    def test_both_uses_the_older(self):
        self.assertEqual(pull.from_day(self.now, at(2026, 12, 20, 9, 0), at(2026, 12, 18, 9, 0)), DAY(2026, 12, 17))
        self.assertEqual(pull.from_day(self.now, at(2026, 12, 19, 9, 0), at(2026, 12, 20, 9, 0)), DAY(2026, 12, 18))

    def test_never_more_than_three_days_back(self):
        self.assertEqual(pull.from_day(self.now, at(2026, 12, 1, 9, 0), at(2026, 12, 20, 9, 0)), DAY(2026, 12, 17))

    def test_naive_and_aware_times_give_the_same_day(self):
        aware = at(2026, 12, 19, 10, 0)
        naive = datetime.datetime(2026, 12, 19, 10, 0)
        self.assertEqual(pull.from_day(self.now, aware, None), pull.from_day(self.now.replace(tzinfo=None), naive, None))

    def test_days_are_local_ist_days(self):
        late = datetime.datetime(2026, 12, 19, 20, 0, tzinfo=datetime.timezone.utc)  # 01:30 IST on the 20th
        self.assertEqual(pull.from_day(self.now, late, None), DAY(2026, 12, 19))
        early = datetime.datetime(2026, 12, 19, 18, 0, tzinfo=datetime.timezone.utc)  # 23:30 IST on the 19th
        self.assertEqual(pull.from_day(self.now, early, None), DAY(2026, 12, 18))


class WindowTests(PullCase):
    def test_since_day_reads_the_nightly_and_button_steps_of_both_kinds(self):
        now = at(2026, 12, 20, 13, 0)
        self.assertEqual(pull.since_day(now), DAY(2026, 12, 19))
        run = JobRun.objects.create(job_key=pull.JOB, status="success")
        JobStep.objects.create(run=run, name="encounters:Monitoring Form", status="success", finished_on=at(2026, 12, 20, 9, 0))
        self.assertEqual(pull.since_day(now), DAY(2026, 12, 19))
        JobStep.objects.create(run=run, name="program_encounters:Sanitation/Toilet Material & Construction Tracking",
                               status="success", finished_on=at(2026, 12, 18, 9, 0))
        self.assertEqual(pull.since_day(now), DAY(2026, 12, 17))
        JobStep.objects.update(finished_on=at(2026, 12, 10, 9, 0))
        self.assertEqual(pull.since_day(now), DAY(2026, 12, 17))

    def test_a_failed_step_and_a_city_narrowed_read_do_not_move_the_start(self):
        now = at(2026, 12, 20, 13, 0)
        run = JobRun.objects.create(job_key=pull.JOB, status="success")
        JobStep.objects.create(run=run, name="encounters:Monitoring Form", status="failed", finished_on=at(2026, 12, 20, 9, 0))
        JobStep.objects.create(run=run, name="encounters:Monitoring Form", status="success", finished_on=at(2026, 12, 20, 10, 0),
                               extras={"locations": 2})
        self.assertEqual(pull.since_day(now), DAY(2026, 12, 19))

    def test_locations_are_the_cities_slums_only(self):
        other = make_city("Pune")
        SlumAlias.objects.create(slum=make_slum(other, "Far", "FR1"), provider="avni", external_id="loc-far", is_primary=True)
        self.assertEqual(pull.city_locations(self.city), ["loc-1"])


class JobTests(PullCase):
    def run_request(self, sync=None, verify=None):
        self.assertEqual(self.post().status_code, 202)
        claimed = queue.claim_next()
        with mock.patch("monitoring.jobs.manual_sync.household_encounter_sync", side_effect=sync) as fake, \
                mock.patch("monitoring.jobs.refresh_verification", side_effect=verify or (lambda cities: 0)) as verified, \
                mock.patch("monitoring.jobs.build.refresh_city", return_value={"new": 1}) as built:
            queue.run(claimed)
        claimed.refresh_from_db()
        return claimed, fake, verified, built

    def test_steps_run_in_order_sync_then_verification_then_the_city_build(self):
        def sync(recorder, params):
            with recorder.step("encounters:Monitoring Form"):
                monitoring_visit(self, "hh-42", day=DAY(2026, 12, 19))
        row, fake, verified, built = self.run_request(sync)
        names = list(row.job_run.steps.order_by("order").values_list("name", flat=True))
        self.assertEqual(names, ["check", "encounters:Monitoring Form", "verification", "build"])
        self.assertEqual(row.status, "done")
        params = fake.call_args[0][1]
        self.assertEqual(params["encounter_types"], ["Monitoring Form", "Toilet Material & Construction Tracking"])
        self.assertEqual(params["locations"], ["loc-1"])
        self.assertEqual(params["from_date"], pull.since_day(timezone.now()))
        verified.assert_called_once_with(cities=[self.city])
        built.assert_called_once_with(self.city)
        self.assertEqual(pull.new_visits(row), 1)
        self.assertEqual(self.client.get(reverse("monitoring:sync_status_json", args=[self.city.id])).json()["new_visits"], 1)

    def test_the_job_passes_from_date_and_both_forms_and_locations_only_for_a_city(self):
        options = []

        def sync(recorder, params):
            options.append(params)
        self.run_request(sync)
        self.assertEqual(options[0]["encounter_types"], ["Monitoring Form", "Toilet Material & Construction Tracking"])
        self.assertEqual(options[0]["locations"], ["loc-1"])
        self.assertIn("from_date", options[0])
        JobRequest.objects.all().delete()
        self.assertEqual(self.client.post(reverse("monitoring:sync_json", args=[0])).status_code, 202)
        with mock.patch("monitoring.jobs.manual_sync.household_encounter_sync", side_effect=sync), \
                mock.patch("monitoring.jobs.refresh_verification", return_value=0), \
                mock.patch("monitoring.jobs.build.refresh_city", return_value={}):
            queue.run(queue.claim_next())
        self.assertEqual(options[1]["encounter_types"], options[0]["encounter_types"])
        self.assertEqual(options[1]["from_date"], options[0]["from_date"])
        self.assertNotIn("locations", options[1])

    def test_an_all_cities_job_refreshes_and_builds_every_city_it_was_queued_for(self):
        pune = make_city("Pune")
        self.assertEqual(self.client.post(reverse("monitoring:sync_json", args=[0])).status_code, 202)
        row = JobRequest.objects.get()
        self.assertEqual((row.dedupe_key, row.params["city_id"], row.params["city_ids"]), ("monitoring_sync:all", 0, sorted([self.city.id, pune.id])))
        with mock.patch("monitoring.jobs.manual_sync.household_encounter_sync"), \
                mock.patch("monitoring.jobs.refresh_verification", return_value=0) as verified, \
                mock.patch("monitoring.jobs.build.refresh_city", return_value={}) as built:
            queue.run(queue.claim_next())
        verified.assert_called_once()
        self.assertEqual(sorted(city.pk for city in verified.call_args[1]["cities"]), sorted([self.city.id, pune.id]))
        self.assertEqual(built.call_count, 2)
        row.refresh_from_db()
        self.assertEqual(row.status, "done")

    def test_a_failed_sync_stops_the_chain_and_leaves_the_list_untouched(self):
        def sync(recorder, params):
            with recorder.step("encounters:Monitoring Form") as step:
                step.note_error("AvniError: timed out")
        row, fake, verified, built = self.run_request(sync)
        self.assertEqual(row.status, "failed")
        verified.assert_not_called()
        built.assert_not_called()
        body = self.client.get(reverse("monitoring:sync_status_json", args=[self.city.id])).json()
        self.assertEqual(body["state"], "failed")
        self.assertTrue(body["text"].startswith("Failed:"))

    def test_a_form_switched_off_is_said_plainly(self):
        row, fake, verified, built = self.run_request(ValueError("Unknown or switched-off encounter type(s): Monitoring Form"))
        self.assertEqual(row.status, "failed")
        built.assert_not_called()
        text = self.client.get(reverse("monitoring:sync_status_json", args=[self.city.id])).json()["text"]
        self.assertIn("switched-off encounter type", text)

    def test_a_city_without_avni_locations_is_refused_by_the_job_before_any_read(self):
        SlumAlias.objects.all().delete()
        row, fake, verified, built = self.run_request()
        self.assertEqual(row.status, "failed")
        fake.assert_not_called()
        built.assert_not_called()
        self.assertIn("No AVNI locations", self.client.get(reverse("monitoring:sync_status_json", args=[self.city.id])).json()["text"])

    def test_the_job_refuses_when_the_nightly_sync_started_meanwhile(self):
        self.assertEqual(self.post().status_code, 202)
        JobRun.objects.create(job_key="avni_daily_sync", status="running")
        claimed = queue.claim_next()
        with mock.patch("monitoring.jobs.manual_sync.household_encounter_sync") as fake:
            queue.run(claimed)
        fake.assert_not_called()
        claimed.refresh_from_db()
        self.assertEqual(claimed.status, "failed")

    def test_a_failed_verification_step_does_not_build(self):
        def boom(city):
            raise RuntimeError("db")
        row, fake, verified, built = self.run_request(lambda recorder, params: None, verify=boom)
        self.assertEqual(row.status, "failed")
        built.assert_not_called()


class PageTests(PullCase):
    def page(self, query="", client=None):
        return (client or self.client).get(reverse("monitoring:index") + query).content.decode()

    def test_the_button_and_notes_show_for_all_cities_and_for_one_city(self):
        for query, city in (("", "0"), ("?city={}".format(self.city.id), str(self.city.id))):
            html = self.page(query)
            self.assertIn('id="mo-sync"', html)
            self.assertIn('data-city="{}"'.format(city), html.split('id="mo-sync"')[1][:60])
            self.assertNotIn("leave this page open.<", html)
            self.assertIn("mo-sync-status", html)
        everything = self.page()
        self.assertIn("(all cities)", everything)
        self.assertIn("Sync from AVNI", everything)
        self.assertNotIn("(all cities)", self.page("?city={}".format(self.city.id)))

    def test_a_team_leader_gets_the_button_for_their_cities_and_none_without(self):
        leader = User.objects.create_user("lead", email="l@x.org", password="pw")
        for name in ("Team leader", "Thane"):
            leader.groups.add(Group.objects.get_or_create(name=name)[0])
        mine = Client()
        mine.login(username="lead", password="pw")
        self.assertNotIn('id="mo-sync"', self.page(client=mine))
        TeamCity.objects.create(user=leader, city=self.city)
        self.assertIn('id="mo-sync"', self.page(client=mine))

    def test_the_header_says_when_it_was_last_synced(self):
        self.assertNotIn("AVNI read:", self.client.get(reverse("monitoring:index")).content.decode())
        run = JobRun.objects.create(job_key="avni_daily_sync", status="success")
        JobStep.objects.create(run=run, name="household_encounters", status="success", finished_on=NOON)
        self.assertIn("AVNI read: Monitoring Form 20 Dec 12:00", self.client.get(reverse("monitoring:index")).content.decode())
