"""What AVNI says about each house and challan, read from the synced copy. No AVNI calls, nothing written."""

import datetime
import re
from collections import defaultdict

from django.db.models import Q

from invoices import extra, periods
from invoices.models import AvniCount, AvniSponsorName, AvniVendorName
from invoices.money import to_decimal
from mastersheet.extra_material import CAME_FROM, DELIVERIES, shift_sources, shifted_away
from mastersheet.sheet import visits
from mastersheet.sheet.challans import REGISTER_PHASES, houses_of_subjects
from mastersheet.sheet.legacy import normalize_household_number
from mastersheet.writeoff import WRITTEN_OFF
from sponsor.models import SponsorProject
from survey.models import Answer, ConceptAlias, Record
from survey.versions import current_version
from verification.models import CHALLAN, CHALLAN_HOUSE, REJECTED, VERIFIED, WITHDRAWN, Item
from verification.services import facts, steps

TRACKING_VENDORS = {"p1": "Phase 1 vendors", "p2": "Phase 2 vendors", "p3": "Phase 3 vendors"}
KIT_QUESTION = "Type of material support provided"
SPONSOR_QUESTION = "Select Sponsor Details"
DAILY_VENDOR = re.compile(r"^Vendor name for (\w+) for (.+?)\s*\??$", re.I)
DAILY_DOOR_VENDOR = re.compile(r"^Third Phase Vendor \w+$", re.I)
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
        phase = DAILY_WORD_PHASES.get(match.group(2).strip().lower()) if match else "p3" if DAILY_DOOR_VENDOR.match(question) else None
        if phase:
            found[phase].update(name for name in values if name)
    return found


class Names:
    """What one city calls AVNI's count questions, vendors and sponsors."""

    def __init__(self, slum_id, city_id=None):
        if city_id is None:
            from master.models import Slum

            city_id = Slum.objects.filter(pk=slum_id).values_list("electoral_ward__administrative_ward__city_id", flat=True).first()
        self.counts_to = count_materials(city_id)
        self.vendors = vendors_by_city().get(city_id, {})


def entry_facts(record, numbers, names, known):
    """What one toilet form entry says was given: kit, counts by material, vendors by phase. known: Names."""
    counts = {}
    for question, values in numbers.items():
        if question in known.counts_to and values:
            material = known.counts_to[question]
            counts[material] = add_count(counts.get(material), to_decimal(values[0]))
    vendor_names = vendor_names_of(record["encounter_type"], names) if record else {}
    vendors, unmapped = defaultdict(set), defaultdict(set)
    for phase, listed in vendor_names.items():
        for name in listed:
            if name in known.vendors:
                vendors[phase].add(known.vendors[name].id)
            else:
                unmapped[phase].add(name)
    kit = ((names.get(KIT_QUESTION) or [""])[0] or "").strip()
    return {
        "kit_type": kit_type_of(kit), "kit_other": bool(OTHER_KIT.match(kit)), "form": record["encounter_type"] if record else "",
        "counts": counts, "vendor_names": {phase: set(listed) for phase, listed in vendor_names.items() if listed},
        "vendors": dict(vendors), "unmapped": dict(unmapped)}


