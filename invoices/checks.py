"""Checks A1–A38 on a bill, as remarks: stop (cannot be entered), reason (needs one), question (a house is off the bill until it
is answered), hold (cannot be paid), remark."""

from collections import namedtuple

from django.conf import settings

from invoices import periods
from invoices.models import CASES
from invoices.money import broken_rules
from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.not_given import NAMED, PHASE_OF, covers

Remark = namedtuple("Remark", "code kind text where")
STOP, REASON, QUESTION, HOLD, REMARK = "stop", "reason", "question", "hold", "remark"
KINDS = dict({"A{}".format(number): STOP for number in range(1, 26)}, A13=HOLD, A19=REASON, A23=REMARK, A28=STOP, A29=STOP,
             A24=REMARK, A26=REMARK, A27=REMARK, A30=REMARK, A31=STOP,
             A32=STOP, A33=STOP, A34=REMARK, A35=STOP, A36=REMARK, A37=QUESTION, A38=STOP)
VERIFIED_STATES = ("verified", "exception")
OUTSIDE_LINES = ("A7", "A8", "A10", "A11")
CHECKED_FIRST = ("A3", "A4", "A31", "A38")      # the challan, the house on it, its monitoring and its agreement
NEVER_ADDED = ("A2",) + CHECKED_FIRST           # also a house whose challan is not in AVNI
FOR_BILLED = ("A31", "A38")     # asked only of the houses a bill takes something for


def remark(code, text, kind=None, **where):
    return Remark(code, kind or KINDS[code], text, where)


def day_text(day):
    return day.strftime("%d-%b-%Y") if day else "no date"


def phase_text(phase):
    return PHASE_NAMES.get(phase, phase)


def houses_text(numbers):
    return "house{} {}".format("" if len(numbers) == 1 else "s", ", ".join(numbers))


def in_scope(day, verify_from):
    return day is not None and verify_from is not None and day >= verify_from


def waits_of(waits, kind, record_uuid, household_uuid=""):
    from invoices.sources import NOT_THERE

    return (waits or {}).get((kind, record_uuid, household_uuid), NOT_THERE)


def challan_problems(challan, states, verify_from, waits=None):
    """A3: the challan itself, when verification holds it. waits: sources.papers."""
    from invoices.sources import paper_state

    if not challan["phase"]:
        return [remark("A3", "Challan {} of {}: its phase \"{}\" is not known; correct it in AVNI".format(
            challan["number"], day_text(challan["day"]), challan.get("phase_text", "")), challan=challan["uuid"])]
    state = paper_state(states, "challan", challan["uuid"])
    if state in VERIFIED_STATES or (state == "missing" and not in_scope(challan["day"], verify_from)):
        return []
    words = waits_of(waits, "challan", challan["uuid"])
    return [remark("A3", "Challan {} of {} is not verified yet: {}".format(challan["number"], day_text(challan["day"]), words),
                   challan=challan["uuid"], waits=words)]


