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


# -- the Tracking form ------------------------------------------------------------

P1_DATE_CONCEPT = "53075a94-153f-4bc4-b467-d75379549cdb"
DOOR_CONCEPT = "ee41ce0e-33a0-4913-a044-298114e82fd6"
TYPE_B = "Type B - 2 walls and 1 door wall"


def make_tracking_form():
    from avni_console.services import locks
    from sanitation_desk.services import tracking

    specs = [     # (uuid, concept, concept uuid, type, answers, multi, mandatory, parent, page, read-only)
        ("t1", "Choose City ?", "c-t1", "Coded", ["Thane", "Pune", "Other"], False, True, "", "Agreement", False),
        ("t2", "Date of agreement", locks.AGREEMENT, "Date", None, False, True, "", "Agreement", False),
        ("t3", "Material given so far", "c-t3", "Coded", ["Phase 1", "Phase 2", "Phase 3 (door)", "Septic tank"], True, False, "", "Agreement", False),
        ("t4", "Type of material support provided", "c-t4", "Coded", ["Type A - 3 walls and 1 door wall", TYPE_B], False, True, "", "Agreement", False),
        ("t5", "Date of agreement (locked)", locks.AGREEMENT_LOCK, "Date", None, False, True, "", "Agreement", True),
        ("t6", "Photo of Agreement - Front", "c-t6", "Image", None, False, True, "", "Agreement", False),
        ("p1", "Phase 1 items given", "c-p1", "Coded", ["Bricks", "Cement", "Sanala"], True, True, "", "Phase 1 material", False),
        ("p2", "Phase 1 delivery date (latest)", P1_DATE_CONCEPT, "Date", None, False, True, "", "Phase 1 material", False),
        ("p3", "Phase 1 delivery history", "c-p3", "Text", None, False, False, "", "Phase 1 material", True),
        ("p4", "Phase 1 material quantities", "c-p4", "QuestionGroup", None, False, False, "", "Phase 1 material", False),
        ("p5", "Number of bricks given", "c-p5", "Numeric", None, False, False, "p4", "Phase 1 material", False),
        ("p6", "Number of cement bags given", "c-p6", "Numeric", None, False, False, "p4", "Phase 1 material", False),
        ("p7", "Phase 1 vendors", "c-p7", "Coded", ["V1", "V2"], True, True, "", "Phase 1 material", False),
        ("p8", "Saved dates (locked) - Phase 1", locks.PHASE1_LOCK, "Text", None, False, False, "", "Phase 1 material", True),
        ("d1", "Date on which door is given", DOOR_CONCEPT, "Date", None, False, True, "", "Phase 3 (door)", False),
        ("d2", "Saved dates (locked) - Phase 3 door", locks.DOOR_LOCK, "Text", None, False, False, "", "Phase 3 (door)", True),
        ("c1", "Construction status", "c-c1", "Coded", ["Not started yet", "Under construction", "Toilet completed", "Agreement cancelled"], False, True, "", "Construction and completion", False),
        ("c2", "Date on which toilet construction has started", "c-c2", "Date", None, False, False, "", "Construction and completion", False),
        ("c3", "Comments - Page 5 (Construction)", "c-c3", "Notes", None, False, False, "", "Construction and completion", False),
    ]
    pages = []
    for uuid, concept, concept_uuid, data_type, answers, multi, mandatory, parent, page, read_only in specs:
        group = next((g for g in pages if g["name"] == page), None)
        if group is None:
            group = {"uuid": "g-" + str(len(pages)), "name": page, "displayOrder": len(pages) + 1, "formElements": []}
            pages.append(group)
        group["formElements"].append({"uuid": uuid, "name": concept, "concept": {"name": concept, "uuid": concept_uuid},
                                      "keyValues": [{"key": "editable", "value": False}] if read_only else []})
    form = AvniForm.objects.create(uuid=tracking.FORM_UUID, name="Toilet Material & Construction Tracking",
                                   form_type="ProgramEncounter", definition={"formElementGroups": pages})
    for order, (uuid, concept, concept_uuid, data_type, answers, multi, mandatory, parent, page, read_only) in enumerate(specs, 1):
        AvniFormQuestion.objects.create(
            form=form, uuid=uuid, question_name=concept, concept_name=concept, concept_uuid=concept_uuid, data_type=data_type,
            answers=answers, is_multi_select=multi, is_mandatory=mandatory, parent_uuid=parent, group_name=page, display_order=order,
        )
    return form


