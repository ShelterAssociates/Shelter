"""What is checked, read from the synced copy of AVNI for one slum. No AVNI calls."""

import hashlib
import json
from collections import defaultdict
from datetime import datetime, time

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from mastersheet.sheet import visits
from mastersheet.sheet.challans import PHASE_NAMES, REGISTER_PHASES
from mastersheet.extra_material import DELIVERIES, OUTSIDE, SHIFTED, SHIFTED_ON, SHIFTED_TO, deliveries, shifted_away
from mastersheet.sheet.legacy import normalize_household_number
from survey.models import Answer, Record
from survey.versions import current_version

REGISTER = visits.DELIVERY_REGISTER
TRACKING = visits.TRACKING
DAILY = visits.DAILY_REPORTING
FACTSHEET_FORM = "Family factsheet"
FORM_NAMES = {TRACKING: "Tracking form", DAILY: "Daily Reporting"}
HEAD_KEY = "group_og5bx85/Full_name_of_the_head_of_the_household"

NUMBER = "First name"
DELIVERY_DATE = "Delivery date"
PHASE = "Material phase"
SERVED = "Households served"
CHALLAN_PHOTO = "Challan photo"
CHALLAN_COMMENT = "Material delivery comments"
ITEMS = ("Phase 1 items given", "Phase 2 items given")
CHALLAN_QUESTIONS = (NUMBER, DELIVERY_DATE, PHASE, SERVED, CHALLAN_PHOTO, CHALLAN_COMMENT) + ITEMS

AGREEMENT_DATE = "Date of agreement"
CANCELLED_DATE = "Date on which agreement is cancelled"
WRITE_OFF = "Is the material written off ?"
COMPLETED_DATE = "Date on which toilet construction is complete"
AGREEMENT_PHOTOS = ("Photo of Agreement - Front", "Photo of Agreement - Back", "Photo of Agreement")
PHASE_DATES = {
    "p1": "Phase 1 delivery date (latest)",
    "p2": "Phase 2 delivery date (latest)",
    "p3": "Date on which door is given",
    "st": "Date on which septic tank is given",
}
TOILET_QUESTIONS = (AGREEMENT_DATE, CANCELLED_DATE, COMPLETED_DATE, SHIFTED) + AGREEMENT_PHOTOS + tuple(PHASE_DATES.values())
TOILET_QUESTIONS += (SHIFTED_ON,) + tuple(SHIFTED_TO.values()) + (WRITE_OFF,) + tuple(DELIVERIES.values())
TOILET_ROW_DATES = {
    "p1": "phase_one_material_date", "p2": "phase_two_material_date",
    "p3": "phase_three_material_date", "st": "septic_tank_date",
}

# Daily Reporting asks for the challan photos itself, one question per phase; matched by the start of the name.
DAILY_CHALLAN_PHOTOS = {"p1": "Chalan Photo(s) Phase 1", "p2": "Chalan Photo(s) Phase 2", "p3": "Chalan Photo(s) Phase 3"}

MONITORING_FORM = visits.MONITORING
MONITOR_PROJECT = "Project type"
MONITOR_PHASES = "If yes, how many phases of material have been provided?"
MONITOR_TICKS = {"1st phase": "p1", "2nd phase": "p2", "3rd phase": "p3"}
MONITORED_PHASES = ("p1", "p2", "p3")  # the form does not ask about the septic tank
MONITOR_PHOTO = "Photos"
MONITOR_ANSWERS = ("Construction stage ?", "Toilet in Use ?", "Is any repair required?", "Is the toilet connected?",
                   "Issue details", "Remarks", "Name of Surveyor")
MONITOR_QUESTIONS = (MONITOR_PROJECT, MONITOR_PHASES, MONITOR_PHOTO) + MONITOR_ANSWERS

FACTSHEET_PHOTOS = ("Family Photo", "Toilet Photo")
FACTSHEET_HEAD = "Name of the family head"
FACTSHEET_NUMBER = "Househhold number"
FACTSHEET_QUESTIONS = FACTSHEET_PHOTOS + (FACTSHEET_HEAD, FACTSHEET_NUMBER)

RECORD_FIELDS = (
    "id", "external_id", "subject_external_id", "subject_type", "encounter_type", "household_number",
    "household_id", "record_datetime", "cancel_datetime", "created_at", "last_modified_at",
    "created_by", "last_modified_by",
)


