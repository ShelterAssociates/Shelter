"""Every challan of the register in one list, with its slum, sponsors, vendors, check and bill. Synced copy only."""

from collections import defaultdict

from django.core.cache import caches
from django.db.models import Q

from avni import media
from mastersheet.sheet import visits
from mastersheet.sheet.challans import PHASE_NAMES, REGISTER_PHASES
from mastersheet.sheet.legacy import normalize_household_number
from survey.models import Answer, Record, SlumDataVersion
from survey.versions import current_version
from utils import day_range
from verification.models import CHALLAN, CHALLAN_HOUSE, REJECTED, SENT_AGAIN, VERIFIED, WITHDRAWN, Item
from verification.permissions import in_cities
from verification.services import facts, steps
from verification.services.present import SHOWN_STATUS
from verification.services.queue import first_order

NOT_GIVEN = "none"
CHECKS = (
    ("unchecked", "Waiting for the first check"),
    ("next_level", "Waiting for the next check"),
    ("recheck", "Sent again, to re-check"),
    ("rejected", "Sent back"),
    ("verified", "Verified"),
    ("exception", "Verified with exception"),
    ("outside", "Not in verification"),
)
BILLS = (("none", "Not on a bill"), ("bill", "On a bill"), ("paid", "Bill paid"))
CHOICES_KEPT = 300


SLUM_CITY = "slum__electoral_ward__administrative_ward__city_id"


def in_current_version(rows):
    """The records of each slum's current data version."""
    starts = {row["slum_id"]: [] for row in rows}
    for slum_id, started_on, version in SlumDataVersion.objects.filter(slum_id__in=list(starts)).order_by(
            "started_on").values_list("slum_id", "started_on", "version"):
        starts[slum_id].append((started_on, version))
    current = {slum_id: current_version(slum_id, starts) for slum_id in starts}
    return [row for row in rows if row["version"] == current[row["slum_id"]]]


def sponsors_and_vendors(house_uuids):
    """{household uuid: {sponsor: name, vendors: {phase: names}}} from the newest tracking form, else Daily Reporting."""
    from invoices import sources
    from invoices.models import AvniSponsorName

    rows = Record.objects.filter(
        kind="program_encounter", encounter_type__in=(visits.TRACKING, visits.DAILY_REPORTING), is_voided=False,
        slum__isnull=False, subject_external_id__in=house_uuids).values("version", "slum_id", SLUM_CITY, *facts.RECORD_FIELDS)
    by_house = defaultdict(list)
    for row in in_current_version(list(rows)):
        by_house[row["subject_external_id"]].append(row)
    chosen = {uuid: facts.newest([row for row in own if row["encounter_type"] == visits.TRACKING] or own)
              for uuid, own in by_house.items()}
    answers = list(Answer.objects.filter(record_id__in=[row["id"] for row in chosen.values()]).filter(
        Q(question__name__in=(sources.SPONSOR_QUESTION,) + tuple(sources.TRACKING_VENDORS.values()))
        | Q(question__name__istartswith="Vendor name for")
    ).order_by("record_id", "position", "id").values_list("record_id", "question__name", "answer__name", "value_text"))
    names = defaultdict(lambda: defaultdict(list))
    resolved = sources.answer_names([(question, coded or text) for _, question, coded, text in answers])
    for (record_id, *_), (question, name) in zip(answers, resolved):
        if name:
            names[record_id][question].append(name)
    city_vendors, sponsor_map = sources.vendors_by_city(), sources.mapped(AvniSponsorName, "sponsor")
    found = {}
    for uuid, row in chosen.items():
        own = names[row["id"]]
        vendor_map = city_vendors.get(row[SLUM_CITY], {})
        sponsor = (own.get(sources.SPONSOR_QUESTION) or [""])[0]
        found[uuid] = {
            "sponsor": sponsor_map[sponsor].organization_name if sponsor in sponsor_map else sponsor,
            "vendors": {phase: {vendor_map[name].name if name in vendor_map else name for name in listed}
                        for phase, listed in sources.vendor_names_of(row["encounter_type"], own).items()},
        }
    return found


def bills_of(challan_uuids):
    """{challan uuid: [{id, number, status, status_name, vendor}]}; trial and cancelled bills left out."""
    from invoices.models import InvoiceLine

    found = defaultdict(dict)
    lines = InvoiceLine.objects.filter(challan_uuid__in=challan_uuids, invoice__is_practice=False).exclude(
        invoice__status="cancelled").select_related("invoice__vendor").order_by("id")
    for line in lines:
        bill = line.invoice
        found[line.challan_uuid][bill.pk] = {"id": bill.pk, "number": bill.bill_number, "status": bill.status,
                                             "status_name": bill.get_status_display(), "vendor": bill.vendor.name}
    return {uuid: list(own.values()) for uuid, own in found.items()}


