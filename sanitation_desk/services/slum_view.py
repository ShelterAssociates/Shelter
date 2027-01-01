"""What the desk shows for one slum: its AVNI locations, its challans, its households, and suggestions.

Challans, households and their entries come from the synced survey copy; a record is read live from AVNI
when it is opened, and again before anything is saved (challan_io). The page says when the copy was synced.
"""

import re
from collections import defaultdict

from mastersheet import extra_material
from mastersheet.sheet import visits
from mastersheet.sheet.legacy import normalize_household_number
from sanitation_desk.services import daily_rules, days, live, register, register_rules
from survey.models import Answer, Record, SlumAlias
from survey.window import HOUSEHOLD_SUBJECT_TYPES
from survey.versions import current_version
from verification.services import system_checks

PROVIDER = "avni"
TRACKING_QUESTIONS = (register.STATUS, register.GIVEN, register.SHIFTED, register.IS_SHIFTED, register.SHIFTED_ON,
                      register.WRITE_OFF) + tuple(extra_material.DELIVERIES.values()) + tuple(
    register.ITEMS.values()) + tuple(register.PHASE_DATE.values()) + tuple(register.SHIFTED_TO.values())
MULTI = (register.GIVEN,) + tuple(register.ITEMS.values()) + tuple(register.SHIFTED_TO.values())
# The household's forms the desk can correct, by the visit type the synced copy stores them under.
ENTRY_KINDS = {register.TRACKING: "tracking", "Daily Reporting": "daily", "Family factsheet": "factsheet"}
DAILY_COMPLETED, DAILY_CANCELLED = daily_rules.OTHER_DATES[1], daily_rules.OTHER_DATES[3]
DAILY_QUESTIONS = tuple(phase["gate"] for phase in daily_rules.PHASES) + tuple(
    item["date"] for phase in daily_rules.PHASES for item in phase["materials"]) + (DAILY_COMPLETED, DAILY_CANCELLED)


def locations(slum):
    """AVNI location uuids of a slum, the primary one first (a re-surveyed slum has two)."""
    return list(SlumAlias.objects.filter(slum=slum, provider=PROVIDER).order_by("-is_primary", "external_id")
                .values_list("external_id", flat=True))


# -- households from the synced copy --------------------------------------------

