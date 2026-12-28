"""Monitoring Form visits and the done / due status of each material phase."""

import datetime

from django.conf import settings

from mastersheet.sheet import visits

PROJECT = "Project type"
PHASES_GIVEN = "If yes, how many phases of material have been provided?"
TICKS = {"p1": "1st phase", "p2": "2nd phase", "p3": "3rd phase"}
QUESTIONS = (
    PROJECT, PHASES_GIVEN, "Construction stage ?", "Is the toilet connected?", "Toilet in Use ?",
    "Is the beneficiary satisfied?", "Is any repair required?", "Issue details", "Name of Surveyor",
    "Was the toilet built using SA material?", "Remarks",
)

CANCELLED = "Cancelled"
NOT_DUE = "Not due"
DUE = "Due"
DONE = "Done"
NOT_ASKED = "Not asked"
NOT_REQUIRED = "Not required"


def compulsory_from():
    """First delivery day for which a monitoring visit is compulsory (settings.MASTERSHEET_MONITORING_FROM)."""
    value = getattr(settings, "MASTERSHEET_MONITORING_FROM", "2026-10-31")
    return datetime.datetime.strptime(value, "%Y-%m-%d").date()


def form_changes(uuids):
    """{visit uuid: what changed in its form and when}, for the visits Data verification has read."""
    from verification.models import MONITORING, Item

    return {item.record_uuid: item.info.get("known") for item in Item.objects.filter(kind=MONITORING, record_uuid__in=uuids)}


def updated_since(visit, phase, delivered):
    """True when the visit's form really changed on or after the delivery (the rule of Data verification)."""
    from verification.services.form_history import change_since

    updated = visit.get("updated")
    return bool(updated and change_since(phase, delivered.isoformat(), updated.isoformat(), visit.get("known")))


def visits_by_house(slum_id):
    """{house: [visit, ...]} newest first, OHOT and MHM alike; each visit carries its answers."""
    records = visits.done(visits.live(slum_id, encounter_type=visits.MONITORING))
    found = visits.answers([row["id"] for row in records], QUESTIONS)
    known = form_changes([row["external_id"] for row in records])
    houses = {}
    for row in records:
        answers = found[row["id"]]
        houses.setdefault(row["house"], []).append({
            "uuid": row["external_id"],
            "date": visits.visit_day(row["record_datetime"]),
            "updated": visits.visit_day(row["last_modified_at"]),
            "known": known.get(row["external_id"]),
            "project": visits.first(answers.get(PROJECT, [])) or "",
            "phases": [key for key, tick in TICKS.items() if tick in answers.get(PHASES_GIVEN, [])],
            "stage": visits.first(answers.get("Construction stage ?", [])) or "",
            "connected": visits.first(answers.get("Is the toilet connected?", [])) or "",
            "in_use": visits.first(answers.get("Toilet in Use ?", [])) or "",
            "satisfied": visits.first(answers.get("Is the beneficiary satisfied?", [])) or "",
            "repair": visits.first(answers.get("Is any repair required?", [])) or "",
            "issue": visits.first(answers.get("Issue details", [])) or "",
            "surveyor": visits.first(answers.get("Name of Surveyor", [])) or "",
        })
    for house_visits in houses.values():
        house_visits.sort(key=lambda visit: visit["date"], reverse=True)
    return houses


def phase_status(phase, delivered, cancelled, house_visits, required_from=None):
    """(status, day of the visit that closed it). A toilet (OHOT) visit on or after the delivery
    that ticks the phase marks it Done; one visit may close several phases. An earlier visit whose form was updated on or
    after the delivery to tick the phase counts as well, on the day of that update. Without such a visit a phase is
    Due only when it was delivered on or after the day monitoring became compulsory, else Not required."""
    if cancelled:
        return CANCELLED, None
    if phase not in TICKS:
        return NOT_ASKED, None
    if not delivered:
        return NOT_DUE, None
    for visit in house_visits:
        if visit["project"] == "OHOT" and phase in visit["phases"] and visit["date"] >= delivered:
            return DONE, visit["date"]
    for visit in house_visits:
        if visit["project"] == "OHOT" and phase in visit["phases"] and updated_since(visit, phase, delivered):
            return DONE, visit["updated"]
    if delivered < (required_from or compulsory_from()):
        return NOT_REQUIRED, None
    return DUE, None
