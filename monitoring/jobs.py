"""Registry job monitoring_daily: rebuild the list of households to monitor, then send the cycle mails that are due.
Runs every day at 9 AM; the job decides from the cycle and the holidays whether a city gets a mail today.
params {"test_to": address, "today": "YYYY-MM-DD", "city": "Pune"} sends to that address only, as on that day, and
writes no sent record."""

import logging

from django.utils import timezone

from master.models import City
from monitoring import cycles
from avni.jobs import manual_sync
from avni.jobs.steps import run_step
from monitoring.services import build, mail, plan, pull
from notification.services import reporting, routine

logger = logging.getLogger(__name__)
LOGGERS = [__name__]


def cities_of(params):
    found = City.objects.select_related("name").order_by("name__city_name")
    name = (params or {}).get("city")
    return [city for city in found if not name or str(city).lower() == name.lower()]


def preview_kind(today, cycle):
    """The mail a city would get on `today` if none had been sent: first before the second mail day, else second."""
    return plan.due(today, cycle, build.holidays(), set(), True) or "first"


def daily(recorder, params=None):
    params = params or {}
    test_to = params.get("test_to")
    today = cycles.parse(params["today"]) if test_to and params.get("today") else timezone.localdate()
    with recorder.step("build", loggers=LOGGERS) as step:
        if not step.disabled:
            totals = build.refresh_all(timezone.now())
            reporting.note(**totals)
    with recorder.step("mail", loggers=LOGGERS) as step:
        if not step.disabled and routine.may_send("monitoring mails to the city teams", test_to):
            send_all(step, cities_of(params), today, test_to)


def send_all(step, cities, today, test_to):
    step.expect(len(cities))
    cycle = cycles.review_cycle(today, build.floor_day())
    for city in cities:
        with reporting.record(city=str(city), key=str(city)):
            try:
                if test_to:
                    mail.send_city(city, cycle, preview_kind(today, cycle), today, test_to)
                else:
                    mail.run_city(city, today)
            except Exception as exc:  # noqa: BLE001 - one city must not stop the others
                logger.exception("Monitoring mail for %s not sent", city)
                reporting.fail(exc)


def refresh_verification(cities):
    """Bring the cities' data verification rows up to date with the visits just read (local database only)."""
    from verification.services import refresh

    ids = [pk for city in cities for pk in build.city_slums(city).values_list("id", flat=True)]
    return sum(refresh.run(slum_ids=ids).values()) if ids else 0


def build_cities(cities, before, started):
    """Rebuild each city's list and note what the sync brought in: new and changed Monitoring Form visits and
    Toilet construction entries."""
    totals = {}
    for city in cities:
        for key, value in build.refresh_city(city).items():
            totals[key] = totals.get(key, 0) + value
    now_visits, now_toilet = pull.counts(cities)
    wrote_visits, wrote_toilet = pull.written(cities, started)
    new_visits, new_toilet = max(now_visits - before[0], 0), max(now_toilet - before[1], 0)
    reporting.note(new_visits=new_visits, changed_visits=max(wrote_visits - new_visits, 0),
                   new_toilet=new_toilet, changed_toilet=max(wrote_toilet - new_toilet, 0), **totals)


def scope_of(params):
    """The cities a sync request is for: the one in city_id, or (city_id 0) the ids it was queued with."""
    params = params or {}
    found = City.objects.select_related("name").order_by("name__city_name")
    if params.get("city_id"):
        return list(found.filter(pk=params["city_id"]))
    return list(found.filter(pk__in=params.get("city_ids") or []))


def problem_with(cities, one, now):
    """Why a sync cannot go ahead, or ''."""
    if not cities:
        return "This city no longer exists." if one else "No cities to sync."
    if pull.nightly_running(now):
        return "Tonight's AVNI sync is running. Try again after it has finished."
    if one and not pull.city_locations(cities[0]):
        return "No AVNI locations are mapped for {}.".format(cities[0])
    return ""


def sync(recorder, params=None):
    """Registry job monitoring_sync (the page's Sync latest from AVNI button): read the new Monitoring Form visits
    and Toilet construction (Tracking) entries with the console's household_encounter_sync in one pass, then refresh
    data verification, then rebuild the list. A step that fails stops the chain, so the list stays as it was.
    params {"city_id": id} reads that city's locations only; {"city_id": 0, "city_ids": [...]} (All cities) reads
    every location and then refreshes and rebuilds each listed city."""
    params = params or {}
    one = bool(params.get("city_id"))
    cities = scope_of(params)
    now = timezone.now()
    with recorder.step("check") as step:
        problem = problem_with(cities, one, now)
        if problem:
            step.note_error(problem)
        else:
            reporting.note(from_date=pull.since_day(now), cities=len(cities))
    if problem:
        return
    before = pull.counts(cities)
    options = {"from_date": pull.since_day(now), "encounter_types": [pull.ENCOUNTER, pull.TOILET]}
    if one:
        options["locations"] = pull.city_locations(cities[0])
    try:
        manual_sync.household_encounter_sync(recorder, options)
    except ValueError as exc:  # a form is switched off or unknown: said plainly, nothing else runs
        with recorder.step("check: form") as step:
            step.note_error(str(exc))
        return
    if any(step.error for step in recorder.steps if step.name.startswith(("encounters:", "program_encounters:"))):
        return
    if run_step(recorder, "verification", refresh_verification, cities=cities) is None:
        return
    run_step(recorder, "build", build_cities, cities=cities, before=before, started=now)
