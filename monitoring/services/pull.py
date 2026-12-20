"""The page's "Sync latest from AVNI" button: queue one monitoring_sync request for a city and report on it.
The web request only writes a JobRequest; the queue runner (every 2 minutes) runs monitoring.jobs.sync."""

import datetime

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from avni.sync.program_encounters import TRACKING
from master.models import City
from notification.models import JobRequest, JobRun, JobStep
from notification.services import queue
from survey.models import Record, SlumAlias

JOB = "monitoring_sync"
ALL_KEY = JOB + ":all"
ENCOUNTER = "Monitoring Form"
TOILET = TRACKING
SYNC_STEPS = ("household_encounters", "encounters:" + ENCOUNTER)
TOILET_STEPS = ("toilet_tracking",)
NIGHTLY_HOUR, NIGHTLY_MARGIN = 22, 15
STALE_HOURS = 3
LOOKBACK_DAYS = 3
SHOWN_MINUTES = 60
GENERIC_ERROR = "The sync did not finish. The data team can see run {} in the AVNI console."


class Refused(Exception):
    """A sync that may not start now; `status` is the HTTP status the page gets."""

    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def cooldown_minutes():
    return int(getattr(settings, "MONITORING_SYNC_COOLDOWN_MINUTES", 10))


def key_of(city):
    """Dedupe key of a city's sync; city None is the all-cities sync."""
    return ALL_KEY if city is None else "{}:{}".format(JOB, city.pk)


def clock(moment):
    return timezone.localtime(moment).strftime("%H:%M")


def nightly_running(now):
    """Tonight's 22:00 sync is running (a run left open for the stuck-run hours is not counted)."""
    hours = getattr(settings, "JOB_RUN_STUCK_HOURS", 6)
    return JobRun.objects.filter(job_key="avni_daily_sync", status="running",
                                 started_on__gte=now - datetime.timedelta(hours=hours)).exists()


def nightly_close(now):
    """The last minutes before the 22:00 sync starts: a request now would still be running when it does."""
    local = timezone.localtime(now)
    start = local.replace(hour=NIGHTLY_HOUR, minute=0, second=0, microsecond=0)
    return start - datetime.timedelta(minutes=NIGHTLY_MARGIN) <= local < start


def pending_rows(now):
    fresh = now - datetime.timedelta(hours=STALE_HOURS)
    return list(JobRequest.objects.filter(job_key=JOB, status__in=("queued", "running"), created_on__gte=fresh)
                .select_related("requested_by").order_by("created_on"))


def covers(row, city):
    """A request row reads `city` (None: asks about the all-cities scope itself)."""
    if row.dedupe_key != ALL_KEY:
        return city is not None and row.dedupe_key == key_of(city)
    return city is None or city.pk in (row.params or {}).get("city_ids", [])


def where(row, city):
    if row.dedupe_key == key_of(city):
        return "all cities" if city is None else "this city"
    return "all cities" if row.dedupe_key == ALL_KEY else "another city"


def cooldown_row(city, now):
    """The newest finished request inside the cooldown that already covers `city`. A city is covered by its own
    syncs and by an all-cities sync that included it; the all-cities scope only by all-cities syncs."""
    since = now - datetime.timedelta(minutes=cooldown_minutes())
    keys = [key_of(city)] + ([ALL_KEY] if city is not None else [])
    rows = (JobRequest.objects.filter(job_key=JOB, dedupe_key__in=keys, status__in=("done", "failed"), finished_on__gte=since)
            .order_by("-finished_on"))
    return next((row for row in rows if covers(row, city)), None)


