"""Data checks for one household row, the rules of the old grid's colour legend plus the new cross-source ones."""

from mastersheet.sheet.legacy import to_date

AGREEMENT = "agreement_date_str"
P1 = "phase_one_material_date_str"
P2 = "phase_two_material_date_str"
P3 = "phase_three_material_date_str"
DONE_ON = "completion_date_str"
NO_AGREEMENT = ("Agreement cancel", "Written-off")      # not counted as agreements, though the date is there

CHECKS = (
    ("missing_date", "A phase date is missing", "A later date is filled but an earlier one is not"),
    ("date_order", "Dates out of order", "A phase date is earlier than the one before it"),
    ("late_p1", "Phase 1 late", "No phase 1 material more than 8 days after the agreement"),
    ("late_p2", "Phase 2 late", "No phase 2 material more than 8 days after phase 1"),
    ("late_p3", "Phase 3 late", "No door more than 8 days after phase 2"),
    ("late_completion", "Completion late", "Not completed more than 8 days after the last material"),
    ("completed_not_given", "Completed, material not given",
     "The toilet is completed but a phase, or bricks, cement, sand, pan or tiles, was not given; the Not given column says which"),
    ("no_registration", "No registration", "Toilet, SBM, invoice or mobilisation data but no household registration"),
    ("material_shifted", "Material shifted", "Material of a phase was moved to another house"),
    ("incorrect_cpod", "Place of defecation contradicts agreement", "Own toilet or SBM instalment, yet an SA agreement exists"),
    ("written_off", "Written off", "Status is Written-off"),
    ("both_forms", "On both toilet forms", "Visits on Daily Reporting and on the new Tracking form"),
    ("no_challan", "Delivered, no challan",
     "Tracking form households: a phase has a delivery date but no Delivery Register challan lists the house (not "
     "asked for a phase shifted from or to another house, nor for a written-off house)"),
    ("challan_no_invoice", "Challan, no invoice", "A challan lists the house but no invoice line covers it"),
    ("invoice_no_delivery", "Invoice, no delivery", "An invoice line covers the house for a phase with no delivery date"),
    ("monitoring_due", "Monitoring due",
     "Material delivered on or after the day monitoring became compulsory, and no toilet monitoring visit has covered it"),
    ("cup_take_back", "Cup to take back",
     "A member's cup follow-ups reached the stop rule (three 'No' answers in total)"),
    ("cup_followup_overdue", "Cup follow-up overdue",
     "More than 35 days since the cup was given or since the last follow-up, and the follow-up is not finished"),
    ("no_mobilisation", "Agreement without mobilisation",
     "An SA toilet agreement exists but no mobilisation activity lists the house"),
)

# Which section of the page each check belongs to, for the Data checks tab and the workbook.
SECTIONS = (
    ("rhs", "RHS", ("no_registration", "incorrect_cpod")),
    ("toilet", "Toilet", ("missing_date", "date_order", "late_p1", "late_p2", "late_p3", "late_completion",
                          "completed_not_given", "material_shifted", "written_off", "both_forms")),
    ("monitoring", "Monitoring", ("monitoring_due",)),
    ("accounts", "Challans and invoices", ("no_challan", "challan_no_invoice", "invoice_no_delivery")),
    ("mhm", "MHM", ("cup_take_back", "cup_followup_overdue")),
    ("mobilisation", "Mobilisation", ("no_mobilisation",)),
)
SECTION_OF = {key: section for section, _, keys in SECTIONS for key in keys}

TITLES = {key: title for key, title, _ in CHECKS}
LATE = {"#f9a4a4": "late_p1", "#f2f29f": "late_p2", "#aaf9a4": "late_p3", "#aaa4f4": "late_completion"}
TRACKING_FORM = "Tracking form"
MISSING = "#a9d2fc"
WRONG = "#fc0707"


def in_order(later, earlier):
    """True unless both dates exist and `later` is before `earlier` (the old checkCorrect)."""
    if later is None or earlier is None:
        return True
    return to_date(later) >= to_date(earlier)


def date_flags(row):
    """Sets the old hidden flag columns (a_missing ... c_amb) exactly as the old grid's script did; a phase that came from
    another house keeps its original date, which may be before this house's agreement."""
    get = row.get
    received = {phase for phase, one in (get("phases") or {}).items() if one.get("received")}
    for key in ("a_missing", "p1_missing", "p2_missing", "p3_missing", "a_amb", "p1_amb", "p2_amb", "p3_amb", "c_amb"):
        row[key] = ""
    if not get(AGREEMENT) and (get(P1) or get(P2) or get(P3) or get(DONE_ON)):
        row["a_missing"] = MISSING
    if not get(P1) and (get(P2) or get(P3) or get(DONE_ON)):
        row["p1_missing"] = MISSING
    if get(P1) != get(P3):
        if not get(P2) and (get(P3) or get(DONE_ON)):
            row["p2_missing"] = MISSING
        if not get(P3) and get(DONE_ON):
            row["p3_missing"] = MISSING
        elif not get(P2) and get(DONE_ON):
            row["p2_missing"] = MISSING
    if "p1" not in received and not in_order(get(P1), get(AGREEMENT)):
        row["a_amb"] = row["p1_amb"] = WRONG
    if not in_order(get(P2), get(P1)):
        row["p1_amb"] = row["p2_amb"] = WRONG
    if get(P1) != get(P3):
        if not in_order(get(P3), get(P2)):
            row["p2_amb"] = row["p3_amb"] = WRONG
        if not in_order(get(DONE_ON), get(P3)):
            row["p3_amb"] = row["c_amb"] = WRONG
    elif not in_order(get(DONE_ON), get(P2)):
        row["p2_amb"] = row["c_amb"] = WRONG


def row_checks(row):
    """The check keys a household row fails."""
    date_flags(row)
    found = []
    if any(row[key] for key in ("a_missing", "p1_missing", "p2_missing", "p3_missing")):
        found.append("missing_date")
    if any(row[key] for key in ("a_amb", "p1_amb", "p2_amb", "p3_amb", "c_amb")):
        found.append("date_order")
    if row.get("delay_flag") in LATE:
        found.append(LATE[row["delay_flag"]])
    if row.get("not_given"):
        found.append("completed_not_given")
    if row.get("no_rhs_flag"):
        found.append("no_registration")
    if row.get("material_shifts"):
        found.append("material_shifted")
    if row.get("incorrect_cpod"):
        found.append("incorrect_cpod")
    if row.get("status") == "Written-off":
        found.append("written_off")
    if row.get("both_forms") == "Yes":
        found.append("both_forms")
    phases = row.get("phases", {})
    if row.get("toilet_form") == TRACKING_FORM and row.get("status") != "Written-off" and any(
            p["delivered"] and not p["challans"] and not p.get("moved") for p in phases.values()):
        found.append("no_challan")
    if any(p["challans"] and not p["invoices"] and key != "st" for key, p in phases.items()):
        found.append("challan_no_invoice")
    if any(p["invoices"] and not p["delivered"] for p in phases.values()):
        found.append("invoice_no_delivery")
    if any(p["monitoring"] == "Due" for p in phases.values()):
        found.append("monitoring_due")
    if row.get("mhm_take_back"):
        found.append("cup_take_back")
    if row.get("mhm_overdue"):
        found.append("cup_followup_overdue")
    if (row.get(AGREEMENT) and row.get("status") != "Agreement cancel" and not row.get("activities")
            and not row.get("no_rhs_flag")):
        found.append("no_mobilisation")
    return found
