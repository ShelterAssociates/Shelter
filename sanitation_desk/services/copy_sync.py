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

    # "partial" = it ran to its end with some records failing: everything else of that night was read
    return JobRun.objects.filter(job_key=NIGHTLY_JOB, status__in=("success", "partial")).order_by("-started_on").first()


def since(kind, subject_type, encounter_type=""):
    """What the nightly sync has not brought yet, with its day of overlap."""
    nightly = last_nightly()
    if nightly is not None:
        return window.day_before(nightly.started_on)
    return window.window_start(subject_type, None, kind, "", encounter_type)


def store(kind, raws, api):
    """Write these AVNI records to the copy. {"read": n, "failed": n, "failed_records": [what each one was]}."""
    context = sync_context(api)
    read, failed = 0, []
    for raw in raws:
        before = dict(context.counts)
        connector.sync_record(kind, raw, context)
        why = [KEPT_OUT[name] for name in KEPT_OUT if context.counts.get(name, 0) > before.get(name, 0)]
        if why:
            failed.append("{} ({})".format(describe(kind, raw), why[0]) if why[0] else describe(kind, raw))
        else:
            read += 1
    return {"read": read, "failed": len(failed), "failed_records": failed}


# Counters for records the sync looked at but did not put in the copy, and how the page says why.
KEPT_OUT = {
    "failed": "",
    "duplicate_household": "held: the same number is on another live household",
    "held_duplicate": "held until a duplicate household is resolved",
    "sync_off": "the sync is switched off for this slum",
    "out_of_scope": "its household is not in this slum",
}


def describe(kind, raw):
    """What a record is, in the words of the page: "challan 366", "house 0578", "<form> entry of house 0578"."""
    observations = raw.get("observations") or {}
    if kind == "subject":
        noun = "challan" if raw.get("Subject type") == register.SUBJECT_TYPE else "house"
        return "{} {}".format(noun, observations.get(register.NUMBER) or raw.get("ID"))
    number = Record.objects.filter(kind="subject", external_id=raw.get("Subject ID") or "").exclude(household_number="") \
        .values_list("household_number", flat=True).first()
    return "{} entry of house {}".format(raw.get("Encounter type") or "An", number or raw.get("Subject ID") or "unknown")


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
    path = paths.program_encounters(encounter_type, since("program_encounter", "", encounter_type)) + "&size=100"
    ours = household_ids(slum)
    return store("program_encounter", (raw for raw in listed(api, path) if raw.get("Subject ID") in ours), api)


def listed_at(api, subject_type, start, spots):
    for spot in spots:
        for record in listed(api, paths.subjects(subject_type, start, spot, size=100)):
            record.setdefault("Subject type", subject_type)
            yield record


def household_ids(slum):
    return set(Record.objects.filter(slum=slum, kind="subject", subject_type__in=HOUSEHOLD_SUBJECT_TYPES)
               .values_list("external_id", flat=True))
