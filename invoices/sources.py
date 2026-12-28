"""What AVNI says about each house and challan, read from the synced copy. No AVNI calls, nothing written."""

import re
from collections import defaultdict

from django.db.models import Q

from invoices.models import AvniCount, AvniSponsorName, AvniVendorName
from invoices.money import to_decimal
from mastersheet.sheet import visits
from mastersheet.sheet.challans import REGISTER_PHASES
from mastersheet.sheet.legacy import normalize_household_number
from sponsor.models import SponsorProject
from survey.models import Answer, ConceptAlias, Record
from survey.versions import current_version
from verification.models import VERIFIED, WITHDRAWN, Item
from verification.services import facts

TRACKING_VENDORS = {"p1": "Phase 1 vendors", "p2": "Phase 2 vendors", "p3": "Phase 3 vendors"}
KIT_QUESTION = "Type of material support provided"
SPONSOR_QUESTION = "Select Sponsor Details"
DAILY_VENDOR = re.compile(r"^Vendor name for (\w+) for (.+?)\s*\??$", re.I)
DAILY_WORD_PHASES = {"bricks": "p1", "sand": "p1", "cement": "p1", "pre mix plaster": "p1", "sanala": "p1",
                     "pan": "p2", "tiles": "p2", "hardware": "p2", "door": "p3"}
KIT = re.compile(r"^Type ([A-D])\b")
OTHER_KIT = re.compile(r"^Other\b", re.I)
"""Phase 1 items a Type A-D house must have a count for: bricks, cement and sand, where sand is any of its questions."""
COMPULSORY_QUESTIONS = (
    ("Number of bricks given",),
    ("Number of cement bags given",),
    ("Number of river sand bags given", "Number of sand bags given", "Number of crush sand bags given",
     "Number of fine sand bags given"),
)
SHIFTED_FIELDS = {"p1": "p1_material_shifted_to", "p2": "p2_material_shifted_to", "p3": "p3_material_shifted_to",
                  "st": "st_material_shifted_to"}


def kit_type_of(text):
    found = KIT.match((text or "").strip())
    return found.group(1) if found else ""


def answer_names(rows):
    """[(question, answer name)], with coded answers stored under their AVNI uuid read through ConceptAlias."""
    rows = [(question, (name or "").strip()) for question, name in rows]
    known = dict(ConceptAlias.objects.filter(external_id__in={name for question, name in rows})
                 .values_list("external_id", "concept__name"))
    return [(question, known.get(name, name).strip()) for question, name in rows]


def live(slum_id):
    return Record.objects.filter(slum_id=slum_id, is_voided=False, version=current_version(slum_id))


def read_answers(record_ids):
    """({record id: facts-style answers}, {record id: {question: [numbers]}}, {record id: {question: [names]}})."""
    found = defaultdict(lambda: defaultdict(list))
    numbers = defaultdict(lambda: defaultdict(list))
    named = []
    rows = Answer.objects.filter(record_id__in=list(record_ids)).order_by("record_id", "position", "id").values_list(
        "record_id", "question__name", "value_text", "value_number", "value_date", "answer__name")
    for record_id, question, text, number, moment, coded in rows:
        found[record_id][question].append((text, moment))
        if number is not None:
            numbers[record_id][question].append(number)
        if coded or text:
            named.append((record_id, question, coded or text))
    resolved = answer_names([(question, name) for record_id, question, name in named])
    names = defaultdict(lambda: defaultdict(list))
    for (record_id, question, raw), (same, name) in zip(named, resolved):
        names[record_id][question].append(name)
    return found, numbers, names


def count_materials(city_id):
    """{AVNI count question: material id}, the city's own row before the every-city one."""
    rows = AvniCount.objects.filter(Q(city_id=city_id) | Q(city__isnull=True)).values_list("question", "city_id", "material_id")
    mapping = {question: material_id for question, city, material_id in rows if city is None}
    mapping.update({question: material_id for question, city, material_id in rows if city is not None})
    return mapping


