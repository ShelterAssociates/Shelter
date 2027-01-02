"""The checks a machine can make. Each returns [{code, text, stop}]; `stop` means it cannot be verified as it is."""

import re
from datetime import datetime

from django.conf import settings

from verification.services import form_history

STOP_HINT = "Use Verify with exception if this cannot be corrected."


def finding(code, text, stop=False):
    return {"code": code, "text": text, "stop": stop}


def as_day(value):
    return datetime.strptime(value, "%Y-%m-%d").date() if value else None


def same_name(one, other):
    squash = lambda value: re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()
    return squash(one) == squash(other)


def number_key(number):
    """Challan numbers compared as the field team means them: case, spaces and leading zeros do not count."""
    squeezed = re.sub(r"\s+", "", number or "").lower()
    return re.sub(r"(?<![0-9])0+(?=[0-9])", "", squeezed)


def is_real_number(number):
    """A challan number that can name one paper challan: it holds a digit other than zero.

    "0000", "0", "No", "NA", "-" or nothing are what the field team types when the paper has no number, so two
    entries carrying one are never taken as the same paper challan entered for two phases.
    """
    return any(char.isdecimal() and int(char) != 0 for char in str(number or ""))


def same_paper_key(number):
    """number_key of a real challan number, else None: entries with the same key are one paper challan."""
    return number_key(number) if is_real_number(number) else None


def challan(facts, peers, today):
    """peers: {numbers: {(number key, phase): count}, photos: {url: count}, households: int}."""
    found = []
    number = (facts.get("number") or "").strip()
    groups = re.findall(r"\d+", number)
    if not facts.get("photos"):
        found.append(finding("S1", "No challan photo", stop=True))
    if not groups:
        found.append(finding("S2", "The challan number has no number in it: \"{}\"".format(number)))
    elif len(groups) > 1:
        found.append(finding("S2", "The entry seems to hold more than one challan number: \"{}\"".format(number)))
    day = as_day(facts.get("day"))
    if day is None:
        found.append(finding("S3", "No delivery date"))
    elif day > today:
        found.append(finding("S3", "The delivery date is in the future"))
    if number and peers["numbers"].get((number_key(number), facts.get("phase")), 0) > 1:
        found.append(finding("S4", "Another challan in this slum has the same number for the same phase"))
    if any(peers["photos"].get(photo["url"], 0) > 1 for photo in facts.get("photos", [])):
        found.append(finding("S5", "The same photo is attached to another challan"))
    if not facts.get("phase"):
        found.append(finding("S6", "No material phase", stop=True))
    if not peers["households"]:
        found.append(finding("S7", "No household is listed", stop=True))
    return found


def near(one, other):
    return bool(one and other) and abs((one - other).days) <= settings.VERIFICATION_DATE_TOLERANCE_DAYS


def challan_house(facts, info, peers):
    """peers: {same_phase: [other challan numbers]}."""
    found = []
    if not facts.get("house"):
        return [finding("S10", info.get("problem") or "The household is not known", stop=True)]
    if not info.get("agreement_day"):
        found.append(finding("S11", "No agreement is recorded for this household"))
    elif info.get("written_off"):
        found.append(finding("S11", "This household is written off"))
    elif facts.get("agreement_cancelled"):
        found.append(finding("S11", "The agreement of this household is cancelled"))
    form_day, challan_day = as_day(facts.get("form_day")), as_day(info.get("challan_day"))
    if any(near(as_day(day), challan_day) for day in info.get("extra_days") or ()):
        pass        # the challan of extra material, given on top of the normal delivery
    elif form_day is None:
        found.append(finding("S12", "The toilet form does not mark this phase as given to this household"))
    elif challan_day and not near(form_day, challan_day):
        found.append(finding("S13", "Dates differ: toilet form {}, challan {}".format(
            form_day.strftime("%d-%m-%Y"), challan_day.strftime("%d-%m-%Y"))))
    if peers["same_phase"]:
        found.append(finding("S14", "Also on challan {} for the same phase".format(", ".join(peers["same_phase"]))))
    if facts.get("shifted"):
        found.append(finding("S15", "The toilet form says material was shifted to another house"))
    return found