def iso(day):
    return day.isoformat() if day else None


def read(record_ids, names):
    """{record id: {question name: [(text, moment)]}} in the order the form holds them."""
    found = defaultdict(lambda: defaultdict(list))
    rows = Answer.objects.filter(record_id__in=list(record_ids), question__name__in=list(names))
    for record_id, name, text, moment in rows.order_by("record_id", "position", "id").values_list(
            "record_id", "question__name", "value_text", "value_date"):
        found[record_id][name].append((text, moment))
    return found


def texts(found, name):
    return [text for text, _ in found.get(name, []) if text]


def text(found, name):
    values = texts(found, name)
    return values[0].strip() if values else ""


def day_of(found, name):
    """The India day of a date answer."""
    for _, moment in found.get(name, []):
        if moment is not None:
            return visits.visit_day(moment)
    return None


def plain(found):
    """{question: [value]} of read(): a day for a date answer, the text for the rest."""
    return {question: [visits.visit_day(moment) if moment is not None else text for text, moment in values]
            for question, values in found.items()}


def photos(found, names):
    return [{"q": name, "url": url} for name in names for url in texts(found, name)]


def fingerprint(facts):
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def changes(old, new):
    """[{field, before, after}] for the facts that differ."""
    return [
        {"field": key, "before": old.get(key), "after": new.get(key)}
        for key in sorted(set(old) | set(new)) if old.get(key) != new.get(key)
    ]


def start_moment(start):
    return timezone.make_aware(datetime.combine(start, time.min))


def newest(rows):
    done = [row for row in rows if row["cancel_datetime"] is None]
    return max(done or rows, key=lambda row: (row["record_datetime"] or row["last_modified_at"] or timezone.now(), row["id"]))


def head_names(house_rows, slum_id):
    """{household record id: head of household} from the registration answers."""
    by_id = dict(HouseholdData.objects.filter(
        id__in=[row["household_id"] for row in house_rows if row["household_id"]]
    ).values_list("id", "rhs_data"))
    names = {}
    for row in house_rows:
        data = by_id.get(row["household_id"]) or {}
        names[row["id"]] = str(data.get(HEAD_KEY) or "").strip()
    return names


def toilet_rows(slum_id, numbers):
    """{normalised house number: ToiletConstruction row} for the houses asked for."""
    rows = ToiletConstruction.objects.filter(slum_id=slum_id).defer("written_off_uuid")     # works before the column is there
    return {
        normalize_household_number(row.household_number): row
        for row in rows if normalize_household_number(row.household_number) in numbers
    }


def toilet_of(row, found, legacy):
    """One household's toilet record: agreement, phase dates and where they came from."""
    dates = {phase: day_of(found, question) for phase, question in PHASE_DATES.items()}
    agreement, cancelled, completed = day_of(found, AGREEMENT_DATE), day_of(found, CANCELLED_DATE), day_of(found, COMPLETED_DATE)
    if legacy is not None:
        for phase, field in TOILET_ROW_DATES.items():
            dates[phase] = dates[phase] or getattr(legacy, field)
        agreement = agreement or legacy.agreement_date
        completed = completed or legacy.completion_date
    return {
        "uuid": row["external_id"] if row else "",
        "form": FORM_NAMES.get(row["encounter_type"], "") if row else "",
        "agreement": agreement,
        "cancelled": cancelled,
        "is_cancelled": bool(cancelled) or bool(legacy is not None and legacy.agreement_cancelled),
        # the entry writes the house off: agreement cancelled, material given and not shifted, toilet not completed
        "written_off": settings.WRITE_OFF_FROM_AVNI and bool(cancelled) and text(found, WRITE_OFF) == "Yes"
                       and not completed and not text(found, SHIFTED).lower().startswith("yes"),
        "completed": completed,
        "dates": dates,
        "extra_days": extra_days(found),
        "shifted": text(found, SHIFTED).lower().startswith("yes"),
        # phases whose challan names the receiving house: this house is not missing one
        "gave": [phase for phase, away in shifted_away(plain(found)).items() if not away.outside],
        "photos": photos(found, AGREEMENT_PHOTOS),
        "by": (row or {}).get("created_by") or "",
        "on": (row or {}).get("created_at"),
        "saved": (row or {}).get("last_modified_at"),
    }