def house_problems(uuid, house, missing, phase, challan, states, verify_from, challan_from, waits=None, needs_agreement=False):
    """Rules of one house that do not depend on the vendor: A2, A4–A9, A22 (no sponsor in AVNI), A38.
    waits: sources.papers; needs_agreement: the city bills a house only after its agreement is verified."""
    from invoices.sources import paper_state

    if house is None:
        return [remark("A8", "House on challan {}: {}".format(challan["number"] if challan else "", missing or
                                                                "The household is not in the synced copy"), house=uuid)]
    number, toilet, found = house["number"], house["toilet"], []
    if not house.get("avni_sponsor"):
        found.append(remark("A22", "House {}: no sponsor picked in AVNI".format(number), house=uuid, number=number))
    given = toilet["dates"].get(phase)
    went = house["away"].get(phase)
    if went and went.outside:
        found.append(remark("A35", "House {}: {} material went to a house outside the slum{}. It is billed here, on its own challan; do not "
                                   "bill it in the other slum too".format(number, phase_text(phase), " on " + day_text(went.on) if went.on else ""),
                            REMARK, house=uuid, number=number))
    elif went:
        found.append(remark("A7", "House {}: {} material was shifted to {}; bill {}".format(
            number, phase_text(phase), houses_text(went.to), houses_text(went.to) if len(went.to) == 1 else "those houses"),
            house=uuid, number=number))
    if challan is not None:
        state = paper_state(states, "challan_house", challan["uuid"], uuid)
        if state not in VERIFIED_STATES and (state != "missing" or in_scope(challan["day"], verify_from)):
            words = waits_of(waits, "challan_house", challan["uuid"], uuid)
            found.append(remark("A4", "House {}: its line on challan {} is not verified yet: {}".format(number, challan["number"], words),
                                house=uuid, number=number, waits=words))
        if given is None:
            found.append(remark("A6", "House {}: the toilet data does not mark {} as given".format(number, phase_text(phase)),
                                house=uuid, number=number))
        elif challan["day"] and abs((given - challan["day"]).days) > settings.VERIFICATION_DATE_TOLERANCE_DAYS:
            found.append(remark("A6", "House {}: given on {} in the toilet data, challan {} is dated {}".format(
                number, day_text(given), challan["number"], day_text(challan["day"])), house=uuid, number=number))
    else:
        if given is None:
            found.append(remark("A9", "House {}: the toilet data does not mark {} as given".format(number, phase_text(phase)),
                                house=uuid, number=number))
        elif given >= challan_from:
            found.append(remark("A2", "House {}: {} given on {}, on or after {}, needs its challan in AVNI".format(
                number, phase_text(phase), day_text(given), day_text(challan_from)), house=uuid, number=number))
    agreement = paper_state(states, "agreement", uuid, uuid)
    agreement_scope = in_scope(toilet.get("agreement"), verify_from) or in_scope(challan["day"] if challan else given,
                                                                                    verify_from)
    # What was brought is paid: to a written-off house, extra to a house whose shifted material went on, or gone from the slum.
    again = house.get("again_in_old_form")
    stays = house.get("written_off") or house.get("moved_on") or went and went.outside
    if toilet.get("is_cancelled") and (not stays or again and challan is not None and challan["day"] and challan["day"] >= again):
        found.append(remark("A5", "House {}: the agreement is cancelled{}".format(number, " in its Tracking entry, and Daily Reporting has a new "
                            "one. Enter the new agreement and its material in the Tracking form in AVNI, as a new entry; then the challans "
                            "of both can be billed" if again else ""), house=uuid, number=number))
    elif needs_agreement and not needs_no_agreement(house, went) and agreement not in VERIFIED_STATES and (
            agreement != "missing" or agreement_scope):
        words = waits_of(waits, "agreement", uuid, uuid)
        found.append(remark("A38", "House {}: its agreement is not verified yet: {}".format(number, words), house=uuid, number=number,
                            waits=words))
    return found


def needs_no_agreement(house, went):
    """A house whose material is paid although its agreement can no longer be verified: written off, cancelled after the
    material went on or left the slum, or an earlier agreement of the house (the paper is of the present one)."""
    return bool(house.get("written_off") or house["toilet"].get("is_cancelled") or went and went.outside or periods.MARK in house["uuid"])


def delivery_problems(uuid, house, phase, delivery, unclear=""):
    """A35: what only a person can say about the extra deliveries of a house (house: its own facts)."""
    from invoices.extra import questions_for_a_person

    found = [(True, unclear)] if unclear else []
    found += questions_for_a_person(house, phase, delivery) if delivery else []
    return [remark("A35", text, STOP if stops else REMARK, house=uuid, number=house["number"]) for stops, text in found]


def monitoring_problem(uuid, number, phase, entry, chains=None):
    """A31: the challan's phase of a house is not monitored yet: no visit, a visit sent back, or one nobody checked."""
    from invoices.sources import waits_for

    visit = entry.get("visit") if entry else None
    state = entry.get("state") if entry and visit is not None else "missing"
    if state == "rejected":
        return remark("A31", "House {}: its {} visit was sent back".format(number, phase_text(phase)), house=uuid, number=number,
                      waits="sent back", visit=visit.pk)
    if state == "waiting":
        return remark("A31", "House {}: its {} visit is not checked yet: {}".format(number, phase_text(phase), waits_for(visit, chains)),
                      house=uuid, number=number, waits="not checked", visit=visit.pk)
    return remark("A31", "House {}: no {} monitoring visit yet".format(number, phase_text(phase)), house=uuid, number=number, waits="")


def only_billed(remarks, billed):
    """A31 and A38 hold a house only when this bill takes something for it."""
    return [r for r in remarks if r.code not in FOR_BILLED or r.where.get("house") in billed]


def billable(entry, phase, vendor):
    """Whether a house of a group goes on this vendor's lines at all."""
    return entry["facts"] is not None and not any(problem.code in OUTSIDE_LINES for problem in entry["problems"]) \
        and not vendor_problems(entry["uuid"], entry["facts"], phase, vendor)