def giving_entries(slum_id, uuids, numbers_of, city_id=None):
    """{household uuid: [entry_facts with "dates" and "away"]}: every Tracking entry of these houses that shifted material, the
    newest first. A house that started again has its new material on a newer entry."""
    records = {row["id"]: row for row in live(slum_id).filter(
        kind="program_encounter", encounter_type=visits.TRACKING, subject_external_id__in=list(uuids),
        cancel_datetime=None).values(*facts.RECORD_FIELDS)}
    answers, numbers, names = read_answers(records)
    known, found = Names(slum_id, city_id), defaultdict(list)
    for row in sorted(records.values(), key=lambda row: (
            row["record_datetime"].timestamp() if row["record_datetime"] else 0, row["id"]), reverse=True):
        away = shifted_away(facts.plain(answers[row["id"]]), None, numbers_of)
        if away:
            found[row["subject_external_id"]].append(dict(
                entry_facts(row, numbers[row["id"]], names[row["id"]], known), away=away,
                dates={phase: facts.day_of(answers[row["id"]], question) for phase, question in facts.PHASE_DATES.items()}))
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
    chosen, others, old_form = {}, {}, {}
    for uuid, rows in by_house.items():
        tracking = [row for row in rows if row["encounter_type"] == visits.TRACKING]
        chosen[uuid] = facts.newest(tracking or rows)
        others[uuid] = [row for row in tracking if row["id"] != chosen[uuid]["id"] and row["cancel_datetime"] is None]
        old_form[uuid] = [row for row in rows if tracking and row["encounter_type"] == visits.DAILY_REPORTING and row["cancel_datetime"] is None]
    found, numbers, names = read_answers([row["id"] for row in chosen.values()] + [
        row["id"] for group in (others, old_form) for rows in group.values() for row in rows])
    numbers_of = {uuid: normalize_household_number(row["household_number"]) or "" for uuid, row in house_rows.items()}
    legacy = facts.toilet_rows(slum_id, set(numbers_of.values()))
    known = Names(slum_id, city_id)
    sponsors_map = mapped(AvniSponsorName, "sponsor")
    away_numbers = numbers_of if uuids is None else shifted_numbers(found.values())
    def house_facts(uuid, record, old):
        answers = found[record["id"]] if record else {}
        house_names = names[record["id"]] if record else {}
        sponsor_name = (house_names.get(SPONSOR_QUESTION) or [""])[0]
        away = shifted_away(facts.plain(answers), old, away_numbers)
        return dict(entry_facts(record, numbers[record["id"]] if record else {}, house_names, known), **{
            "uuid": uuid, "number": numbers_of[uuid],
            "avni_sponsor": sponsor_name, "sponsor": sponsors_map.get(sponsor_name),
            "toilet": facts.toilet_of(record, answers, old),
            "left": {phase: went for phase, went in shifted_away(facts.plain(answers), None, away_numbers, ever=True).items() if phase not in away},
            "shifted_to": {phase: ", ".join(went.to) for phase, went in away.items() if not went.outside}, "away": away,
            "record_uuid": record["external_id"] if record else "",
            "extra": extras_of(answers, known.counts_to, known.vendors),
            "came_from": shift_sources(facts.text(answers, CAME_FROM)),
            "written_off": is_written_off(old),
        })

    result = {}
    for uuid, row in house_rows.items():
        record, old = chosen.get(uuid), legacy.get(numbers_of[uuid])
        earlier = earlier_entries(others.get(uuid, ()), found)
        first = old_form_agreement(old_form.get(uuid), (earlier or [record])[0], old, lambda entry, row: house_facts(uuid, entry, row))
        if not earlier and first is None:
            result[uuid] = house_facts(uuid, record, old)
            again = again_in_old_form(old_form.get(uuid), found, result[uuid]["toilet"]["cancelled"])
            if again:
                result[uuid]["again_in_old_form"] = again
            continue
        # The toilet row has one set of dates for all agreements, so each period is read from its own entry only.
        before = ([first] if first else []) + [house_facts(uuid, entry, None) for entry in earlier]
        newest = result[uuid] = house_facts(uuid, record, None)
        newest["written_off"] = newest["toilet"]["written_off"]
        for house in before:
            house["written_off"] = house["written_off"] or house["toilet"]["written_off"]
        cancelled = [house for house in before if house["toilet"]["cancelled"] and not house["toilet"]["shifted"]]
        if is_written_off(old) and cancelled and not (first and first["written_off"]):
            (newest if newest["toilet"]["cancelled"] else cancelled[-1])["written_off"] = True       # an old write-off: only the row says it
        periods.make_periods(before, newest, by_delivery=first is not None)
    return result


def is_written_off(row):
    return row is not None and str(row.status or "").strip() == WRITTEN_OFF


def old_form_agreement(rows, record, old, facts_for):
    """The facts of a house's first agreement when it is in Daily Reporting and the next one in Tracking, else None. record: the
    next one's entry; old: the toilet row. Most houses with both forms have ONE agreement, copied from one form to the other. So
    the first must be cancelled or written off with its material still at the house, and everything of the next, its agreement
    and its deliveries, must be later."""
    if not rows or shifted_away({}, old, {}):
        return None
    toilet = facts_for(record, None)["toilet"]
    written = is_written_off(old) and not toilet["cancelled"]       # else the row can be about the next one
    start = periods.start(toilet)
    for row in sorted(rows, key=lambda row: (row["record_datetime"].timestamp() if row["record_datetime"] else 0, row["id"]), reverse=True):
        house = facts_for(row, old if written else None)
        its, given = house["toilet"], periods.given_days(house["toilet"])
        if start is None or not given or not (its["cancelled"] or written and toilet["agreement"]) or house["away"] and not any(
                went.outside for went in house["away"].values()):
            continue
        if max(given) < min([start] + periods.given_days(toilet)) and (its["cancelled"] is None or its["cancelled"] <= start):
            return house
    return None