def extra_days(found):
    """{phase: [day of each extra delivery on top of the normal one]}, phases without any left out."""
    days = {phase: [entry["day"] or entry["on"] for entry in deliveries(text(found, question))] for phase, question in DELIVERIES.items()}
    return {phase: [day for day in listed if day] for phase, listed in days.items() if any(listed)}


def later_saved(chosen, rows):
    """The other entries of the same house saved after the one that is read (the newest by visit date), last saved first."""
    if chosen is None or chosen["last_modified_at"] is None:
        return []
    found = [row for row in rows if row["id"] != chosen["id"] and row["cancel_datetime"] is None
             and row["last_modified_at"] and row["last_modified_at"] > chosen["last_modified_at"]]
    return sorted(found, key=lambda row: row["last_modified_at"], reverse=True)


def other_entry(row, form, fields):
    """An entry that is not read although it was saved later, and what it says differently."""
    return {"form": form, "day": iso(visits.visit_day(row["record_datetime"])), "saved": iso(visits.visit_day(row["last_modified_at"])),
            "fields": fields}


def toilet_differences(toilet, found):
    """Names of the dates another entry of the house gives that differ from the ones that are read."""
    read_days = [("agreement date", AGREEMENT_DATE, toilet["agreement"]), ("completion date", COMPLETED_DATE, toilet["completed"])]
    read_days += [("{} date".format(PHASE_NAMES[phase]), question, toilet["dates"].get(phase)) for phase, question in PHASE_DATES.items()]
    return [name for name, question, used in read_days if day_of(found, question) and day_of(found, question) != used]