def vendor_problems(uuid, house, phase, vendor):
    """A10 / A11: whether AVNI names this vendor for the house and phase."""
    if house is None or vendor.id in house["vendors"].get(phase, set()):
        return []
    unmapped = sorted(house["unmapped"].get(phase, set()))
    if unmapped:
        return [remark("A11", "House {}: vendor name not mapped: {}".format(house["number"], ", ".join(unmapped)),
                       house=uuid, number=house["number"])]
    return [remark("A10", "House {}: AVNI does not name {} for {}".format(house["number"], vendor.name, phase_text(phase)),
                   house=uuid, number=house["number"])]


def money_text(amount):
    from invoices.money import rupees

    return rupees(amount)


def left_out(problem):
    return remark(problem.code, "{} (left out of this bill)".format(problem.text), REMARK, **problem.where)


def left_out_for(group):
    from invoices.compose import left_out_by_item

    return left_out_by_item(group)


def group_remarks(group, vendor, card_phases, billed):
    """Remarks of one chosen group: the challan, its houses for this vendor, and houses left out. billed: uuids on its lines."""
    found = list(group["problems"])
    houses_for_vendor = 0
    for entry in group["houses"].values():
        outside = [p for p in entry["problems"] if p.code in OUTSIDE_LINES]
        outside += vendor_problems(entry["uuid"], entry["facts"], group["phase"], vendor)
        if outside:
            found.extend(left_out(problem) for problem in outside)
        else:
            houses_for_vendor += 1
            found.extend(only_billed(entry["problems"], billed))
    found.extend(not_given_remarks(dict(group, left_out=left_out_for(group))))
    for number, material, first in group.get("repeated", []):
        found.append(remark("A1", "House {}: {} is already on {} in this bill (left out)".format(
            number, material, "challan " + first if first != "the toilet data" else first), REMARK))
    found.extend(remark("A35", text, house=uuid, number=number) for uuid, number, text in group.get("ask", []))
    if houses_for_vendor and group["phase"] not in card_phases:
        found.append(remark("A12", "No rate card of {} for {} materials".format(vendor.name, phase_text(group["phase"]))))
    return found


def missing_count_text(house):
    """Why a count is wanted for a house: compulsory for Type A-D, else plainly missing."""
    if house.get("compulsory"):
        return "{} must have bricks, cement and sand counts in AVNI".format(CASES.get(house["kit_type"], "Type A-D"))
    return "AVNI has no count for this house"


def count_stop(house, name):
    """The stop for a counted item of a house in the ready list and on the bill: A32 compulsory, A17 bad or 0, A14 blank."""
    number = house["number"]
    if house.get("compulsory") and not (house["quantity"] or 0) > 0 and house.get("bad_count") is None:
        return remark("A32", "House {}: no {} count in AVNI ({})".format(number, name, missing_count_text(house)),
                      house=house["uuid"], number=number)
    if house.get("bad_count") is not None:
        return remark("A17", "House {}: AVNI count of {} is {}; ask the data team to correct it".format(
            number, name, house["bad_count"]), house=house["uuid"], number=number)
    if house["quantity"] is None:
        return None
    if house["quantity"] <= 0:
        return remark("A17", "House {}: quantity of 0 for {}".format(number, name), house=house["uuid"], number=number)
    return None


def not_given_remarks(group):
    """A30: houses that did not get an AVNI-counted item are left out of that item only."""
    found = []
    for item in group.get("left_out", []):
        houses = item["houses"]
        shown = ", ".join(houses[:12]) + (" and {} more".format(len(houses) - 12) if len(houses) > 12 else "")
        found.append(remark("A30", "{} not given to house{} {} ({}): left out of this item only".format(
            item["material"], "" if len(houses) == 1 else "s", shown, item["why"]),
            material=item["material"], houses=houses))
    return found


