"""Household Level Daily Reporting: its phases and materials, and the checks the desk makes on a correction.

The old daily reporting form keeps one date per material, each with its own quantity, challan number and bill
number, behind a "phase is given" question. PHASES lists them by the form's own concept names; the desk uses it
to fill a whole phase in one go, and to say what the app will ask for next.

Checks on the data itself are made here, as warnings, in the form's own wording where the form has one: a date
in the future or before the agreement, the first material more than 90 days after the agreement, a quantity
outside the form's range, a phase marked as given without any date, completion before a later phase's delivery,
a material dated while its phase is not marked as given, and a mandatory companion (quantity, challan number)
left empty. Not copied: the form's time windows for the field team ("45 days back", "previous working day")
and its vendor checks, which depend on per-city vendor lists.
"""

from sanitation_desk.services import days

AGREEMENT = "Date of agreement"


def material(label, date, quantity="", challan="", bill="", extra=(), vendors="", shown_by="gate"):
    """`vendors`: the vendor question group. `shown_by`: what makes the app show the date: the phase question
    ("gate"), the agreement date ("agreement"), or nothing any more ("never")."""
    return {"label": label, "date": date, "quantity": quantity, "challan": challan, "bill": bill, "extra": list(extra),
            "vendors": vendors, "shown_by": shown_by}


SAND_VENDORS = "Vendor name for first phase material Sand"


PHASES = [
    {"label": "Phase 1", "gate": "First Phase Material is Given ?", "materials": [
        material("Bricks", "Date on which bricks are given", "Number of bricks given",
                 "Chalan number for first phase material Bricks", "Bill number for first phase material Bricks",
                 vendors="vendor name for first phase material Bricks"),
        material("Pre-mix plaster", "Date on which Pre mix plaster are given ?", "Number of Pre mix plaster bags are given ?",
                 "Chalan number for first phase material Pre mix plaster", "Bill number for first phase material Pre mix plaster",
                 vendors="Vendor name for first phase material Pre mix plaster ?"),
        material("Sanala", "Date on which Sanala are given ?", "",
                 "Chalan number for first phase material Sanala", "Bill number for first phase material Sanala",
                 vendors="Vendor name for first phase material Sanala ?"),
        material("Sand", "Date on which sand is given", "Number of sand bags given",
                 "Chalan number for first phase material Sand", "Bill number for first phase material Sand", vendors=SAND_VENDORS,
                 shown_by="never"),
        material("Crush sand", "Date on which crush sand is given", "Number of crush sand bags given",
                 "Chalan number for first phase material Sand", "Bill number for first phase material Sand", vendors=SAND_VENDORS),
        material("Fine sand", "Date on which fine sand is given", "Number of fine sand bags given",
                 "Chalan number for first phase material Sand", "Bill number for first phase material Sand", vendors=SAND_VENDORS),
        material("River sand", "Date on which river sand is given", "Number of river sand bags given",
                 "Chalan number for first phase material Sand", "Bill number for first phase material Sand", vendors=SAND_VENDORS),
        material("Cement", "Date on which cement is given", "Number of cement bags given",
                 "Chalan Number for first phase material Cement", "Bill number for first phase material Cement",
                 extra=("Brand of cement bags given",), vendors="Vendor name for first phase material Cement"),
    ]},
    {"label": "Phase 2", "gate": "Second Phase Material is Given ?", "materials": [
        material("Pan", "Date on which pan is given", "", "Chalan Number for second phase Pan", "Bill Number for second phase Pan",
                 vendors="Vendor name for second phase material Pan"),
        material("Tiles", "Date on which Tiles are given", "Number of tile boxes given",
                 "Chalan Number for second phase Tiles", "Bill Number for second phase Tiles",
                 vendors="Vendor name for second phase material Tiles"),
        material("Other hardware items", "Date on which other hardware items are given", "",
                 "Chalan Number for second phase material HardWare", "Bill Number For Second Phase Hardware",
                 vendors="Vendor name for secnod phase material Hardware"),
    ]},
    {"label": "Phase 3", "gate": "Third Phase Material is Given ?", "materials": [
        material("Door", "Date on which door is given", "", "Chalan Number for third phase material?", "Bill Number For Third Phase ?",
                 vendors="Vendor name for third phase material ?"),
        material("Septic tank", "Date on which septic tank is given", shown_by="agreement"),       # no challan or bill of its own
    ]},
]
RANGES = {
    "Number of bricks given": ("Bricks Count Should be 1 to 670 !!", 1, 670),
    "Number of sand bags given": ("Sand Bag Count Should be 1 to 40 !!", 1, 40),
    "Number of crush sand bags given": ("Crush Sand Bags Count Should be 1 to 64 !!", 1, 64),
    "Number of fine sand bags given": ("Fine Sand Bags Count Should be 1 to 64 !!", 1, 64),
    "Number of river sand bags given": ("River Sand Bags Count Should be 1 to 64 !!", 1, 64),
    "Number of cement bags given": ("Cement Bags Count Should be 1 to 8 !!", 1, 8),
}
ORDINALS = ("First", "Second", "Third")
FIRST_MATERIAL_DAYS = 90
OTHER_DATES = ("Date on which toilet construction has started", "Date on which toilet construction is complete",
               "Date on whcih toilet is connected to drainage line", "Date on which agreement is cancelled")


