"""What really changed when a form was saved again. AVNI only tells when a form was last saved, not what changed, so
each nightly reading is compared with the one before it and the day of every real change is kept."""

import copy

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from verification.models import AGREEMENT, REJECTED, AgreementCheck

TICKED, PHOTOS, ANSWERS, UNKNOWN = "ticked", "photos", "answers", "unknown"
UNTICKED, UNCHANGED = "unticked", "unchanged"
WORDS = {TICKED: "the phase was ticked then", PHOTOS: "new photos were added then", ANSWERS: "answers were changed then",
         UNKNOWN: "what changed then is not known"}
# Why a form saved again still does not cover a phase: (English, Marathi) for the lists of the field team.
NOTES = {
    UNTICKED: ("The monitoring form of {visit} was updated on {saved}, but this phase is not ticked in it",
               "{visit} चा मॉनिटरिंग फॉर्म {saved} रोजी अपडेट केला आहे, पण त्यात हा फेज टिक केलेला नाही"),
    UNCHANGED: ("The monitoring form of {visit} was saved again on {saved}, but its ticks, photos and answers did not change",
                "{visit} चा मॉनिटरिंग फॉर्म {saved} रोजी पुन्हा सेव्ह केला आहे, पण टिक, फोटो किंवा उत्तरे बदललेली नाहीत"),
}


def urls(facts):
    return {photo.get("url") for photo in facts.get("photos") or []}


def compared(known, old, new, day):
    """`known` with the changes between two readings of a visit noted on `day` (the day the form was saved)."""
    known = copy.deepcopy(known)
    ticks = known.setdefault("ticks", {})
    for phase in set(new.get("phases") or []) - set(old.get("phases") or []):
        ticks[phase] = day
    if urls(new) - urls(old):
        known["photos"] = day
    if (new.get("answers") or {}) != (old.get("answers") or {}):
        known["answers"] = day
    return known


def visit_history(item, facts, saved):
    """{from, ticks, photos, answers}: the day of the first version we hold, and of each change since. `item` is the
    visit as it was last read, None when it is new; `saved` the day the form was last saved."""
    if item is None:
        return {"from": saved, "ticks": {}}
    known = item.info.get("known")
    if known:
        return compared(known, item.facts, facts, saved)
    # Read before changes were kept: the history holds what the visit said when it arrived and at each later step.
    known, before = {"ticks": {}}, None
    for event in item.events.filter(kind__in=("arrived", "changed", "sent_again")).order_by("id"):
        if not event.facts:
            continue
        day = timezone.localtime(event.created_on).date().isoformat()
        if before is None:
            known["from"] = day
        else:
            known = compared(known, before, event.facts, day)
        before = event.facts
    return compared(known, before if before is not None else item.facts, facts, saved)


def change_since(phase, given, saved, known):
    """Why a visit dated before a phase was given may still cover it: what changed in its form on or after that day.
    "" when it was not saved again, or was saved with nothing changed. UNKNOWN when we hold no version from before."""
    if not saved or saved < given:
        return ""
    known = known or {}
    if (known.get("ticks") or {}).get(phase, "") >= given:
        return TICKED
    for key in (PHOTOS, ANSWERS):
        if (known.get(key) or "") >= given:
            return key
    return "" if known.get("from") and known["from"] < given else UNKNOWN


def note(detail, shown_day, language=0):
    """The line of a gap whose visit form was saved again without covering the phase."""
    text = NOTES.get((detail or {}).get("why"))
    return text[language].format(visit=shown_day(detail.get("visit")), saved=shown_day(detail.get("saved"))) if text else ""


def saved_again(item):
    """When a paper that was sent back was saved in AVNI afterwards with nothing we check changed; else None. (With a
    change it would be back as a re-check.)"""
    if item.status != REJECTED or not item.rejected_on or not item.info.get("saved"):
        return None
    moment = parse_datetime(item.info["saved"])
    if not moment or moment <= item.rejected_on:
        return None
    # The reason we wrote into the agreement's entry ourselves is not the team's work.
    ours = AgreementCheck.objects.filter(item=item, avni_modified__gte=moment).exists() if item.kind == AGREEMENT else False
    return None if ours else moment