def completed_remarks(groups, rows, lines):
    """A34: completed houses of the bill's slums that never got what this bill has a line for (rows of not_given, with bills).

    An item missing on a house of the chosen challans is left out here: the bill already says so (A30, A32)."""
    on_challan = {(group["slum_id"], group["phase"], entry["number"]) for group in groups for entry in group["houses"].values()}
    chosen, sold = {(group["slum_id"], group["phase"]) for group in groups}, {(line["phase"], line["material"].name) for line in lines}
    houses = {}
    for row in rows:
        for label in row["not_given"]:
            phase = PHASE_OF[label]
            if (row["slum_id"], phase) not in chosen or not any(covers(label, code, name) for code, name in sold) or (
                    label in NAMED and (row["slum_id"], phase, row["house"]) in on_challan):
                continue
            houses.setdefault((row["slum"], row["slum_id"], phase, label), []).append((row["house"], row["billed"][label]))
    several = len({slum_id for slum_id, phase in chosen}) > 1
    found = []
    for (slum, slum_id, phase, label), listed in houses.items():
        shown = ", ".join(house + (" (already on bill {})".format(", ".join(numbers)) if numbers else "") for house, numbers in listed[:12])
        if len(listed) > 12:
            shown += " and {} more (all on the Invoices overview)".format(len(listed) - 12)
        open_ones = sum(1 for house, numbers in listed if not numbers)
        found.append(remark("A34", "Completed, {} not given{}: house{} {}.{}".format(
            label, " in " + slum if several else "", "" if len(listed) == 1 else "s", shown,
            " No {} to bill for {}.".format(label.lower() if label in NAMED else label, "it" if open_ones == 1 else "them")
            if open_ones else ""), slum=slum_id, houses=[house for house, numbers in listed]))
    return found


def line_remarks(line, vendor):
    found = []
    name = line["material"].name
    if line["rate"] <= 0:
        found.append(remark("A17", "{}: rate of 0 on the rate card".format(name)))
    card_gst = line.get("card_gst_percent", line["gst_percent"])
    if vendor.gst_mode == "none" and card_gst > 0:
        found.append(remark("A16", "{} is set to No GST added but its rate card has {}% GST for {}".format(
            vendor.name, card_gst.normalize(), name)))
    for house in line["houses"]:
        stop = count_stop(house, name) if line.get("counted") else None
        if stop is not None:
            found.append(stop)
        elif house.get("bad_count") is not None:
            found.append(remark("A17", "House {}: AVNI count of {} is {}; ask the data team to correct it".format(
                house["number"], name, house["bad_count"]), house=house["uuid"], number=house["number"]))
        elif house["quantity"] is None:
            help = ("ask the data team for the AVNI count" if line.get("counted") else
                    "add the kit under Materials and kits, or type the quantity with Edit quantities")
            found.append(remark("A14", "House {}: no quantity for {} ({}): {}".format(
                house["number"], name, CASES.get(house["kit_type"], "case not set"), help), house=house["uuid"], number=house["number"],
                material=line["material"].id))
        elif house["quantity"] <= 0:
            found.append(remark("A17", "House {}: quantity of 0 for {}".format(house["number"], name), house=house["uuid"], number=house["number"]))
    return found


def sponsor_remarks(house, slum, allocations):
    number = house["number"]
    if not house["avni_sponsor"]:
        return []
    if house["sponsor"] is None:
        return [remark("A23", "House {}: sponsor name not mapped: {}".format(number, house["avni_sponsor"]),
                       house=house["uuid"], number=house["number"])]
    found = []
    if not house["sponsor_projects"]:
        found.append(remark("A23", "House {}: {} has no project in {}".format(number, house["sponsor"], slum.name),
                            house=house["uuid"], number=house["number"]))
    elif house["sponsor_project"] is None:
        found.append(remark("A23", "House {}: {} has {} projects in {}; pick one".format(
            number, house["sponsor"], len(house["sponsor_projects"]), slum.name), house=house["uuid"], number=house["number"]))
    for project, sponsor_id in allocations.get(number, []):
        if sponsor_id != house["sponsor"].id:
            found.append(remark("A24", "House {}: AVNI says {}, allocated to {}".format(number, house["avni_sponsor"], project),
                                house=house["uuid"], number=house["number"]))
    return found