def households(slum):
    """{household uuid: {uuid, number, tracking, synced_on}}; `tracking` is shaped like an AVNI record, or None."""
    version = current_version(slum.id)
    live_records = Record.objects.filter(slum=slum, is_voided=False, version=version)
    found = {}
    for uuid, number, synced in live_records.filter(kind="subject", subject_type=register.HOUSEHOLD_TYPE).values_list(
            "external_id", "household_number", "synced_on"):
        found[uuid] = {"uuid": uuid, "number": number or uuid, "tracking": None, "daily": None, "forms": {}, "synced_on": synced}

    # Entries are found by their household, not by the slum they were stored under: a household moved to this slum
    # brings its entries along. Households whose every sanitation enrolment is voided have no entries to show.
    enrolled = Record.objects.filter(kind="enrolment", subject_external_id__in=list(found), program=register.PROGRAM)
    closed = set(enrolled.filter(is_voided=True).values_list("subject_external_id", flat=True)) - set(
        enrolled.filter(is_voided=False).values_list("subject_external_id", flat=True))
    all_entries = defaultdict(list)      # every done visit per (household, form), newest first
    entries = Record.objects.filter(kind="program_encounter", subject_external_id__in=[uuid for uuid in found if uuid not in closed],
                                    encounter_type__in=list(ENTRY_KINDS), is_voided=False, cancel_datetime__isnull=True,
                                    record_datetime__isnull=False)
    for row in entries.values("id", "external_id", "subject_external_id", "encounter_type", "record_datetime",
                              "last_modified_at", "synced_on", "version"):
        all_entries[(row["subject_external_id"], ENTRY_KINDS[row["encounter_type"]])].append(row)
    newest, counts = {}, {}
    for key, rows in all_entries.items():
        # newest visit first; on one visit time the latest change, then the uuid, so the choice never depends on order
        rows.sort(key=lambda row: (row["record_datetime"], row["last_modified_at"] or row["record_datetime"], row["external_id"]),
                  reverse=True)
        seen, kept = set(), []
        for row in rows:      # one row per entry: an entry held in two data versions counts once
            if row["external_id"] not in seen:
                seen.add(row["external_id"])
                kept.append(row)
        all_entries[key], newest[key], counts[key] = kept, kept[0], len(kept)
    tracking_answers = copy_answers([row["id"] for (house, kind), row in newest.items() if kind == "tracking"], TRACKING_QUESTIONS)
    daily_ids = [row["id"] for (house, kind), rows in all_entries.items() if kind == "daily" for row in rows]
    daily_answers = copy_answers(daily_ids, DAILY_QUESTIONS)
    for (household, kind), row in newest.items():
        if household not in found:
            continue
        entry = found[household]
        entry["forms"][kind] = {"uuid": row["external_id"], "changed": row["last_modified_at"] or row["record_datetime"]}
        entry.setdefault("counts", {})[kind] = counts[(household, kind)]
        entry.setdefault("all_entries", {})[kind] = [{"uuid": other["external_id"], "day": days.iso(other["record_datetime"]),
                                                      "day_shown": days.show(other["record_datetime"])}
                                                     for other in all_entries[(household, kind)]]
        if kind == "tracking":
            entry["tracking"] = as_record(row, tracking_answers[row["id"]])
            entry["synced_on"] = row["synced_on"]
            entry["entries"] = counts[(household, kind)]
        elif kind == "daily":
            # The old form was often filled more than once, each time with some materials: the summary uses them all.
            merged = {}
            for other in reversed(all_entries[(household, kind)]):
                for name, values in daily_answers[other["id"]].items():
                    if values:
                        merged[name] = values
            entry["daily"] = as_record(row, merged)
    return found


def copy_answers(record_ids, questions):
    """{record id: {question: [values]}} for these questions; a date is its India day.

    mastersheet.sheet.visits.answers reads a stored instant as its UTC day, which is the day
    before for every date the phone app saved (India midnight is 18:30 UTC the evening before).
    """
    found = defaultdict(lambda: defaultdict(list))
    rows = Answer.objects.filter(record_id__in=list(record_ids), question__name__in=list(questions))
    for record_id, name, text, moment in rows.order_by("record_id", "position", "id").values_list(
            "record_id", "question__name", "value_text", "value_date"):
        found[record_id][name].append(days.to_day(moment) if moment is not None else text)
    return found


def as_record(row, answers):
    observations = {}
    for name, values in answers.items():
        observations[name] = list(values) if name in MULTI else visits.first(values)
    return {"ID": row["external_id"], "observations": observations, "when": row["record_datetime"],
            "modified": row["last_modified_at"], "from_copy": True}


def freshness(found):
    """When the oldest part of the copy shown was last synced (None for an empty slum)."""
    stamps = [row["synced_on"] for row in found.values() if row["synced_on"]]
    return min(stamps) if stamps else None


def natural(number):
    """Sort key that puts 9 before 10 and 12A after 12."""
    text = normalize_household_number(number) or ""
    digits = "".join(ch for ch in text if ch.isdigit())
    return (int(digits) if digits else 10 ** 9, text)


def summary(tracking, phase):
    """One line of what the household's tracking entry holds for a phase."""
    if tracking is None:
        return ""
    observations = tracking.get("observations") or {}
    parts = [phase + " " + (days.show(observations.get(register.PHASE_DATE[phase])) or "no date")]
    concept = register.items_concept(phase)
    if concept:
        parts.append(", ".join(register.as_list(observations.get(concept))) or "no materials")
    return " · ".join(parts)


