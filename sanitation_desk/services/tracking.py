"""Names of the Toilet Material & Construction Tracking form, exactly as AVNI spells them."""

from collections import Counter

from avni.models import AvniForm
from avni_console.services.locks import TRACKING as FORM_UUID
from sanitation_desk.services import old_date, register

ENCOUNTER_TYPE = register.TRACKING
CITY = "Choose City ?"
AGREEMENT = "Date of agreement"
GIVEN = register.GIVEN
SUPPORT_TYPE = "Type of material support provided"
STATUS = register.STATUS
P1_DATE = "Phase 1 delivery date (latest)"
P2_DATE = "Phase 2 delivery date (latest)"
DOOR = "Date on which door is given"
SEPTIC = "Date on which septic tank is given"
STARTED = "Date on which toilet construction has started"
COMPLETED = "Date on which toilet construction is complete"
DRAINAGE = "Date on whcih toilet is connected to drainage line"
CANCELLED_ON = "Date on which agreement is cancelled"
SHIFTED_ON = "Date material shifted"

MATERIAL_DATES = {"Phase 1": P1_DATE, "Phase 2": P2_DATE, "Phase 3 (door)": DOOR, "Septic tank": SEPTIC}
# What the desk can set: the types the console already knows how to write.
EDITABLE_TYPES = {"Numeric", "Text", "Notes", "Coded", "Date", "DateTime"}


def form():
    return AvniForm.objects.get(uuid=FORM_UUID)


def read_only_names(tracking_form):
    """Questions the form fills by itself: lock fields, the delivery history, anything marked not editable."""
    names = {old_date.ACCEPTED}       # written only by the phone, whatever the form cache says
    for group in (tracking_form.definition or {}).get("formElementGroups") or ():
        for element in group.get("formElements") or ():
            for pair in element.get("keyValues") or ():
                if pair.get("key") == "editable" and pair.get("value") is False:
                    names.add((element.get("concept") or {}).get("name"))
    for question in tracking_form.questions.filter(is_active=True):
        name = question.concept_name
        if name.endswith("(locked)") or name.startswith("Saved dates (locked)") or name.endswith("delivery history"):
            names.add(name)
    return names


def questions(tracking_form):
    """Every active question in form order, as the editor and the grid need it."""
    active = list(tracking_form.questions.filter(is_active=True))
    by_uuid = {question.uuid: question for question in active}
    locked = read_only_names(tracking_form)
    pages = []
    for group in (tracking_form.definition or {}).get("formElementGroups") or ():
        if not group.get("voided") and group.get("name") not in pages:
            pages.append((group.get("displayOrder") or 0, group.get("name")))
    names = Counter(question.concept_name for question in active)
    page_order = {name: index for index, (order, name) in enumerate(sorted(pages))}
    rows = []
    for question in active:
        parent = by_uuid.get(question.parent_uuid) if question.parent_uuid else None
        rows.append({
            "name": question.concept_name, "label": question.question_name or question.concept_name,
            "page": question.group_name, "type": question.data_type, "multi": question.is_multi_select,
            "answers": list(question.answers or []), "mandatory": question.is_mandatory,
            "parent": parent.concept_name if parent else "",
            # Answers are read and written by concept name. A name asked in several places (the daily form's "Vendor
            # Name PMC" sits in three groups) cannot be told apart, so it is left to the app.
            "repeated": names[question.concept_name] > 1,
            "editable": question.data_type in EDITABLE_TYPES and question.concept_name not in locked and names[question.concept_name] == 1,
            "order": (page_order.get(question.group_name, 999), parent.display_order if parent else question.display_order,
                      question.display_order if parent else -1),
        })
    rows.sort(key=lambda row: row["order"])
    for row in rows:
        del row["order"]
    return rows