def compulsory_materials(city_id):
    """[frozenset of material ids]: one set per item Type A-D must give (bricks, cement, sand), as the city links them."""
    linked = count_materials(city_id)
    found = []
    for questions in COMPULSORY_QUESTIONS:
        ids = frozenset(linked[question] for question in questions if question in linked)
        if ids:
            found.append(ids)
    return found


def add_count(total, value):
    """Counts of one material from several questions are added; a negative one is kept so it still stops the bill."""
    if total is None:
        return value
    if total < 0 or value < 0:
        return min(total, value)
    return total + value


def mapped(model, field):
    """{AVNI name: target} for confirmed mappings."""
    return {row.avni_name: getattr(row, field) for row in model.objects.select_related(field) if row.is_mapped}


def vendors_by_city():
    """{city id: {AVNI name: vendor}} for confirmed names; the same name can stand for another vendor in another city."""
    found = defaultdict(dict)
    for row in AvniVendorName.objects.exclude(vendor=None).exclude(confirmed_on=None).select_related("vendor"):
        found[row.vendor.city_id][row.avni_name] = row.vendor
    return found


def vendor_names_of(record_type, names):
    """{phase: set of AVNI vendor names} from a tracking record or a Daily Reporting record."""
    found = defaultdict(set)
    if record_type == visits.TRACKING:
        for phase, question in TRACKING_VENDORS.items():
            found[phase].update(name for name in names.get(question, []) if name)
        return found
    for question, values in names.items():
        match = DAILY_VENDOR.match(question)
        phase = DAILY_WORD_PHASES.get(match.group(2).strip().lower()) if match else None
        if phase:
            found[phase].update(name for name in values if name)
    return found


def houses(slum_id, uuids=None, city_id=None):
    """{household uuid: AVNI facts of the house}; the newest tracking form wins, else the newest Daily Reporting."""
    base = live(slum_id)
    subjects = base.filter(kind="subject", subject_type__in=visits.HOUSEHOLD_TYPES)
    if uuids is not None:
        subjects = subjects.filter(external_id__in=list(uuids))
    house_rows = {row["external_id"]: row for row in subjects.values(*facts.RECORD_FIELDS)}
    toilet_records = base.filter(kind="program_encounter", encounter_type__in=(visits.TRACKING, visits.DAILY_REPORTING),
                                 subject_external_id__in=list(house_rows)).values(*facts.RECORD_FIELDS)
    by_house = defaultdict(list)
    for row in toilet_records:
        by_house[row["subject_external_id"]].append(row)
    chosen = {}
    for uuid, rows in by_house.items():
        tracking = [row for row in rows if row["encounter_type"] == visits.TRACKING]
        chosen[uuid] = facts.newest(tracking or rows)
    found, numbers, names = read_answers([row["id"] for row in chosen.values()])
    numbers_of = {uuid: normalize_household_number(row["household_number"]) or "" for uuid, row in house_rows.items()}
    legacy = facts.toilet_rows(slum_id, set(numbers_of.values()))
    if city_id is None:
        from master.models import Slum

        city_id = Slum.objects.filter(pk=slum_id).values_list("electoral_ward__administrative_ward__city_id", flat=True).first()
    counts_to = count_materials(city_id)
    vendors_map = vendors_by_city().get(city_id, {})
    sponsors_map = mapped(AvniSponsorName, "sponsor")
    result = {}
    for uuid, row in house_rows.items():
        record = chosen.get(uuid)
        answers = found[record["id"]] if record else {}
        house_numbers = numbers[record["id"]] if record else {}
        house_names = names[record["id"]] if record else {}
        counts = {}
        for question, values in house_numbers.items():
            if question in counts_to and values:
                counts[counts_to[question]] = add_count(counts.get(counts_to[question]), to_decimal(values[0]))
        vendor_names = vendor_names_of(record["encounter_type"], house_names) if record else {}
        vendors, unmapped = defaultdict(set), defaultdict(set)
        for phase, listed in vendor_names.items():
            for name in listed:
                if name in vendors_map:
                    vendors[phase].add(vendors_map[name].id)
                else:
                    unmapped[phase].add(name)
        sponsor_name = (house_names.get(SPONSOR_QUESTION) or [""])[0]
        old = legacy.get(numbers_of[uuid])
        result[uuid] = {
            "uuid": uuid, "number": numbers_of[uuid],
            "kit_type": kit_type_of((house_names.get(KIT_QUESTION) or [""])[0]),
            "kit_other": bool(OTHER_KIT.match(((house_names.get(KIT_QUESTION) or [""])[0] or "").strip())),
            "form": record["encounter_type"] if record else "",
            "counts": counts,
            "vendor_names": {phase: set(listed) for phase, listed in vendor_names.items() if listed},
            "vendors": dict(vendors), "unmapped": dict(unmapped),
            "avni_sponsor": sponsor_name, "sponsor": sponsors_map.get(sponsor_name),
            "toilet": facts.toilet_of(record, answers, old),
            "shifted_to": {phase: normalize_household_number(getattr(old, field))
                           for phase, field in SHIFTED_FIELDS.items() if old is not None and getattr(old, field)},
            "record_uuid": record["external_id"] if record else "",
        }
    return result