def household_rows(slum, found=None, open_notes=None):
    """One row per household for the Households tab: its newest tracking entry from the copy, newest change first."""
    found = households(slum) if found is None else found
    open_notes = open_notes or {}
    rows = []
    for uuid, row in found.items():
        tracking = row["tracking"]
        if tracking:
            observations = tracking["observations"]
            status = observations.get(register.STATUS) or ""
            given = register.as_list(observations.get(register.GIVEN))
            dates = {phase: days.show(observations.get(concept)) for phase, concept in register.PHASE_DATE.items()
                     if observations.get(concept)}
        else:
            status, given, dates = daily_summary(row["daily"])
        stamps = [info["changed"] for info in row["forms"].values() if info["changed"]]
        stamp = max(stamps) if stamps else None
        rows.append({
            "uuid": uuid, "number": row["number"], "entry": tracking["ID"] if tracking else "",
            "forms": {kind: info["uuid"] for kind, info in row["forms"].items()},
            "entries": row.get("entries", 0), "counts": row.get("counts", {}), "all_entries": row.get("all_entries", {}),
            "status": status, "given": given, "dates": dates,
            "updated": stamp.isoformat() if stamp else "", "updated_shown": days.show(stamp) if stamp else "",
            "notes": open_notes.get(uuid, 0),
        })
    rows.sort(key=lambda entry: (entry["updated"], ), reverse=True)
    return rows


def daily_summary(daily):
    """(status, phases given, {phase: date shown}) of a household that has only the old daily reporting entry."""
    if not daily:
        return "", [], {}
    observations = daily["observations"]
    names = ("Phase 1", "Phase 2")
    given, dates = [], {}

    def note(phase, values):
        found = [day for day in (days.to_day(observations.get(concept)) for concept in values) if day]
        if found:
            dates[phase] = days.show(max(found))
        return bool(found)

    for name, phase in zip(names, daily_rules.PHASES):
        dated = note(name, [item["date"] for item in phase["materials"]])
        if dated or observations.get(phase["gate"]) == "Yes":
            given.append(name)
    for name, item in zip(("Phase 3 (door)", "Septic tank"), daily_rules.PHASES[2]["materials"]):
        if note(name, [item["date"]]):
            given.append(name)
    status = "Agreement cancelled" if observations.get(DAILY_CANCELLED) else (
        "Toilet completed" if observations.get(DAILY_COMPLETED) else "")
    return status, given, dates


# -- suggestions ----------------------------------------------------------------

def candidates(slum, challan, challans, phase=None, materials=None, day=None, found=None):
    """Households not on the challan, split into those the form would list and those it would not (with why)."""
    observations = challan.get("observations") or {}
    phase = phase or observations.get(register.PHASE)
    if materials is None:
        materials = register.as_list(observations.get(register.items_concept(phase))) if register.items_concept(phase) else []
    day = days.to_day(observations.get(register.DATE)) if day is None else days.to_day(day)       # "" = cleared on screen
    found = households(slum) if found is None else found
    on_challan = set(register.as_list(observations.get(register.HOUSEHOLDS)))
    result = {"fits": [], "attention": [], "ready": phase in register.PHASES and day is not None}
    if not result["ready"]:
        return result
    others = register_rules.OtherChallans(challans, challan.get("ID"), phase, materials)
    for uuid, row in found.items():
        if uuid in on_challan:
            continue
        judged = register_rules.household_reason(row["tracking"], phase, materials, day, uuid=uuid, others=others)
        reason = judged.text if judged else ""
        entry = {"uuid": uuid, "number": row["number"], "summary": summary(row["tracking"], phase), "reason": reason}
        result["attention" if reason else "fits"].append(entry)
    for rows in (result["fits"], result["attention"]):
        rows.sort(key=lambda entry: natural(entry["number"]))
    return result