def picture(slum_id, start):
    """Everything the checks need for one slum: challans, their households, toilet records and factsheets."""
    base = Record.objects.filter(slum_id=slum_id, is_voided=False, version=current_version(slum_id))
    challan_rows = list(base.filter(kind="subject", subject_type=REGISTER).values(*RECORD_FIELDS))
    answers = read([row["id"] for row in challan_rows], CHALLAN_QUESTIONS)
    challans = []
    for row in challan_rows:
        found = answers[row["id"]]
        day = day_of(found, DELIVERY_DATE) or visits.visit_day(row["record_datetime"] or row["created_at"])
        phase = REGISTER_PHASES.get(text(found, PHASE), "")
        challans.append({
            "uuid": row["external_id"],
            "number": text(found, NUMBER) or row["household_number"],
            "day": day,
            "phase": phase,
            "phase_name": PHASE_NAMES.get(phase, ""),
            "materials": sorted(value for name in ITEMS for value in texts(found, name)),
            "photos": photos(found, (CHALLAN_PHOTO,)),
            "comment": text(found, CHALLAN_COMMENT),
            "households": texts(found, SERVED),
            "in_scope": day is not None and day >= start,
            "by": row["created_by"] or "",
            "on": row["created_at"],
            "modified_by": row["last_modified_by"] or "",
            "modified_on": row["last_modified_at"],
        })
    served = {uuid for challan in challans if challan["in_scope"] for uuid in challan["households"]}

    toilet_records = list(base.filter(kind="program_encounter").filter(
        Q(encounter_type=TRACKING)
        | Q(encounter_type=DAILY, subject_external_id__in=served)
        | Q(encounter_type=DAILY, last_modified_at__gte=start_moment(start))
    ).values(*RECORD_FIELDS))
    by_house = defaultdict(list)
    for row in toilet_records:
        by_house[row["subject_external_id"]].append(row)
    chosen = {}
    for uuid, rows in by_house.items():
        tracking = [row for row in rows if row["encounter_type"] == TRACKING]
        chosen[uuid] = newest(tracking or rows)
    toilet_answers = read([row["id"] for row in chosen.values()], TOILET_QUESTIONS)

    wanted = served | set(chosen)
    listed_anywhere = listed_phases(wanted)
    house_rows = list(base.filter(
        kind="subject", subject_type__in=visits.HOUSEHOLD_TYPES, external_id__in=wanted
    ).values(*RECORD_FIELDS))
    heads = head_names(house_rows, slum_id)
    houses = {
        row["external_id"]: {
            "uuid": row["external_id"],
            "number": normalize_household_number(row["household_number"]) or "",
            "head": heads[row["id"]],
        } for row in house_rows
    }
    legacy = toilet_rows(slum_id, {house["number"] for house in houses.values()})

    toilets = {}
    for uuid, house in houses.items():
        row = chosen.get(uuid)
        toilet = toilet_of(row, toilet_answers[row["id"]] if row else {}, legacy.get(house["number"]))
        late = [day for day in [toilet["agreement"]] + list(toilet["dates"].values()) if day is not None and day >= start]
        if uuid in served or late:
            toilets[uuid] = toilet
    houses = {uuid: house for uuid, house in houses.items() if uuid in toilets}
    ignored = {uuid: later_saved(chosen.get(uuid), by_house[uuid]) for uuid in toilets if len(by_house.get(uuid, ())) > 1}
    ignored_answers = read([row["id"] for rows in ignored.values() for row in rows], TOILET_QUESTIONS)
    for uuid, rows in ignored.items():
        for row in rows:
            fields = toilet_differences(toilets[uuid], ignored_answers[row["id"]])
            if fields:
                toilets[uuid]["other"] = other_entry(row, FORM_NAMES[row["encounter_type"]], fields)
                break

    sheet_rows = list(base.filter(
        kind="program_encounter", encounter_type=FACTSHEET_FORM, subject_external_id__in=set(houses)
    ).values(*RECORD_FIELDS))
    sheets_by_house = defaultdict(list)
    for row in sheet_rows:
        sheets_by_house[row["subject_external_id"]].append(row)
    latest = {uuid: newest(rows) for uuid, rows in sheets_by_house.items()}
    sheet_answers = read([row["id"] for row in latest.values()], FACTSHEET_QUESTIONS)
    factsheets = {}
    for uuid, row in latest.items():
        found = sheet_answers[row["id"]]
        factsheets[uuid] = {
            "uuid": row["external_id"],
            "day": visits.visit_day(row["record_datetime"]),
            "head": text(found, FACTSHEET_HEAD),
            "number": normalize_household_number(text(found, FACTSHEET_NUMBER).split(".")[0]) if text(found, FACTSHEET_NUMBER) else "",
            "photos": photos(found, FACTSHEET_PHOTOS),
            "by": row["created_by"] or "",
            "on": row["created_at"],
            "saved": row["last_modified_at"],
        }
    ignored = {uuid: later_saved(latest[uuid], rows) for uuid, rows in sheets_by_house.items() if len(rows) > 1}
    ignored_answers = read([row["id"] for rows in ignored.values() for row in rows], FACTSHEET_QUESTIONS)
    for uuid, rows in ignored.items():
        used = sheet_answers[latest[uuid]["id"]]
        for row in rows:
            own = ignored_answers[row["id"]]
            fields = [name for name in FACTSHEET_QUESTIONS if texts(own, name) and texts(own, name) != texts(used, name)]
            if fields:
                factsheets[uuid]["other"] = other_entry(row, "Family factsheet", fields)
                break
    from verification.services.system_checks import number_key

    return {
        "challans": challans, "houses": houses, "toilets": toilets, "factsheets": factsheets, "listed": listed_anywhere,
        "elsewhere": elsewhere_in_city(slum_id, [challan for challan in challans if challan["in_scope"]], number_key),
        "monitoring": monitoring_visits(base, houses, start, toilets),
        "missing": missing_households(served - set(houses), slum_id),
    }


def updated_for_later_phase(phases, updated, dates, start):
    """True when a form was updated on or after the day a phase it ticks was given, that day being in scope."""
    return updated is not None and any(dates.get(phase) and start <= dates[phase] <= updated for phase in phases)