def again_in_old_form(rows, found, cancelled):
    """The day of a new agreement entered in Daily Reporting after the one in Tracking was cancelled, or None."""
    days = [periods.start(facts.toilet_of(row, found[row["id"]], None)) for row in rows or () if cancelled
            and not facts.day_of(found[row["id"]], facts.CANCELLED_DATE)]
    return min((day for day in days if day and day >= cancelled), default=None)


def earlier_entries(rows, found):
    """The Tracking entries of a house's earlier agreements, oldest first; [] unless the material of one stays billed at this
    house: cancelled with its material there, or gone outside the slum. An entry whose material went to a house of the slum counts
    only next to such a one: alone, the shift says where the material is."""
    ended = []
    for row in rows:
        answers = found[row["id"]]
        said = facts.text(answers, facts.SHIFTED)
        cancelled, moved = facts.day_of(answers, facts.CANCELLED_DATE), said.lower().startswith("yes") and said != facts.OUTSIDE
        if cancelled or said.lower().startswith("yes"):
            ended.append((facts.day_of(answers, facts.AGREEMENT_DATE) or datetime.date.min, row["record_datetime"].timestamp()
                          if row["record_datetime"] else 0, row["id"], row, moved))
    ended.sort(key=lambda one: one[:3])
    return [one[3] for one in ended] if any(not one[4] for one in ended) else []


def shifted_numbers(entries):
    """{uuid: number} of the houses these entries name as the place their material went to."""
    named = {uuid for answers in entries for went in shifted_away(facts.plain(answers)).values() for uuid in went.houses}
    return houses_of_subjects(named) if named else {}


def extras_of(answers, counts_to, vendors_map):
    """{phase: [extra delivery]} of a house that received shifted material; {} for every other house."""
    found = {phase: extra.deliveries(facts.text(answers, question), counts_to, vendors_map)
             for phase, question in DELIVERIES.items()}
    return {phase: listed for phase, listed in found.items() if listed}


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


def papers(slum_id, chains=None):
    """({key: state}, {key: what an unverified paper waits for}) of the slum's papers in verification.
    key: (kind, record uuid, household uuid); state: verified | exception | the item's status."""
    chains = chains if chains is not None else steps.chains()
    states, waits = {}, {}
    for item in Item.objects.filter(slum_id=slum_id).exclude(status=WITHDRAWN).only(
            "kind", "record_uuid", "household_uuid", "status", "exception", "step_order", "city_id"):
        key = (item.kind, item.record_uuid, item.household_uuid)
        states[key] = ("exception" if item.exception else "verified") if item.status == VERIFIED else item.status
        if item.status != VERIFIED:
            waits[key] = waits_for(item, chains)
    for kind, record_uuid, household_uuid in waits:
        if kind == CHALLAN_HOUSE and states.get((CHALLAN, record_uuid, "")) == REJECTED:
            waits[(kind, record_uuid, household_uuid)] = WITH_CHALLAN
    return states, waits


NOT_THERE, SENT_BACK = "not in data verification yet", "sent back to the field team"
WITH_CHALLAN = "checked again when the challan comes again"
NO_PHASE = "its phase is not known"


def waits_for(item, chains=None):
    """Who an unverified paper waits for, in words: "waiting for the data team"."""
    if item.status == REJECTED:
        return SENT_BACK
    level = steps.waiting_for(item, chains)
    return "waiting for {}".format(level) if level else "no level is set to check it"


def once_on(slum_id):
    """{(challan uuid, household uuid)} of the house lines data verification took back: that challan no longer names the house."""
    return set(Item.objects.filter(slum_id=slum_id, kind=CHALLAN_HOUSE, status=WITHDRAWN).values_list("record_uuid", "household_uuid"))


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
        Q(question__name__in=list(TRACKING_VENDORS.values()) + list(extra.VENDOR_QUESTIONS)) | Q(question__name__istartswith="Vendor name for")
    ).values_list("question__name", "value_text").distinct()
    return {name for question, name in answer_names(list(rows)) if name}