def missing_challans(slum, challans, found=None):
    """Households whose tracking entry has a phase given and dated, with no challan of that phase."""
    found = households(slum) if found is None else found
    covered = set()
    for challan in challans:
        observations = challan.get("observations") or {}
        for uuid in register.as_list(observations.get(register.HOUSEHOLDS)):
            covered.add((uuid, observations.get(register.PHASE)))
    rows = []
    for uuid, row in found.items():
        tracking = row["tracking"]
        if tracking is not None:
            if tracking["observations"].get(register.STATUS) == register.CANCELLED:
                continue
            given = register.as_list(tracking["observations"].get(register.GIVEN))
            phase_days = {phase: days.to_day(tracking["observations"].get(register.PHASE_DATE[phase])) for phase in given
                          if phase in register.PHASE_DATE}
        else:       # only the old daily reporting entry: the same phases and dates the Households tab shows
            status, given, shown = daily_summary(row["daily"])
            if status == "Agreement cancelled":
                continue
            phase_days = {phase: days.strict_day(text) for phase, text in shown.items()}
        for phase in given:
            if phase not in register.PHASES or (uuid, phase) in covered:
                continue
            day = phase_days.get(phase)
            if day is None:
                continue
            if tracking is not None and register_rules.came_by_shifting(tracking["observations"], phase):
                continue        # it came by shifting: it is on the giving household's challan (W11)
            if tracking is not None and register_rules.went_by_shifting(tracking["observations"], phase):
                continue        # it was shifted away: the challan names the receiving household
            rows.append({
                "uuid": uuid, "number": row["number"], "phase": phase, "day": day.isoformat(), "day_shown": days.show(day),
                "summary": summary(tracking, phase) if tracking else "from daily reporting: {} {}".format(phase, days.show(day)),
                "fits": fitting(challans, tracking, phase, day) if tracking else [],
            })
    rows.sort(key=lambda entry: (entry["day"], natural(entry["number"])), reverse=True)
    return rows


def fitting(challans, tracking, phase, day):
    """Challans this household could go on without a warning: same phase, materials covered, date within the window."""
    fits = []
    for challan in challans:
        observations = challan.get("observations") or {}
        if observations.get(register.PHASE) != phase or days.to_day(observations.get(register.DATE)) is None:
            continue
        concept = register.items_concept(phase)
        materials = register.as_list(observations.get(concept)) if concept else []
        if register_rules.household_reason(tracking, phase, materials, observations.get(register.DATE)) is None:
            fits.append({"uuid": challan.get("ID"), "number": live.number(challan), "day_shown": days.show(observations.get(register.DATE))})
    return fits


SEPARATORS = re.compile(r"[,;\t\r\n]+")


def split_numbers(text):
    """House numbers as typed or pasted: separated by commas, semicolons, tabs or new lines, or by spaces between
    numbers. A short letter part typed apart belongs to the number before it ("12 A" is 12A). Same rule as match.js."""
    numbers = []
    for piece in SEPARATORS.split(str(text or "")):
        for token in piece.split():
            if numbers and token.isalpha() and len(token) <= 2 and numbers[-1][-1:].isdigit() and starts_here(numbers, piece):
                numbers[-1] += token
            else:
                numbers.append(token)
    return numbers


def starts_here(numbers, piece):
    """True while the number before still belongs to this piece (a letter never joins across a comma)."""
    return numbers[-1] in piece.split()


def resolve_numbers(slum, text, found=None):
    """Match typed or pasted household numbers (or uuids) against the slum. Nothing ambiguous is guessed."""
    found = households(slum) if found is None else found
    by_number = {}
    for uuid, row in found.items():
        by_number.setdefault((normalize_household_number(row["number"]) or "").upper(), []).append(row)
    result = {"found": [], "missing": [], "ambiguous": []}
    seen, said = set(), set()
    for piece in split_numbers(text):
        key = (normalize_household_number(piece) or "").upper()
        if key in said:
            continue        # typed twice: said once
        said.add(key)
        if piece in found:
            matches = [found[piece]]
        else:
            matches = by_number.get((normalize_household_number(piece) or "").upper(), [])
        if not matches:
            result["missing"].append(piece)
        elif len(matches) > 1:
            result["ambiguous"].append({"text": piece, "matches": sorted(row["number"] for row in matches)})
        elif matches[0]["uuid"] not in seen:
            seen.add(matches[0]["uuid"])
            result["found"].append({"uuid": matches[0]["uuid"], "number": matches[0]["number"]})
    return result