def tracking_entry(uuid="trk-1", household="hh-1", modified="2026-12-01T06:00:00.000Z", lock=True, **changes):
    """A tracking entry as GET returns it: the quantity group is keyed by its children's concept uuids."""
    observations = {
        "Choose City ?": "Thane", "Date of agreement": "2026-10-31T18:30:00.000Z", "Date of agreement (locked)": "2026-10-31T18:30:00.000Z",
        "Material given so far": ["Phase 1"], "Type of material support provided": TYPE_B,
        "Photo of Agreement - Front": "https://example.test/a.jpg", "Phase 1 items given": ["Bricks", "Cement"],
        "Phase 1 delivery date (latest)": "2026-11-09T18:30:00.000Z", "Phase 1 material quantities": {"c-p5": 180, "c-p6": 4},
        "Phase 1 vendors": ["V1"], "Construction status": "Not started yet",
    }
    if lock:
        observations["Saved dates (locked) - Phase 1"] = (
            '{"p1":"2026-11-10","_on":{"p1":"2026-11-10"},"_v":{"p1":[{"d":"2026-11-10","items":["Bricks","Cement"],'
            '"qty":{"Number of bricks given":180,"Number of cement bags given":4},"on":"2026-11-10"}]}}')
    observations.update(changes)
    return {
        "ID": uuid, "Subject ID": household, "Subject type": "Household", "Enrolment ID": "enr-" + household,
        "Program": "Sanitation program", "Voided": False, "External ID": None, "Encounter type": register.TRACKING,
        "Encounter date time": "2026-11-10T06:00:00.000Z", "Earliest scheduled date": None, "Max scheduled date": None,
        "observations": observations, "Cancel date time": None, "cancelObservations": {},
        "audit": {"Last modified at": modified, "Last modified by": "field@shelter"},
    }


# -- the old Daily Reporting form ---------------------------------------------------

BRICKS_DATE_CONCEPT = "79a468ad-87ef-4758-b551-b7f2150df654"
CEMENT_DATE_CONCEPT = "c48f459a-c0b5-4928-a4d0-2f85251c9e16"


def make_daily_form():
    from avni_console.services import locks

    specs = [     # (uuid, concept, concept uuid, type, answers, mandatory, read-only)
        ("y1", "Date of agreement", locks.AGREEMENT, "Date", None, True, False),
        ("y2", "First Phase Material is Given ?", "c-y2", "Coded", ["Yes", "No"], False, False),
        ("y3", "Date on which bricks are given", BRICKS_DATE_CONCEPT, "Date", None, False, False),
        ("y4", "Number of bricks given", "c-y4", "Numeric", None, True, False),
        ("y5", "Chalan number for first phase material Bricks", "c-y5", "Text", None, True, False),
        ("y6", "Bill number for first phase material Bricks", "c-y6", "Text", None, False, False),
        ("y7", "Date on which cement is given", CEMENT_DATE_CONCEPT, "Date", None, False, False),
        ("y8", "Number of cement bags given", "c-y8", "Numeric", None, True, False),
        ("y9", "Chalan Number for first phase material Cement", "c-y9", "Text", None, True, False),
        ("y10", "Date on which toilet construction is complete", "c-y10", "Date", None, True, False),
        ("y11", "Date of agreement (locked)", locks.AGREEMENT_LOCK, "Date", None, False, True),
        ("y12", "Saved dates (locked)", locks.DAILY_SAVED_DATES, "Text", None, False, True),
        ("y13", "vendor name for first phase material Bricks", "c-y13", "QuestionGroup", None, False, False),
        ("y14", "Vendor name for PMC for Bricks", "c-y14", "Coded", ["Vendor A", "Vendor B"], False, False),
        ("y15", "Vendor name for first phase material Cement", "c-y15", "QuestionGroup", None, False, False),
        ("y16", "Vendor Name PMC", "c-y16", "Coded", ["Vendor A", "Vendor B"], False, False),
        ("y17", "Vendor name for third phase material ?", "c-y17", "QuestionGroup", None, False, False),
        ("y18", "Vendor Name PMC", "c-y16", "Coded", ["Vendor A", "Vendor B"], False, False),
        ("y19", "Date on which septic tank is given", "c-y19", "Date", None, False, False),
    ]
    parents = {"y14": "y13", "y16": "y15", "y18": "y17"}
    elements = [{"uuid": uuid, "name": concept, "concept": {"name": concept, "uuid": concept_uuid},
                 "keyValues": [{"key": "editable", "value": False}] if read_only else []}
                for uuid, concept, concept_uuid, data_type, answers, mandatory, read_only in specs]
    form = AvniForm.objects.create(uuid=locks.DAILY, name="Household Level Daily Reporting", form_type="ProgramEncounter",
                                   definition={"formElementGroups": [{"uuid": "g-d", "name": "Daily Reporting", "displayOrder": 1,
                                                                      "formElements": elements}]})
    for order, (uuid, concept, concept_uuid, data_type, answers, mandatory, read_only) in enumerate(specs, 1):
        AvniFormQuestion.objects.create(
            form=form, uuid=uuid, question_name=concept, concept_name=concept, concept_uuid=concept_uuid, data_type=data_type,
            answers=answers, is_mandatory=mandatory, group_name="Daily Reporting", display_order=order,
            parent_uuid=parents.get(uuid, ""),
        )
    return form


def daily_entry(uuid="day-1", household="hh-1", **changes):
    observations = {
        "Date of agreement": "2026-06-30T18:30:00.000Z", "Date of agreement (locked)": "2026-06-30T18:30:00.000Z",
        "First Phase Material is Given ?": "Yes", "Date on which bricks are given": "2026-07-09T18:30:00.000Z",
        "Number of bricks given": 180, "Chalan number for first phase material Bricks": "351",
        "Saved dates (locked)": '{"bricks":"2026-07-10"}',
        "vendor name for first phase material Bricks": {"c-y14": "Vendor A"},
    }
    observations.update(changes)
    record = tracking_entry(uuid, household)
    record.update({"Encounter type": "Daily Reporting", "observations": observations})
    return record
