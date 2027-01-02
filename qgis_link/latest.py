"""Get latest from the field: a member starts the existing AVNI sync for a few slums, one job at a time through the
existing queue. It adds no schedule and does not touch the nightly sync."""

import datetime

from django.conf import settings
from django.db import transaction
from django.db.models import Count

from avni.jobs import manual_sync
from avni.locations import PROVIDER
from master.models import Slum
from monitoring.services import pull
from notification.models import JobRequest
from notification.services import queue
from qgis_link import access, activity, usage
from qgis_link import answers
from qgis_link.models import LatestRequest, SignIn
from survey import switches
from survey.models import Record, SlumAlias

JOB = "qgis_latest"
STATES = {"queued": "waiting", "running": "running", "done": "done", "failed": "failed", "cancelled": "failed"}


class Refused(answers.Refused):
    """A request that may not start now: `.kind` and `.again_at` say why and when to try again."""

    def __init__(self, kind, again_at=None):
        super().__init__(429, kind, again_at=usage.iso(again_at))
        self.again_at = again_at


def dedupe_key(slum_ids):
    return "{}:{}".format(JOB, ",".join(str(pk) for pk in slum_ids))


def locations_of(slum_ids):
    """Every AVNI location of the slums, or Refused when one of them has none."""
    pairs = list(SlumAlias.objects.filter(provider=PROVIDER, slum_id__in=slum_ids)
                 .order_by("slum_id", "-is_primary", "external_id").values_list("slum_id", "external_id"))
    if {slum_id for slum_id, _ in pairs} != set(slum_ids):
        raise Refused("not_mapped")
    return [external_id for _, external_id in pairs]


def check_slums(user, slum_ids):
    """Every slum exists and lies in one of the person's cities, or the usual 404 or 403. Two queries, no outlines."""
    cities = dict(Slum.objects.filter(pk__in=slum_ids, **{usage.SLUM_CITY + "__isnull": False})
                  .order_by().values_list("pk", usage.SLUM_CITY))
    if set(slum_ids) - set(cities):
        raise answers.Refused(404, "not_found")
    if set(cities.values()) - set(usage.city_ids_of(user)):
        raise answers.Refused(403, "not_allowed")


def check_day_limit(user, profile, now):
    today = usage.local_day(now)
    asked = LatestRequest.objects.filter(sign_in__user=user, created_on__gte=usage.at(today)).count()
    if asked >= profile.latest_daily_limit:
        raise Refused("daily_limit", usage.at(today + datetime.timedelta(days=1)))


def check_gap(slum_ids, profile, now):
    """No slum again within the gap, whoever asked. A run that failed does not count."""
    gap = datetime.timedelta(minutes=profile.latest_gap_minutes)
    recent = (LatestRequest.objects.filter(created_on__gt=now - gap)
              .exclude(job_request__status__in=("failed", "cancelled")).order_by("-created_on"))
    for asked, created_on in recent.values_list("slum_ids", "created_on"):
        if set(asked or ()).intersection(slum_ids):
            raise Refused("too_soon", created_on + gap)


def shared_run(key, now):
    """A waiting or running job for exactly these slums, so two people asking for the same share one run."""
    since = now - datetime.timedelta(hours=pull.STALE_HOURS)
    return (JobRequest.objects.filter(job_key=JOB, dedupe_key=key, status__in=("queued", "running"), created_on__gte=since)
            .order_by("created_on").first())


def params_for(slum_ids, locations, now):
    kinds = [kind for kind in manual_sync.HOUSEHOLD_SUBJECT_TYPES if switches.is_enabled(kind, kind, "subject")]
    if not kinds:
        raise Refused("not_allowed_latest")
    yesterday = usage.local_day(now) - datetime.timedelta(days=1)
    return {"from_date": yesterday.isoformat(), "locations": locations, "subject_types": kinds}


def ask(sign_in, slum_ids, now):
    """Queue the sync for these slums, or raise Refused. The caller has checked that each slum is the person's."""
    user, slum_ids = sign_in.user, sorted(set(slum_ids))
    profile = access.profile_for(user)
    if profile is None or not profile.may_get_latest:
        raise Refused("not_allowed_latest")
    if len(slum_ids) > settings.QGIS_LATEST_MAX_SLUMS:
        raise Refused("too_many_slums")
    locations = locations_of(slum_ids)
    if pull.nightly_running(now) or pull.nightly_close(now):
        raise Refused("night_sync")
    key = dedupe_key(slum_ids)
    with transaction.atomic():
        list(SignIn.objects.select_for_update().filter(user=user).order_by("pk").values_list("pk", flat=True))
        list(Slum.objects.select_for_update().filter(pk__in=slum_ids).order_by("pk").values_list("pk", flat=True))
        check_day_limit(user, profile, now)
        job = shared_run(key, now)
        if job is None:
            check_gap(slum_ids, profile, now)
            job = queue.enqueue(JOB, params_for(slum_ids, locations, now), user, dedupe_key=key)
        request = LatestRequest.objects.create(sign_in=sign_in, slum_ids=slum_ids, job_request=job, created_on=now)
        slums = usage.slums_by_id(slum_ids)
        one = slums.get(slum_ids[0])
        activity.note("latest", user, laptop=sign_in.laptop, slum=one if len(slum_ids) == 1 else None,
                      city=activity.city_of(one) if one else None, detail={"slums": len(slum_ids), "request": request.pk})
    return request


def state_of(request):
    job = request.job_request
    return STATES.get(job.status, "failed") if job else "failed"


def changed_in(slum_ids, run):
    """{slum id as text: field records this run wrote}."""
    found = {str(pk): 0 for pk in slum_ids}
    written = Record.objects.filter(slum_id__in=slum_ids, synced_on__gte=run.started_on)
    if run.finished_on:
        written = written.filter(synced_on__lte=run.finished_on)
    for slum_id, count in written.order_by().values_list("slum_id").annotate(count=Count("pk")):
        found[str(slum_id)] = count
    return found


def progress(request):
    state, run = state_of(request), request.job_request.job_run if request.job_request else None
    done = state == "done" and run is not None
    return {"state": state, "synced_on": usage.iso(run.finished_on) if done else None,
            "changed": changed_in(request.slum_ids, run) if done else {}}


def recent(limit=50):
    """Rows of the Fresh data tab, newest first, in two queries."""
    requests = list(LatestRequest.objects.select_related("sign_in__user", "sign_in__laptop", "job_request")
                    .order_by("-created_on", "-pk")[:limit])
    wanted = {pk for request in requests for pk in request.slum_ids or ()}
    names = dict(Slum.objects.filter(pk__in=wanted).values_list("pk", "name"))
    return [{
        "id": request.pk, "asked_on": request.created_on, "username": request.sign_in.user.get_username(),
        "laptop": request.sign_in.laptop.name, "slums": [names.get(pk, "-") for pk in request.slum_ids or ()],
        "state": state_of(request), "finished_on": request.job_request.finished_on if request.job_request else None,
        "summary": request.job_request.summary if request.job_request else "",
        "run_id": request.job_request.job_run_id if request.job_request else None,
    } for request in requests]