def check_of(item, cache):
    """The challan's own check: {key, state, name, level}."""
    if item is None:
        return {"key": "outside", "state": "none", "name": "Not in verification", "level": ""}
    step = steps.due_step(item, cache) if item.is_open else None
    if item.status == REJECTED:
        key = "rejected"
    elif item.status == VERIFIED:
        key = "exception" if item.exception else "verified"
    elif item.status == SENT_AGAIN:
        key = "recheck"
    else:
        key = "next_level" if item.step_order > first_order(item, cache) else "unchecked"
    return {"key": key, "state": "exception" if key == "exception" else item.status,
            "name": "Verified with exception" if key == "exception" else SHOWN_STATUS[item.status],
            "level": step.name if step else ""}


def house_order(number):
    digits = "".join(char for char in number if char.isdigit())
    return (int(digits) if digits else 0, number)


def records_for(user):
    """Every live challan of the user's cities, its synced record only: what the slum and city lists are made of."""
    return in_current_version(list(in_cities(Record.objects.filter(
        kind="subject", subject_type=visits.DELIVERY_REGISTER, is_voided=False, slum__isnull=False), user).values(
            "version", "slum_id", "slum__name", "city_id", *facts.RECORD_FIELDS)))


def rows_of(records):
    """One dict per challan: number, day, phase and slum. The rest is read by the add_ functions, for the rows that need it."""
    answers = facts.read([row["id"] for row in records], (facts.NUMBER, facts.DELIVERY_DATE, facts.PHASE))
    rows = []
    for row in records:
        own = answers[row["id"]]
        phase = REGISTER_PHASES.get(facts.text(own, facts.PHASE), "")
        rows.append({
            "uuid": row["external_id"], "record": row["id"],
            "number": facts.text(own, facts.NUMBER) or row["household_number"] or "",
            "day": facts.day_of(own, facts.DELIVERY_DATE) or visits.visit_day(row["record_datetime"] or row["created_at"]),
            "phase": phase, "phase_name": PHASE_NAMES.get(phase, ""), "slum": row["slum__name"], "slum_id": row["slum_id"],
            "city_id": row["city_id"], "avni_url": media.subject_avni_url(row["external_id"]),
        })
    name_other_phases(rows)
    return rows


def without(rows, key):
    """The rows an add_ function has not filled yet."""
    return [row for row in rows if key not in row]


def add_checks(rows):
    rows = without(rows, "check")
    heads, lines, cache = {}, defaultdict(list), steps.chains() if rows else {}
    for item in Item.objects.filter(kind__in=(CHALLAN, CHALLAN_HOUSE), record_uuid__in=[row["uuid"] for row in rows]).exclude(
            status=WITHDRAWN).defer("facts", "findings", "info") if rows else ():
        if item.kind == CHALLAN:
            heads[item.record_uuid] = item
        else:
            lines[item.record_uuid].append(item)
    for row in rows:
        head, own = heads.get(row["uuid"]), lines[row["uuid"]]
        row.update(item=head.pk if head else None, check=check_of(head, cache), houses_checked=len(own),
                   houses_verified=len([item for item in own if item.status == VERIFIED]))


def add_bills(rows):
    rows = without(rows, "bills")
    found = bills_of([row["uuid"] for row in rows]) if rows else {}
    for row in rows:
        row["bills"] = found.get(row["uuid"], [])


