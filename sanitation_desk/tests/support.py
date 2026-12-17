"""Fixtures for the sanitation desk tests: the register form, and AVNI records shaped as the API returns them."""

from avni import paths
from avni.models import AvniForm, AvniFormQuestion
from avni.tests.support import FakeApi, FakeResponse, page  # noqa: F401
from sanitation_desk.services import register

LOCATION = "loc-LN1"
PHASE1 = ["Sanala", "Bricks", "River sand", "Crush sand", "Pre-mix plaster", "Fine sand", "Cement"]
PHASE2 = ["Other hardware items", "Pan", "Tiles"]


def make_register_form():
    form = AvniForm.objects.create(uuid=register.FORM_UUID, name="Material Delivery Register Registration",
                                   form_type="IndividualProfile")
    specs = [
        ("q1", "Delivery date", "Date", None, False, True),
        ("q2", "Delivery date (locked)", "Date", None, False, True),
        ("q3", "Material phase", "Coded", ["Septic tank", "Phase 3 (door)", "Phase 2", "Phase 1"], False, True),
        ("q4", "Phase 1 items given", "Coded", PHASE1, True, True),
        ("q5", "Phase 2 items given", "Coded", PHASE2, True, True),
        ("q6", "Households served", "Subject", None, True, True),
        ("q7", "Challan photo", "Image", None, True, True),
        ("q8", "Comments", "Notes", None, False, False),
    ]
    for order, (uuid, concept, data_type, answers, multi, mandatory) in enumerate(specs, 1):
        AvniFormQuestion.objects.create(
            form=form, uuid=uuid, question_name=concept, concept_name=concept, concept_uuid="c-" + uuid,
            data_type=data_type, answers=answers, is_multi_select=multi, is_mandatory=mandatory, display_order=order,
        )
    return form


def challan(uuid="ch-1", number="0366", day="2026-12-15T18:30:00.000Z", phase="Phase 1",
            materials=("Bricks", "River sand", "Cement"), households=("hh-1",), location=LOCATION,
            modified="2026-12-01T12:29:35.486Z", voided=False):
    observations = {
        "First name": number, "Households served": list(households), "Material phase": phase,
        "Challan photo": ["https://example.test/photo.jpg"], "Delivery date": day, "Delivery date (locked)": day,
    }
    concept = register.items_concept(phase)
    if concept and materials:
        observations[concept] = list(materials)
    return {
        "Subject type": register.SUBJECT_TYPE, "ID": uuid, "External ID": None, "Voided": voided,
        "Registration date": "2026-12-16", "location": {"Slum": "Lokmanya Nagar", "City": "Thane"},
        "Location ID": location, "observations": observations, "encounters": [], "enrolments": [],
        "audit": {"Created at": "2026-12-16T12:29:35.486Z", "Last modified at": modified,
                  "Created by": "field@shelter", "Last modified by": "field@shelter"},
        "Groups": [],
    }


def household(uuid="hh-1", number="0578", location=LOCATION, enrolments=("enr-1",), voided=False,
              subject_type="Household"):
    return {
        "Subject type": subject_type, "ID": uuid, "Voided": voided, "Registration date": "2020-01-01",
        "location": {"Slum": "Lokmanya Nagar", "City": "Thane"}, "Location ID": location,
        "observations": {"First name": number}, "encounters": [], "enrolments": list(enrolments),
        "audit": {"Last modified at": "2026-12-01T00:00:00.000Z"}, "Groups": [],
    }


def enrolment(uuid="enr-1", encounters=("trk-1",), program="Sanitation program", voided=False):
    return {"ID": uuid, "Voided": voided, "Program": program, "encounters": list(encounters), "observations": {}}


def tracking(uuid="trk-1", given=("Phase 1",), items=("Bricks", "River sand", "Cement"),
             day="2026-12-15T18:30:00.000Z", status="Not started yet", when="2026-12-16T06:00:00.000Z",
             voided=False, cancelled=None, extra=None):
    observations = {"Construction status": status, "Material given so far": list(given)}
    if items is not None:
        observations["Phase 1 items given"] = list(items)
    if day:
        observations["Phase 1 delivery date (latest)"] = day
    observations.update(extra or {})
    return {
        "ID": uuid, "Voided": voided, "Program": "Sanitation program", "Encounter type": register.TRACKING,
        "Encounter date time": when, "Cancel date time": cancelled, "Enrolment ID": "enr-1",
        "observations": observations, "cancelObservations": {},
        "audit": {"Last modified at": when},
    }


def household_routes(uuid="hh-1", number="0578", track=None, **kwargs):
    """Routes for one household with one enrolment and one tracking entry (or none)."""
    enrolment_uuid, tracking_uuid = "enr-" + uuid, "trk-" + uuid
    routes = {paths.subject(uuid): household(uuid, number, enrolments=(enrolment_uuid,) if track is not False else (), **kwargs)}
    if track is not False:
        routes[paths.program_enrolment(enrolment_uuid)] = enrolment(enrolment_uuid, encounters=(tracking_uuid,))
        routes[paths.program_encounter(tracking_uuid)] = track or tracking(tracking_uuid)
    return routes