def open_phases(phases):
    """PHASES for "fill a phase": without the materials whose date the app no longer shows."""
    return [dict(phase, materials=[item for item in phase["materials"] if item["shown_by"] != "never"]) for phase in phases]


def hidden(phases, values):
    """The questions the app does not show for these values, following the form's own chain: the phase question (or
    the agreement) shows a date, the date shows the quantity, the brand and the vendor, the vendor shows the challan
    and bill numbers. `values` holds a vendor group's name when any vendor in it is answered."""
    names, challans_shown = set(), set()
    items = [(phase, item) for phase in phases for item in phase["materials"]]
    for phase, item in items:
        dated = not empty(values.get(item["date"]))
        opened = {"gate": values.get(phase["gate"]) == "Yes", "agreement": not empty(values.get(AGREEMENT)), "never": False}
        if not opened[item["shown_by"]]:
            names.add(item["date"])
        if not dated:
            names.update(name for name in [item["quantity"]] + item["extra"] if name)
        if dated or not empty(values.get(item["vendors"])):       # dated without a vendor yet: the app asks for both
            challans_shown.update([item["challan"], item["bill"]])
    for phase, item in items:
        names.update(name for name in (item["challan"], item["bill"]) if name and name not in challans_shown)
    return names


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

    all_dates = [item["date"] for phase in PHASES for item in phase["materials"]]
    given = [day for day in (days.to_day(values.get(concept)) for concept in all_dates) if day]
    first = min(given) if given else None
    for ordinal, phase in zip(ORDINALS, PHASES):
        phase_dates = [item["date"] for item in phase["materials"]]
        if values.get(phase["gate"]) == "Yes" and not any(days.to_day(values.get(concept)) for concept in phase_dates):
            warn("D7", "You had selected {0} Phase Material is Given as Yes but not provided date for {1} phase. Please check!!!".format(
                ordinal, ordinal if ordinal != "First" else "first"), phase["gate"], *phase_dates)
        for item in phase["materials"]:
            day = check_date(item["date"])
            if day is None:
                continue
            if agreement and day == first and today >= day >= agreement and (day - agreement).days > FIRST_MATERIAL_DAYS:
                warn("D6", "{} is the first material given, so it cannot be more than {} days after the Date of agreement.".format(
                    item["date"], FIRST_MATERIAL_DAYS), AGREEMENT, *all_dates)
            if item["shown_by"] == "gate" and values.get(phase["gate"]) != "Yes":
                warn("D3", "{} has a date, but “{}” is not Yes, so the app does not show it.".format(item["label"], phase["gate"]),
                     item["date"], phase["gate"])
            for companion in [item["quantity"], item["challan"]] + item["extra"]:
                if companion and empty(values.get(companion)):
                    warn("D4", "{} is empty. The app asks for it once {} has a date.".format(companion, item["label"].lower()),
                         item["date"], companion)
    for concept in OTHER_DATES:
        check_date(concept)
    started, done = days.to_day(values.get(OTHER_DATES[0])), days.to_day(values.get(OTHER_DATES[1]))
    if started and done and done < started:
        warn("D5", "Date on which toilet construction is complete cannot be before the construction start date.", *OTHER_DATES[:2])
    for ordinal, phase in list(zip(ORDINALS, PHASES))[:0:-1]:       # third phase first, then second, as the form does
        phase_dates = [item["date"] for item in phase["materials"]]
        latest = max([day for day in (days.to_day(values.get(concept)) for concept in phase_dates) if day], default=None)
        if done and latest and done < latest:
            warn("D8", "You have selected Toilet Completion Date before the {} Phase Material delivery date. Please check!!!".format(ordinal),
                 OTHER_DATES[1], *phase_dates)
            break
    for concept, (text, low, high) in RANGES.items():
        try:
            amount = float(values.get(concept))
        except (TypeError, ValueError):
            continue
        if not low <= amount <= high:
            warn("D9", text, concept)
    return found