def add_houses(rows):
    """The houses served with their sponsors and vendors, and the challan's comment."""
    rows = without(rows, "houses")
    if not rows:
        return
    add_bills(rows)
    answers = facts.read([row["record"] for row in rows], (facts.SERVED, facts.CHALLAN_COMMENT))
    served = {row["uuid"]: list(dict.fromkeys(facts.texts(answers[row["record"]], facts.SERVED))) for row in rows}
    every = {house for houses in served.values() for house in houses}
    numbers = dict(Record.objects.filter(kind="subject", subject_type__in=visits.HOUSEHOLD_TYPES, is_voided=False,
                                         external_id__in=every).values_list("external_id", "household_number"))
    given = sponsors_and_vendors(every)
    for row in rows:
        houses = served[row["uuid"]]
        details = [given.get(house, {"sponsor": "", "vendors": {}}) for house in houses]
        vendors = {name for detail in details for name in detail["vendors"].get(row["phase"], ())}
        row.update(
            houses=sorted((normalize_household_number(numbers[house]) or "?" for house in houses if house in numbers),
                          key=house_order),
            house_count=len(houses),
            unknown_houses=len([house for house in houses if house not in numbers]),
            sponsors=sorted({detail["sponsor"] for detail in details if detail["sponsor"]}),
            sponsor_gap=not details or any(not detail["sponsor"] for detail in details),
            vendors=sorted(vendors or {bill["vendor"] for bill in row["bills"]}),
            comment=facts.text(answers[row["record"]], facts.CHALLAN_COMMENT) or "")


def complete(rows):
    """Everything the page shows, for the rows of one page."""
    add_checks(rows)
    add_bills(rows)
    add_houses(rows)
    return rows


def names_of(rows):
    """The sponsors and the vendors to choose from: those of every challan."""
    add_houses(rows)
    return {key: sorted({name for row in rows for name in row[key]}) for key in ("sponsors", "vendors")}


def find(user, filters, days):
    """{rows, total, slums, city_ids, sponsors, vendors}: the challans that match, newest delivery first, and what the
    filters offer. `rows` carry only what was needed to find them; complete() fills the ones shown. The sponsor and
    vendor names are kept CHOICES_KEPT seconds by each worker, because they need the tracking form of every house."""
    records = records_for(user)
    cities = sorted({row["city_id"] or 0 for row in records})
    key = "all-challans-names-{}-{}".format(len(records), "-".join(str(city) for city in cities))
    names, rows = caches["invoices"].get(key), None
    if names is None:
        rows = rows_of(records)
        names = names_of(rows)
        caches["invoices"].set(key, names, CHOICES_KEPT)
    if rows is None:
        slum = filters["slum"].lower()
        rows = rows_of([row for row in records if (not slum or slum in row["slum__name"].lower())
                        and (not filters["city"] or filters["city"] == str(row["city_id"]))])
    found = narrowed(rows, filters, days)
    found.sort(key=lambda row: (row["day"] is not None, row["day"], row["number"]), reverse=True)
    return dict(names, rows=found, total=len(records), slums=sorted({row["slum__name"] for row in records}),
                city_ids=cities)


def name_other_phases(rows):
    """`also_for`: the other phases a paper challan is entered for (same number in the slum; allowed since 2026-12-24).

    A placeholder number ("0000", "NA", "-") is not a paper challan, so it names no other phase.
    """
    from verification.services.system_checks import same_paper_key

    phases = defaultdict(set)
    for row in rows:
        key = same_paper_key(row["number"])
        if key is not None:
            phases[(row["slum_id"], key)].add(row["phase_name"] or "no phase")
    for row in rows:
        key = same_paper_key(row["number"])
        own = row["phase_name"] or "no phase"
        row["also_for"] = sorted(phases[(row["slum_id"], key)] - {own}) if key is not None else []


def bill_key(row):
    if not row["bills"]:
        return "none"
    return "paid" if all(bill["status"] == "paid" for bill in row["bills"]) else "bill"


def narrowed(rows, filters, days):
    """The rows that match every filter given; "none" as sponsor or vendor finds the challans missing one. The number,
    slum, city, phase and delivery date are looked at first, so the rest is read only for the challans that are left."""
    number, slum = filters["q"].lower(), filters["slum"].lower()
    rows = [row for row in rows
            if (not number or number in row["number"].lower())
            and (not slum or slum in row["slum"].lower())
            and (not filters["city"] or filters["city"] == str(row["city_id"]))
            and (not filters["phase"] or filters["phase"] == row["phase"])
            and day_range.holds(days, row["day"])]
    if filters["check"]:
        add_checks(rows)
        rows = [row for row in rows if filters["check"] == row["check"]["key"]]
    if filters["bill"]:
        add_bills(rows)
        rows = [row for row in rows if filters["bill"] == bill_key(row)]
    if filters["sponsor"] or filters["vendor"]:
        add_houses(rows)
        rows = [row for row in rows if fits_name(row, filters["sponsor"], "sponsors", row["sponsor_gap"])
                and fits_name(row, filters["vendor"], "vendors", not row["vendors"])]
    return rows


def fits_name(row, name, key, gap):
    return not name or (gap if name == NOT_GIVEN else name in row[key])