def monitoring_visits(base, houses, start, toilets):
    """{household uuid: [toilet monitoring visit]} on or after the start day, newest first. Cup (MHM) visits are left out.
    An older visit is kept when its form was updated later for a phase given on or after the start day."""
    rows = list(base.filter(kind="encounter", encounter_type=MONITORING_FORM, subject_external_id__in=list(houses),
                            cancel_datetime__isnull=True).values(*RECORD_FIELDS))
    answers = read([row["id"] for row in rows], MONITOR_QUESTIONS)
    found = defaultdict(list)
    for row in rows:
        day = visits.visit_day(row["record_datetime"])
        own = answers[row["id"]]
        if day is None or text(own, MONITOR_PROJECT) == "MHM":
            continue
        phases = sorted({MONITOR_TICKS[value] for value in texts(own, MONITOR_PHASES) if value in MONITOR_TICKS})
        updated = visits.visit_day(row["last_modified_at"])
        dates = toilets.get(row["subject_external_id"], {}).get("dates", {})
        if day < start and not updated_for_later_phase(phases, updated, dates, start):
            continue
        found[row["subject_external_id"]].append({
            "uuid": row["external_id"], "day": day, "project": text(own, MONITOR_PROJECT),
            "phases": phases, "updated": updated, "saved": row["last_modified_at"],
            "photos": photos(own, (MONITOR_PHOTO,)),
            "answers": {name: text(own, name) for name in MONITOR_ANSWERS if text(own, name)},
            "by": row["created_by"] or "", "on": row["created_at"],
        })
    for rows_of in found.values():
        rows_of.sort(key=lambda visit: (visit["day"], visit["uuid"]), reverse=True)
    return dict(found)


def elsewhere_in_city(slum_id, challans, number_key):
    """{challan uuid: [slum names]} of live challans in other slums of the same city with the same number on the same
    day, or the same photo. One challan often covers households of several slums, so this is shown, not flagged."""
    if not challans:
        return {}
    city_id = Record.objects.filter(slum_id=slum_id).values_list("city_id", flat=True).first()
    rows = list(Record.objects.filter(kind="subject", subject_type=REGISTER, is_voided=False, city_id=city_id)
                .exclude(slum_id=slum_id).values("id", "slum_name"))
    found = read([row["id"] for row in rows], (NUMBER, DELIVERY_DATE, CHALLAN_PHOTO))
    by_key, by_photo = defaultdict(set), defaultdict(set)
    for row in rows:
        own = found[row["id"]]
        by_key[(number_key(text(own, NUMBER)), day_of(own, DELIVERY_DATE))].add(row["slum_name"])
        for url in texts(own, CHALLAN_PHOTO):
            by_photo[url].add(row["slum_name"])
    result = {}
    for challan in challans:
        names = set(by_key.get((number_key(challan["number"]), challan["day"]), set())) if challan["number"] else set()
        for photo in challan["photos"]:
            names |= by_photo.get(photo["url"], set())
        if names:
            result[challan["uuid"]] = sorted(name for name in names if name)
    return result


def listed_phases(uuids):
    """{(household uuid, phase)} named on any live challan of any slum or date: a challan in a neighbouring
    slum's register, or from before the start day, still counts as the challan for that phase."""
    if not uuids:
        return set()
    rows = Answer.objects.filter(
        question__name=SERVED, value_text__in=list(uuids), record__kind="subject", record__subject_type=REGISTER,
        record__is_voided=False,
    ).values_list("record_id", "value_text")
    by_record = defaultdict(set)
    for record_id, uuid in rows:
        by_record[record_id].add(uuid)
    phases = read(list(by_record), (PHASE,))
    return {(uuid, REGISTER_PHASES.get(text(phases[record_id], PHASE), "")) for record_id, uuids_on in by_record.items()
            for uuid in uuids_on}


def daily_challans(uuids):
    """{(household uuid, phase)} whose Daily Reporting entry holds a challan photo for that phase."""
    if not uuids:
        return set()
    entries = Answer.objects.filter(
        record__kind="program_encounter", record__encounter_type=DAILY, record__subject_external_id__in=list(uuids),
        record__is_voided=False, record__cancel_datetime__isnull=True,
    ).exclude(value_text="")
    return {(uuid, phase) for phase, question in DAILY_CHALLAN_PHOTOS.items()
            for uuid in entries.filter(question__name__startswith=question).values_list("record__subject_external_id", flat=True)}


def missing_households(uuids, slum_id):
    """{uuid: why a household named on a challan cannot be used}."""
    if not uuids:
        return {}
    reasons = {uuid: "The household is not in the synced copy" for uuid in uuids}
    for uuid, voided, slum in Record.objects.filter(kind="subject", external_id__in=uuids).values_list(
            "external_id", "is_voided", "slum_id"):
        if voided:
            reasons[uuid] = "The household is voided in AVNI"
        elif slum != slum_id:
            reasons[uuid] = "The household belongs to another slum"
    return reasons
