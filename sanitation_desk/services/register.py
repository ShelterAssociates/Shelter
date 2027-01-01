"""Names of the Material Delivery Register form, exactly as AVNI spells them."""

from avni.models import AvniForm

FORM_UUID = "281011fc-0b1b-4f25-8959-ce3a29f6a2fc"
SUBJECT_TYPE = "Material Delivery Register"
HOUSEHOLD_TYPE = "Household"
PROGRAM = "Sanitation program"
TRACKING = "Toilet Material & Construction Tracking"

NUMBER = "First name"
DATE = "Delivery date"
DATE_LOCK = "Delivery date (locked)"
PHASE = "Material phase"
HOUSEHOLDS = "Households served"
PHOTO = "Challan photo"
COMMENTS = "Material delivery comments"

PHASES = ("Phase 1", "Phase 2", "Phase 3 (door)", "Septic tank")
ITEMS = {"Phase 1": "Phase 1 items given", "Phase 2": "Phase 2 items given"}
# The date in a household's tracking entry that a challan of each phase is compared with.
PHASE_DATE = {
    "Phase 1": "Phase 1 delivery date (latest)",
    "Phase 2": "Phase 2 delivery date (latest)",
    "Phase 3 (door)": "Date on which door is given",
    "Septic tank": "Date on which septic tank is given",
}
GIVEN = "Material given so far"
# Written by the tracking form when a phase came to the household by shifting from another one (2026-12-18):
# JSON {"v": 1, "ph": {phase: {"d": the original delivery day YYYY-MM-DD, ...}}}.
SHIFTED = "Shifted material (locked)"
# On the giving household's entry: whether its material was shifted, when, and the household(s) each phase went to.
IS_SHIFTED, WITHIN_SLUM, OUTSIDE_SLUM = "Is the material is shifted ?", "Yes, Within the Slum", "Yes, Outside the Slum"
SHIFTED_ON = "Date material shifted"
WRITE_OFF = "Is the material written off ?"
SHIFTED_TO = {
    "Phase 1": "Phase 1 material shifted to",
    "Phase 2": "Phase 2 material shifted to",
    "Phase 3 (door)": "Phase 3 (door) shifted to",
    "Septic tank": "Septic tank shifted to",
}
STATUS = "Construction status"
CANCELLED = "Agreement cancelled"
WINDOW_DAYS = 30


def form():
    return AvniForm.objects.get(uuid=FORM_UUID)


def items_concept(phase):
    """The question that lists a phase's materials; None for the door and the septic tank."""
    return ITEMS.get(phase)


def materials(phase, register_form=None):
    """The form's own answer list for a phase's materials."""
    concept = items_concept(phase)
    if not concept:
        return []
    question = (register_form or form()).questions.filter(concept_name=concept, is_active=True).first()
    return list(question.answers or []) if question else []


def as_list(value):
    if value is None or value == "":
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]