def agreement(facts, peers, today):
    """peers: {photos: {url: count over the slum's agreements}}."""
    found = []
    names = {photo["q"] for photo in facts.get("photos", [])}
    if not names:
        found.append(finding("S20", "No agreement photo", stop=True))
    elif "Photo of Agreement" not in names and len(names) < 2:
        found.append(finding("S20", "Only one side of the agreement is photographed"))
    day = as_day(facts.get("day"))
    if day is None:
        found.append(finding("S21", "No agreement date"))
    elif day > today:
        found.append(finding("S21", "The agreement date is in the future"))
    if any(peers["photos"].get(photo["url"], 0) > 1 for photo in facts.get("photos", [])):
        found.append(finding("S22", "The same photo is used for another household"))
    if not facts.get("head"):
        found.append(finding("S23", "No head of household is recorded"))
    found += other_entry("S25", peers.get("other"))
    if facts.get("written_off"):
        found.append(finding("S24", "The house is written off; a written-off household cannot go to a donor", stop=True))
    elif facts.get("cancelled") or facts.get("is_cancelled"):
        found.append(finding("S24", "The agreement is cancelled; a cancelled household cannot go to a donor", stop=True))
    return found


def other_entry(code, other):
    """An older entry of the same house was saved after the one that is read, and says something else."""
    if not other:
        return []
    return [finding(code, "Another {} of this house (dated {}) was updated on {} and says something else: {}. The newest entry "
                          "is the one read; correct it, or void the wrong one".format(
                              other["form"], shown(other["day"]), shown(other["saved"]), ", ".join(other["fields"])))]


def shown(value):
    day = as_day(value)
    return day.strftime("%d-%m-%Y") if day else "no date"


def factsheet(facts, info, peers):
    """peers: {photos: {url: count over the slum's factsheets}}."""
    found = []
    names = {photo["q"] for photo in facts.get("photos", [])}
    lacking = [name for name in ("Family Photo", "Toilet Photo") if name not in names]
    if lacking:
        found.append(finding("S30", "Missing: {}".format(", ".join(lacking)), stop=True))
    if not facts.get("completed"):
        found.append(finding("S31", "The toilet is not marked as completed"))
    if any(peers["photos"].get(photo["url"], 0) > 1 for photo in facts.get("photos", [])):
        found.append(finding("S32", "The same photo is used for another household"))
    found += other_entry("S35", info.get("other"))
    if facts.get("number_inside") and facts["number_inside"] != facts.get("house"):
        found.append(finding("S33", "The factsheet says house {}, the household is {}".format(
            facts["number_inside"], facts.get("house"))))
    if facts.get("head") and facts.get("registered_head") and not same_name(facts["head"], facts["registered_head"]):
        found.append(finding("S34", "Head of family differs: factsheet \"{}\", registration \"{}\"".format(
            facts["head"], facts["registered_head"])))
    return found


def monitoring(facts, info, today):
    found = []
    if not facts.get("photos"):
        found.append(finding("S40", "No photo of the visit", stop=True))
    if not facts.get("phases"):
        found.append(finding("S41", "The visit does not say which phases it saw; link it to the phases it covered"))
    day = as_day(facts.get("day"))
    if day and day > today:
        found.append(finding("S42", "The visit date is in the future"))
    for phase, given in sorted((info.get("given") or {}).items()):
        if phase not in facts.get("phases", []) or not given or not day or day >= as_day(given):
            continue
        updated = as_day(info.get("updated"))
        change = form_history.change_since(phase, given, info.get("updated") or "", info.get("known"))
        if change:
            found.append(finding("S46", "Visit of {} ticks {}, given later ({}); the form was updated on {} ({}). "
                                        "Check that the photos show it".format(
                                            day.strftime("%d-%m-%Y"), PHASE_WORDS.get(phase, phase),
                                            as_day(given).strftime("%d-%m-%Y"), updated.strftime("%d-%m-%Y"),
                                            form_history.WORDS[change])))
        else:
            again = "; the form was saved again on {}, but nothing in it changed".format(
                updated.strftime("%d-%m-%Y")) if updated and updated >= as_day(given) else ""
            found.append(finding("S43", "Ticks {} but is dated before it was given ({}){}".format(
                PHASE_WORDS.get(phase, phase), as_day(given).strftime("%d-%m-%Y"), again)))
    answers = facts.get("answers") or {}
    if answers.get("Is any repair required?") == "Yes":
        found.append(finding("S44", "Repair required{}".format(": " + answers["Issue details"] if answers.get("Issue details") else "")))
    if answers.get("Toilet in Use ?") == "No":
        found.append(finding("S45", "The toilet is not in use"))
    return found


PHASE_WORDS = {"p1": "Phase 1", "p2": "Phase 2", "p3": "the door"}


def stops(findings):
    return [item for item in findings if item.get("stop")]