def bill_remarks(draft):
    """A13, A18–A21: the bill's own fields."""
    from invoices.models import ChangeRequest, Invoice

    found = []
    figures, invoice = draft["figures"], draft["invoice"]
    if invoice is not None and ChangeRequest.objects.filter(invoice=invoice, status__in=("open", "corrected")).exists():
        found.append(remark("A13", "Change requests on this bill are still open with the data team"))
    if draft["bill_total"] is None:
        found.append(remark("A18", "Type the total printed on the bill"))
    elif abs(figures.round_off) > 1:
        found.append(remark("A19", "The total on the bill differs from the system's total by {} ({} against {})".format(
            money_text(abs(figures.round_off)), money_text(figures.bill_total), money_text(figures.system_total))))
    others = Invoice.objects.filter(vendor=draft["vendor"], bill_key=draft["bill_key"], is_practice=False).exclude(
        status="cancelled")
    if invoice is not None and invoice.pk:
        others = others.exclude(pk=invoice.pk)
    other = others.first() if draft["bill_key"] else None
    if other and not draft["practice"]:
        found.append(remark("A20", "Bill {} of {} is already entered (dated {})".format(
            other.bill_number, draft["vendor"].name, day_text(other.bill_date))))
    if draft["bill_date"] > draft["today"]:
        found.append(remark("A21", "The bill date {} is in the future".format(day_text(draft["bill_date"]))))
    else:
        days = [group["challan"]["day"] for group in draft["groups"] if group["challan"] and group["challan"]["day"]]
        if days and draft["bill_date"] < min(days):
            found.append(remark("A21", "The bill date {} is before challan date {}".format(
                day_text(draft["bill_date"]), day_text(min(days))), REASON))
    return found


def billed_by_group(lines):
    """{group key: {uuid of a house the bill takes something of it for}}."""
    found = {}
    for line in lines:
        found.setdefault(line["group"]["key"], set()).update(house["uuid"] for house in line["houses"])
    return found


def not_checked(draft, on_bill):
    """A2, A3, A4, A31 and A38 of what this bill would take and does not have yet: never added, not even to a draft.
    on_bill: {(challan uuid or "", phase, household uuid)} of the saved bill."""
    found, billed = [], billed_by_group(draft["lines"])
    for group in draft["groups"]:
        uuid = group["challan"]["uuid"] if group["challan"] else ""
        new = [group["houses"][key] for key in group["houses"] if group["houses"][key]["uuid"] in billed.get(group["key"], ())
               and (uuid, group["phase"], group["houses"][key]["uuid"]) not in on_bill]
        problems = (group["problems"] if new else []) + [problem for entry in new for problem in entry["problems"]]
        found += [problem for problem in problems if problem.code in NEVER_ADDED]
    return found


def remarks(draft):
    """Every remark of a draft bill, without repeats, stops first."""
    found = []
    card_phases = {material.phase for material in draft["card"]}
    billed = billed_by_group(draft["lines"])
    for group in draft["groups"]:
        found.extend(group_remarks(group, draft["vendor"], card_phases, billed.get(group["key"], ())))
    found.extend(draft["held"])
    found.extend(completed_remarks(draft["groups"], draft["completed_not_given"], draft["lines"]))
    seen_houses = set()
    for line in draft["lines"]:
        found.extend(line_remarks(line, draft["vendor"]))
        for house in line["houses"]:
            if (line["slum_id"], house["number"]) not in seen_houses:
                seen_houses.add((line["slum_id"], house["number"]))
                found.extend(sponsor_remarks(house, line["group"]["slum"], draft["allocations"].get(line["slum_id"], {})))
    if not draft["lines"] and not any(r.code == "A12" for r in found):
        found.append(remark("A12", "Nothing to bill for {} in the chosen challans".format(draft["vendor"].name)))
    found.extend(bill_remarks(draft))
    found.extend(sponsor_mix(draft["lines"]))
    unique, keys = [], set()
    for item in found:
        if (item.code, item.text) not in keys:
            keys.add((item.code, item.text))
            unique.append(item)
    order = {STOP: 0, REASON: 1, HOLD: 2, REMARK: 3}
    return sorted(unique, key=lambda item: (order[item.kind], int(item.code[1:])))


def sponsor_mix(lines):
    """A28: a bill is for one sponsor; houses of several sponsors on it stop it."""
    houses = {}
    for line in lines:
        for house in line["houses"]:
            if house.get("avni_sponsor"):
                houses.setdefault(house["avni_sponsor"].strip(), set()).add(house["number"])
    if len(houses) < 2:
        return []
    return [remark("A28", "One bill is for one sponsor; this one has houses of {}".format(
        ", ".join("{} ({})".format(name, len(numbers)) for name, numbers in sorted(houses.items()))))]


def money_problems(figures, lines, line_shares, charges_shares, has_houses=True):
    """A25: the money rules, broken only by a bug. A bill without houses has nowhere to share its charges."""
    broken = [rule for rule in broken_rules(figures, lines, line_shares, charges_shares)
              if has_houses or rule != "charges_shares"]
    return [remark("A25", "The bill's figures do not add up ({}); the developer has been told".format(", ".join(broken)))] \
        if broken else []