def request_sync(city, user, now=None, cities=()):
    """Queue the sync for `city`, or for all of `cities` when city is None; raise Refused with a plain message.
    One monitoring sync runs at a time overall, so a waiting or running city sync blocks an all-cities sync and the
    other way round."""
    now = now or timezone.now()
    with transaction.atomic():
        City.objects.select_for_update().filter(pk=city.pk if city else cities[0].pk).first()
        for row in pending_rows(now):
            when = "started at {}".format(clock(row.started_on)) if row.status == "running" else "waiting since {}".format(clock(row.created_on))
            raise Refused("A sync for {} is already {} ({}). One runs at a time; this page updates when it is done.".format(
                where(row, city), row.status, when))
        last = cooldown_row(city, now)
        if last is not None:
            wait = last.finished_on + datetime.timedelta(minutes=cooldown_minutes()) - now
            raise Refused("{} synced at {}. Try again in {} minute(s).".format(
                "All cities were" if city is None else "This city was", clock(last.finished_on),
                int(wait.total_seconds() // 60) + 1), status=429)
        if nightly_running(now) or nightly_close(now):
            raise Refused("Tonight's AVNI sync is running or about to start. Try again after it has finished.", status=409)
        params = {"city_id": city.pk} if city else {"city_id": 0, "city_ids": sorted(item.pk for item in cities)}
        return queue.enqueue(JOB, params, user, dedupe_key=key_of(city))


def last_read(match, whole_only=False):
    """Finish time of the newest successful step matching the Q `match` (button or nightly sync). whole_only skips
    reads narrowed to one city's locations."""
    rows = (JobStep.objects.filter(run__job_key__in=(JOB, "avni_daily_sync"), status="success").filter(match)
            .select_related("run").order_by("-finished_on")[:50])
    for step in rows:
        if whole_only and (step.extras or {}).get("locations"):
            continue
        return step.finished_on or step.run.started_on
    return None


def last_monitoring(whole_only=False):
    return last_read(Q(name__in=SYNC_STEPS), whole_only)


def last_toilet(whole_only=False):
    return last_read(Q(name__in=TOILET_STEPS) | Q(name__startswith="program_encounters:", name__endswith="/" + TOILET),
                     whole_only)


def from_day(now, monitoring_last, tracking_last):
    """Day to read from: the day before the OLDER of the two last good reads (an overlap, never a gap), at most
    LOOKBACK_DAYS back, yesterday when neither is on record. Times may be naive (taken as local) or aware; days are
    local (IST) days."""
    zone = timezone.get_current_timezone()

    def local_day(moment):
        if timezone.is_naive(moment):
            moment = timezone.make_aware(moment, zone)
        return timezone.localtime(moment).date()

    today = local_day(now)
    known = [local_day(moment) for moment in (monitoring_last, tracking_last) if moment]
    day = min(known) - datetime.timedelta(days=1) if known else today - datetime.timedelta(days=1)
    return max(day, today - datetime.timedelta(days=LOOKBACK_DAYS))


def since_day(now):
    return from_day(now, last_monitoring(True), last_toilet(True))


def city_locations(city):
    """AVNI location ids of the city's slums."""
    return sorted(set(SlumAlias.objects.filter(
        provider="avni", slum__electoral_ward__administrative_ward__city=city).values_list("external_id", flat=True)))


def visit_count(city):
    return counts([city])[0]


def live(cities, kind):
    return Record.objects.filter(city__in=cities, encounter_type=kind, is_voided=False)


def counts(cities):
    """(Monitoring Form visits, Toilet construction entries) held for these cities."""
    return (live(cities, ENCOUNTER).filter(kind="encounter").count(),
            live(cities, TOILET).filter(kind="program_encounter").count())


def written(cities, since):
    """(Monitoring Form, Toilet construction) records written since `since`: new ones and changed ones."""
    return (live(cities, ENCOUNTER).filter(kind="encounter", synced_on__gte=since).count(),
            live(cities, TOILET).filter(kind="program_encounter", synced_on__gte=since).count())


def failure_text(row):
    """What went wrong, in plain words: the job's own refusals as written, anything else as a fixed line."""
    run = row.job_run
    if run is not None:
        own = run.steps.filter(name__startswith="check").exclude(error__isnull=True).exclude(error="").first()
        if own is not None:
            return own.error
        return GENERIC_ERROR.format(run.pk)
    if row.status == "cancelled":
        return row.error or "The sync was switched off in admin."
    return GENERIC_ERROR.format(row.pk)


def build_extras(row):
    step = row.job_run.steps.filter(name="build").first() if row.job_run else None
    return step.extras or {} if step else {}


def number(extras, key):
    try:
        return int(extras.get(key, 0))
    except (TypeError, ValueError):
        return 0


def new_visits(row):
    return number(build_extras(row), "new_visits")


def part(new, changed):
    if new and changed:
        return "{} new and {} changed".format(new, changed)
    return "{} new".format(new) if new else ("{} changed".format(changed) if changed else "no change")


def done_text(row):
    extras = build_extras(row)
    return "Done {} · Monitoring Form {}, Toilet construction {}".format(
        clock(row.finished_on), part(number(extras, "new_visits"), number(extras, "changed_visits")),
        part(number(extras, "new_toilet"), number(extras, "changed_toilet")))


def newest_row(city):
    """The newest request that concerns the page: its own scope, a running or waiting one of any scope (it blocks
    this one), or a finished all-cities sync that included the city."""
    for row in JobRequest.objects.filter(job_key=JOB).select_related("job_run").order_by("-created_on")[:30]:
        if row.status in ("queued", "running") or covers(row, city):
            return row
    return None


def status_of(city, now=None):
    """{state: idle|queued|running|done|failed, text, ...} for the newest request of the city (None: all cities)."""
    now = now or timezone.now()
    row = newest_row(city)
    base = {"state": "idle", "text": "", "last_synced": synced_text(), "last_synced_short": synced_short()}
    if row is None:
        return base
    if row.status == "queued":
        base.update(state="queued", text="Queued {}".format(clock(row.created_on)))
    elif row.status == "running":
        base.update(state="running", text="Running {}".format(clock(row.started_on or row.created_on)))
    elif row.finished_on and now - row.finished_on <= datetime.timedelta(minutes=SHOWN_MINUTES):
        if row.status == "done":
            base.update(state="done", new_visits=new_visits(row), text=done_text(row))
        else:
            base.update(state="failed", text="Failed: {}".format(failure_text(row)))
    return base


def synced_short():
    """The older of the two last reads, e.g. '19 Dec 22:12' (empty when nothing was read yet)."""
    moments = [moment for moment in (last_monitoring(), last_toilet()) if moment]
    return timezone.localtime(min(moments)).strftime("%-d %b %H:%M") if moments else ""


def synced_text():
    """What the last syncs read, e.g. 'Monitoring Form 20 Dec 12:00, Toilet construction 19 Dec 22:00'."""
    parts = []
    for name, moment in (("Monitoring Form", last_monitoring()), ("Toilet construction", last_toilet())):
        if moment:
            parts.append("{} {}".format(name, timezone.localtime(moment).strftime("%-d %b %H:%M")))
    return ", ".join(parts)