def challans(slum_ids):
    """The register's challans of these slums: uuid, number, day, phase, slum id and the houses served."""
    found = []
    for slum_id in slum_ids:
        rows = list(live(slum_id).filter(kind="subject", subject_type=visits.DELIVERY_REGISTER).values(*facts.RECORD_FIELDS))
        answers = facts.read([row["id"] for row in rows], facts.CHALLAN_QUESTIONS)
        for row in rows:
            got = answers[row["id"]]
            found.append({
                "uuid": row["external_id"], "number": facts.text(got, facts.NUMBER) or row["household_number"] or "",
                "day": facts.day_of(got, facts.DELIVERY_DATE) or visits.visit_day(row["record_datetime"] or row["created_at"]),
                "phase": REGISTER_PHASES.get(facts.text(got, facts.PHASE), ""), "phase_text": facts.text(got, facts.PHASE),
                "slum_id": slum_id,
                "house_uuids": facts.texts(got, facts.SERVED),
            })
    return found


def paper_states(slum_id):
    """{(kind, record uuid, household uuid): verified | exception | status} of the slum's papers in verification."""
    states = {}
    for item in Item.objects.filter(slum_id=slum_id).exclude(status=WITHDRAWN).only(
            "kind", "record_uuid", "household_uuid", "status", "exception"):
        state = ("exception" if item.exception else "verified") if item.status == VERIFIED else item.status
        states[(item.kind, item.record_uuid, item.household_uuid)] = state
    return states


def paper_state(states, kind, record_uuid, household_uuid=""):
    return states.get((kind, record_uuid, household_uuid), "missing")


def sponsor_projects(sponsor, slum):
    if sponsor is None:
        return []
    return list(SponsorProject.objects.filter(sponsor=sponsor, sponsorprojectdetails__slum=slum).distinct().order_by("id"))


def paper_ids(slum_id):
    """{(kind, record uuid, household uuid): verification Item id} of the slum's papers still in verification."""
    return {(kind, record, house): pk for pk, kind, record, house in Item.objects.filter(slum_id=slum_id).exclude(
        status=WITHDRAWN).values_list("pk", "kind", "record_uuid", "household_uuid")}


def avni_vendor_names(city):
    """Every vendor name the synced AVNI tracking and Daily Reporting forms of this city's slums pick."""
    from django.db.models import Q

    rows = Answer.objects.filter(
        record__is_voided=False, record__slum__electoral_ward__administrative_ward__city=city).filter(
        Q(question__name__in=list(TRACKING_VENDORS.values())) | Q(question__name__istartswith="Vendor name for")
    ).values_list("question__name", "value_text").distinct()
    return {name for question, name in answer_names(list(rows)) if name}