# -- challans, from the synced copy ---------------------------------------------------

CHALLAN_QUESTIONS = (register.NUMBER, register.DATE, register.PHASE, register.HOUSEHOLDS, register.PHOTO, register.COMMENTS) + tuple(
    register.ITEMS.values())
CHALLAN_LISTS = (register.HOUSEHOLDS, register.PHOTO) + tuple(register.ITEMS.values())


def copy_challans(slum):
    """The slum's live challans as the synced copy holds them, shaped like AVNI records.

    The list page reads these, so opening it asks AVNI nothing. A challan is read from AVNI itself when it is
    opened for editing, and again before anything is saved.
    """
    newest = {}       # a delivery belongs to the slum whatever its survey version: the newest stored version of each challan
    for row in Record.objects.filter(slum=slum, kind="subject", subject_type=register.SUBJECT_TYPE).order_by("version").values(
            "id", "external_id", "household_number", "last_modified_at", "synced_on", "is_voided"):
        newest[row["external_id"]] = row
    rows = [row for row in newest.values() if not row["is_voided"]]
    answers = copy_answers([row["id"] for row in rows], CHALLAN_QUESTIONS)
    records = []
    for row in rows:
        observations = {}
        for name, values in answers[row["id"]].items():
            observations[name] = list(values) if name in CHALLAN_LISTS else visits.first(values)
        observations.setdefault(register.NUMBER, row["household_number"] or "")
        stamp = row["last_modified_at"]
        records.append({"ID": row["external_id"], "Voided": False, "Subject type": register.SUBJECT_TYPE,
                        "observations": observations, "audit": {"Last modified at": stamp.isoformat() if stamp else ""},
                        "synced_on": row["synced_on"], "from_copy": True})
    return records


def challan_rows(slum, found=None, challans=None):
    """{"rows": [...newest first], "challans": [records], "households": the copy}. `challans` default: our copy."""
    found = households(slum) if found is None else found
    challans = copy_challans(slum) if challans is None else challans
    # Keyed by number AND phase: since 2026-12-24 one paper challan with two phases is entered once per phase.
    exact, loose = {}, {}
    for challan in challans:
        number, phase = live.number(challan), (challan.get("observations") or {}).get(register.PHASE) or ""
        exact.setdefault((number.lower(), phase), []).append(challan)
        loose.setdefault(((normalize_household_number(number) or "").lower(), phase), []).append(challan)
    listed = {uuid for challan in challans for uuid in register.as_list((challan.get("observations") or {}).get(register.HOUSEHOLDS))}
    voided = dict(Record.objects.filter(kind="subject", subject_type__in=HOUSEHOLD_SUBJECT_TYPES, is_voided=True,
                                        external_id__in=list(listed - set(found))).values_list("external_id", "household_number"))
    rows = [challan_row(challan, challans, found, exact, loose, voided) for challan in challans]
    rows.sort(key=lambda row: (row["day"] or "", row["modified"]), reverse=True)
    return {"rows": rows, "challans": challans, "households": found}


