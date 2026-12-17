"""Household Level Daily Reporting: its phases and materials, and the checks the desk makes on a correction.

The old daily reporting form keeps one date per material, each with its own quantity, challan number and bill
number, behind a "phase is given" question. PHASES lists them by the form's own concept names; the desk uses it
to fill a whole phase in one go, and to say what the app will ask for next.

Only checks on the data itself are made here, as warnings: a date in the future or before the agreement, a
material dated while its phase is not marked as given, and a mandatory companion (quantity, challan number)
left empty. The form's other rules are not copied.
"""

from sanitation_desk.services import days

AGREEMENT = "Date of agreement"


def material(label, date, quantity="", challan="", bill="", extra=()):
    return {"label": label, "date": date, "quantity": quantity, "challan": challan, "bill": bill, "extra": list(extra)}


PHASES = [
    {"label": "Phase 1", "gate": "First Phase Material is Given ?", "materials": [
        material("Bricks", "Date on which bricks are given", "Number of bricks given",
                 "Chalan number for first phase material Bricks", "Bill number for first phase material Bricks"),
        material("Pre-mix plaster", "Date on which Pre mix plaster are given ?", "Number of Pre mix plaster bags are given ?",
                 "Chalan number for first phase material Pre mix plaster", "Bill number for first phase material Pre mix plaster"),
        material("Sanala", "Date on which Sanala are given ?", "",
                 "Chalan number for first phase material Sanala", "Bill number for first phase material Sanala"),
        material("Sand", "Date on which sand is given", "Number of sand bags given",
                 "Chalan number for first phase material Sand", "Bill number for first phase material Sand"),
        material("Crush sand", "Date on which crush sand is given", "Number of crush sand bags given",
                 "Chalan number for first phase material Sand", "Bill number for first phase material Sand"),
        material("Fine sand", "Date on which fine sand is given", "Number of fine sand bags given",
                 "Chalan number for first phase material Sand", "Bill number for first phase material Sand"),
        material("River sand", "Date on which river sand is given", "Number of river sand bags given",
                 "Chalan number for first phase material Sand", "Bill number for first phase material Sand"),
        material("Cement", "Date on which cement is given", "Number of cement bags given",
                 "Chalan Number for first phase material Cement", "Bill number for first phase material Cement",
                 extra=("Brand of cement bags given",)),
    ]},
    {"label": "Phase 2", "gate": "Second Phase Material is Given ?", "materials": [
        material("Pan", "Date on which pan is given", "", "Chalan Number for second phase Pan", "Bill Number for second phase Pan"),
        material("Tiles", "Date on which Tiles are given", "Number of tile boxes given",
                 "Chalan Number for second phase Tiles", "Bill Number for second phase Tiles"),
        material("Other hardware items", "Date on which other hardware items are given", "",
                 "Chalan Number for second phase material HardWare", "Bill Number For Second Phase Hardware"),
    ]},
    {"label": "Phase 3", "gate": "Third Phase Material is Given ?", "materials": [
        material("Door", "Date on which door is given", "", "Chalan Number for third phase material?", "Bill Number For Third Phase ?"),
        material("Septic tank", "Date on which septic tank is given", "", "Chalan Number for third phase material?",
                 "Bill Number For Third Phase ?"),
    ]},
]
OTHER_DATES = ("Date on which toilet construction has started", "Date on which toilet construction is complete",
               "Date on whcih toilet is connected to drainage line", "Date on which agreement is cancelled")


def empty(value):
    return value is None or value == "" or value == []


def warnings(values, changed, today=None):
    """[(code, text)] for the entry as it would be after the change; only for what the change touches."""
    today = today or days.today()
    changed = set(changed)
    agreement = days.to_day(values.get(AGREEMENT))
    found = []

    def warn(code, text, *reads):
        if changed & set(reads):
            found.append((code, text))

    def check_date(concept):
        day = days.to_day(values.get(concept))
        if day is None:
            return None
        if day > today:
            warn("D1", concept + " cannot be a future date.", concept)
        elif agreement and day < agreement:
            warn("D2", concept + " cannot be before the Date of agreement.", concept, AGREEMENT)
        return day

    for phase in PHASES:
        for item in phase["materials"]:
            if check_date(item["date"]) is None:
                continue
            if values.get(phase["gate"]) != "Yes":
                warn("D3", "{} has a date, but “{}” is not Yes, so the app does not show it.".format(item["label"], phase["gate"]),
                     item["date"], phase["gate"])
            for companion in (item["quantity"], item["challan"]):
                if companion and empty(values.get(companion)):
                    warn("D4", "{} is empty. The app asks for it once {} has a date.".format(companion, item["label"].lower()),
                         item["date"], companion)
    for concept in OTHER_DATES:
        check_date(concept)
    started, done = days.to_day(values.get(OTHER_DATES[0])), days.to_day(values.get(OTHER_DATES[1]))
    if started and done and done < started:
        warn("D5", "Date on which toilet construction is complete cannot be before the construction start date.", *OTHER_DATES[:2])
    return found
