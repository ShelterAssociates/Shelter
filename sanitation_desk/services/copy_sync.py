"""Bringing the web app's copy up to date from AVNI when someone asks for it: one slum, or one record.

The writers are the nightly sync's own (survey.connector.sync_record), so the mastersheet catches up too.
What differs is what is asked of AVNI, because a person is waiting:

- challans: the slum's whole register. It is short, and AVNI can list it by location.
- households: those of the slum changed since the last nightly sync.
- toilet entries: AVNI cannot list these by location, so every entry changed since the last nightly sync is
  listed (20 to a page) and only those of this slum's households are followed up.

The Material Delivery Register is written even when its subject type is switched off in the sync switches,
because the desk's challan list is read from the copy.
"""

from avni import paths
from avni.provider import sync_context
from sanitation_desk.services import entries, register
from survey import connector, window
from survey.window import HOUSEHOLD_SUBJECT_TYPES
from survey.models import Record

NIGHTLY_JOB = "avni_daily_sync"
STEPS = (
    ("challans", "challans"),
    ("households", "households"),
    ("tracking", "toilet tracking entries"),
    ("daily", "daily reporting entries"),
    ("factsheet", "family factsheets"),
)
KEYS = [key for key, label in STEPS]


def last_nightly():
    """The newest complete nightly sync, or None."""
    from notification.models import JobRun

    return JobRun.objects.filter(job_key=NIGHTLY_JOB, status="success").order_by("-started_on").first()


def since(kind, subject_type, encounter_type=""):
    """What the nightly sync has not brought yet, with its day of overlap."""
    nightly = last_nightly()
    if nightly is not None:
        return window.day_before(nightly.started_on)
    return window.window_start(subject_type, None, kind, "", encounter_type)


def store(kind, raws, api):
    """Write these AVNI records to the copy. {"read": n, "failed": n}."""
    context = sync_context(api)
    read = 0
    for raw in raws:
        connector.sync_record(kind, raw, context)
        read += 1
    return {"read": read, "failed": context.counts.get("failed", 0)}


def listed(api, path):
    for page in api.iter_pages(path):
        for record in page:
            yield record


def run_step(key, slum, spots, api):
    if key == "challans":
        return store("subject", listed_at(api, register.SUBJECT_TYPE, window.FIRST_SYNC_START, spots), api)
    if key == "households":
        return store("subject", listed_at(api, register.HOUSEHOLD_TYPE, since("subject", register.HOUSEHOLD_TYPE), spots), api)
    encounter_type = entries.PROFILES[key].encounter_type
    path = paths.program_encounters(encounter_type, since("program_encounter", "", encounter_type))
    ours = household_ids(slum)
    return store("program_encounter", (raw for raw in listed(api, path) if raw.get("Subject ID") in ours), api)


def listed_at(api, subject_type, start, spots):
    for spot in spots:
        for record in listed(api, paths.subjects(subject_type, start, spot)):
            record.setdefault("Subject type", subject_type)
            yield record


def household_ids(slum):
    return set(Record.objects.filter(slum=slum, kind="subject", subject_type__in=HOUSEHOLD_SUBJECT_TYPES)
               .values_list("external_id", flat=True))