def challan_row(challan, challans, found, exact, loose, voided=None):
    voided = voided or {}
    observations = challan.get("observations") or {}
    phase = observations.get(register.PHASE) or ""
    concept = register.items_concept(phase)
    materials = register.as_list(observations.get(concept)) if concept else []
    listed = register.as_list(observations.get(register.HOUSEHOLDS))
    uuids = [uuid for index, uuid in enumerate(listed) if uuid not in listed[:index]]
    number = live.number(challan)
    flags = []
    if not number:
        flags.append("No number")
    elif "," in number:        # AVNI save rule E7 (2026-12-24): the app refuses to save such an entry
        flags.append("Comma in the number: the app refuses it; enter one challan number per entry")
    if not phase:
        flags.append("No phase")
    if not uuids:
        flags.append("No households")
    if days.to_day(observations.get(register.DATE)) is None:
        flags.append("No delivery date")
    for uuid in uuids:
        if uuid in voided:      # a household voided in AVNI that this challan still lists
            flags.append("House {} is voided in AVNI".format(voided[uuid] or uuid))
    for uuid in sorted({uuid for uuid in listed if listed.count(uuid) > 1}):
        flags.append("House {} is listed twice".format(found[uuid]["number"] if uuid in found else uuid))
    if not number:
        pass        # nothing to compare: "No number" says it
    elif len(exact.get((number.lower(), phase), [])) > 1:
        flags.append("Same number as another challan")
    else:
        alike = [live.number(other) for other in loose.get(((normalize_household_number(number) or "").lower(), phase), [])
                 if other.get("ID") != challan.get("ID")]
        flags.extend("Looks like {}".format(other) for other in sorted(set(alike)))
    if concept and not materials:
        flags.append("No materials recorded")
    reasons = needing_attention(challan, challans, found, phase, materials, uuids)
    if reasons:
        flags.append("{} household{} attention".format(len(reasons), " needs" if len(reasons) == 1 else "s need"))
    return {
        "uuid": challan.get("ID"), "number": number, "day": days.iso(observations.get(register.DATE)),
        "day_shown": days.show(observations.get(register.DATE)), "phase": phase, "materials": materials,
        "households": [dict({"uuid": uuid, "number": found[uuid]["number"] if uuid in found else (voided.get(uuid) or uuid),
                             "known": uuid in found},
                            **({"reason": reasons[uuid]} if uuid in reasons else
                               {"reason": "voided in AVNI"} if uuid in voided else {})) for uuid in uuids],
        # which households the form would flag today and why, judged from the synced copy
        "attention": [{"uuid": uuid, "number": found[uuid]["number"] if uuid in found else uuid, "reason": reasons[uuid]}
                      for uuid in uuids if uuid in reasons],
        "photos": len(register.as_list(observations.get(register.PHOTO))),
        "comments": observations.get(register.COMMENTS) or "",
        "modified": live.modified(challan), "modified_shown": days.show(live.modified(challan)),
        "modified_by": live.modified_by(challan), "flags": flags,
        # the other phases this paper challan is entered for (same number, another phase: allowed since 2026-12-24)
        "also_for": also_for(challan, challans, number, phase),
    }


def also_for(challan, challans, number, phase):
    """The other phases of this paper challan: the same number for another phase, compared as data verification
    compares it (system_checks.number_key: case, spaces and leading zeros do not count). A placeholder number
    ("0000", "NA", "-") is not a paper challan, so it names none."""
    key = system_checks.same_paper_key(number)
    if key is None:
        return []
    phases = {(other.get("observations") or {}).get(register.PHASE) or "" for other in challans
              if other.get("ID") != challan.get("ID") and not other.get("Voided")
              and system_checks.same_paper_key(live.number(other)) == key}
    return sorted(phases - {phase, ""})


def needing_attention(challan, challans, found, phase, materials, uuids):
    """{household uuid: why} for the households on the challan the form would flag today, judged from the copy."""
    day = days.to_day((challan.get("observations") or {}).get(register.DATE))
    if phase not in register.PHASES or day is None:
        return {}
    others = register_rules.OtherChallans(challans, challan.get("ID"), phase, materials)
    reasons = {}
    for uuid in uuids:
        if uuid not in found:       # not a house the copy has: only another challan can be told
            if uuid in others.served:
                reasons[uuid] = others.served[uuid]
            continue
        reason = register_rules.household_reason(found[uuid]["tracking"], phase, materials, day, uuid=uuid, others=others)
        if reason and not (reason.code == "W11" and register_rules.took_its_place(
                found[uuid]["tracking"]["observations"], phase, materials, day, uuids)):
            reasons[uuid] = reason.text
    return reasons
