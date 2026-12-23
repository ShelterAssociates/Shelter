"""The data team's check of the numbers a donor card takes from the records.

reports/services/autofill.py counts the records and stores what they say in MonthlyFigure; this file is about what
people do with it: which lines still need a check, ticking one, taking the records' number, and what a change to a
number does to its tick. Everything here is off until settings.DONOR_CARD_AUTOFILL is True.
"""

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from reports.models import BeneficiaryIndicator, Deliverable, MonthlyFigure, WorkProgressParameter
from reports.services import donor_history
from reports.services.donor_history import EMPTIED, once

ROWS = {
    # kind of box: (related name on the month, the column that names its line)
    "deliverable": ("deliverable_achievements", "deliverable_id"),
    "work": ("work_progress", "parameter_id"),
    "beneficiary": ("beneficiary_values", "indicator_id"),
}
MASTERS = {"deliverable": Deliverable, "work": WorkProgressParameter, "beneficiary": BeneficiaryIndicator}
NOT_A_CHECKER = "Only the data team can check numbers."
REASON_NEEDED = "Say why the number on the card differs from the records."
NOTHING_THERE = "There is no number to check on this line yet. Type it first."
LOWER = "This total is lower than last month's card. Say why."
NO_LINE = "The records have no figure for this line."
NOT_READ = "The records have not been read for this yet."
READ_SINCE = "The records have a number now: %d."
BROUGHT_CHANGED = "Brought forward from an earlier month. %s says %d now."
BY_PEOPLE = ("editor", "admin", "version")
# Totals that only grow; toilets under construction come and go.
MAY_FALL = ("building",)


def enabled():
    return settings.DONOR_CARD_AUTOFILL is True


def can_check(user):
    """The groups in settings.DONOR_CARD_CHECKERS, and superusers."""
    return bool(user.is_active and (
        user.is_superuser or user.groups.filter(name__in=settings.DONOR_CARD_CHECKERS).exists()))


def line_of(kind, row):
    return "%s:%d" % (kind, getattr(row, ROWS[kind][1]))


@once
def fields_of(monthly_report):
    """{line: {field key: number on the card}} for every box of the month. The rows of a slum that was taken off the
    project stay stored, but they are on no card and count nowhere."""
    slums = set(monthly_report.project_report.project_locations.values_list("id", flat=True))
    lines = {}
    for kind, (related, _) in ROWS.items():
        for row in getattr(monthly_report, related).all():
            if kind == "work" and row.location_id not in slums:
                continue
            lines.setdefault(line_of(kind, row), {})["%s:%d" % (kind, row.id)] = row.value
    return lines


@once
def stored_figures(monthly_report):
    """{line: MonthlyFigure}, also while auto-fill is off: a number that was missing is still missing then."""
    return {figure.line: figure for figure in monthly_report.figures.select_related("checked_by")}


def figures_of(monthly_report):
    return stored_figures(monthly_report) if enabled() else {}


def cells_of(figure):
    cells = figure.records.get("cells") if isinstance(figure.records, dict) else None
    return cells if isinstance(cells, dict) else {}


def part(figure, name):
    found = figure.records.get(name) if isinstance(figure.records, dict) else None
    return found if found else {} if name == "by_hand" else []


def differs(figure, on_card):
    """The boxes whose number on the card is not the records' number."""
    cells = cells_of(figure)
    return [key for key, value in on_card.items() if key in cells and cells[key] != value]


def seen_cells(figure):
    """What the records said when the line was ticked, or None."""
    seen = figure.checked_values.get("records") if isinstance(figure.checked_values, dict) else None
    return seen if isinstance(seen, dict) else None


def changed_since_check(figure):
    """True when the records of a checked line no longer say what they said when it was ticked."""
    return figure.is_checked and seen_cells(figure) not in (None, cells_of(figure))


def is_typed(key, last_events):
    """True when the number in a box is a person's. A box somebody emptied again waits for a number."""
    event = last_events.get(key)
    return event is not None and event.source in BY_PEOPLE and event.after != EMPTIED


def is_settled(figure):
    """True for a line that is ticked beside what the records say now."""
    return figure.is_checked and not changed_since_check(figure)


def not_typed(figure, last_events):
    """The boxes the records cannot fill and no person has typed."""
    return [key for key in part(figure, "by_hand") if not is_typed(key, last_events)]


@once
def unfilled(monthly_report):
    """{field key: why the records give no number for it}, typed by a person or not: the boxes that may be empty."""
    figures, on_card = stored_figures(monthly_report), fields_of(monthly_report)
    # A month whose numbers were typed before the records were ever read for it is nobody's gap.
    to_read = enabled() and (figures or not any(any(cells.values()) for cells in on_card.values()))
    if not figures and not to_read:
        return {}
    with_rule = {"%s:%d" % (kind, row_id) for kind, model in MASTERS.items()
                 for row_id in model.objects.exclude(rule="").values_list("id", flat=True)} if to_read else ()
    why = {}
    for line, cells in on_card.items():
        figure = figures.get(line)
        by_hand, counted = (part(figure, "by_hand"), cells_of(figure)) if figure is not None else ({}, {})
        for key in cells:
            if key in by_hand:
                why[key] = by_hand[key]
            elif key not in counted and line in with_rule:
                why[key] = NOT_READ
    return why


@once
def missing_words(monthly_report):
    """{field key: why} of the boxes with no number from anywhere: the records gave none, nobody typed one, and no
    earlier month's total stands in them. They show as – on the card, and never as 0."""
    figures, on_card = stored_figures(monthly_report), fields_of(monthly_report)
    why = dict(unfilled(monthly_report))
    if not figures and not why:
        return {}
    last_events = donor_history.last_number_events(monthly_report)
    for line, figure in figures.items():
        # Read after the month was finished without it: it is on no card until someone, or the nightly job, puts it there
        why.update({key: READ_SINCE % number for key, number in cells_of(figure).items() if number})
    return {key: why[key] for cells in on_card.values() for key, value in cells.items()
            if key in why and not value and not is_typed(key, last_events)}


def missing_boxes(monthly_report):
    return set(missing_words(monthly_report))


@once
def moved_since_brought(monthly_report):
    """{field key: sentence} of the numbers brought forward from an earlier month that says something else by now."""
    from reports.services.donor_card import month_label, source_month, values_from

    last_events = donor_history.last_number_events(monthly_report)
    brought = {key: event.after for key, event in last_events.items() if event.source == "earlier"}
    source = source_month(monthly_report) if brought else None
    if source is None:
        return {}
    now = values_from(monthly_report, source)
    return {key: BROUGHT_CHANGED % (month_label(source.month), now[key]) for key, value in brought.items()
            if key in now and str(now[key]) != value}


@once
def gap_words(monthly_report):
    """{field key: why the records gave no number, or only part of one} for the marks beside the editor's boxes."""
    words = {}
    figures = figures_of(monthly_report)
    last_events = donor_history.last_number_events(monthly_report) if figures else {}
    for figure in figures.values():
        by_hand = part(figure, "by_hand")
        for key in not_typed(figure, last_events):
            words[key] = by_hand[key]
        if not figure.is_checked:
            for key, sentences in untyped_gaps(figure, last_events).items():
                words[key] = "Only partly filled. " + " ".join(sentences)
    if enabled():
        words.update(moved_since_brought(monthly_report))
    words.update(missing_words(monthly_report))
    return words


def may_be_empty(monthly_report):
    """The boxes a person may leave without a number, or empty again."""
    return sorted(set(unfilled(monthly_report)) | missing_boxes(monthly_report))


def gaps_of(figure):
    """{field key: [what the records left out of its number]}."""
    found = figure.records.get("gaps") if isinstance(figure.records, dict) else None
    return found if isinstance(found, dict) else {}


def untyped_gaps(figure, last_events):
    """The same, without the boxes whose number a person typed: theirs is not the records' part of one."""
    return {key: sentences for key, sentences in gaps_of(figure).items() if not is_typed(key, last_events)}


def gap_warnings(monthly_report, card):
    """[{"message", "open", "line"}]: lines with a missing number first, then lines only partly filled."""
    missing, on_card, figures = missing_boxes(monthly_report), fields_of(monthly_report), figures_of(monthly_report)
    moved = moved_since_brought(monthly_report) if enabled() else {}
    last_events = donor_history.last_number_events(monthly_report) if figures else {}
    without, partly = [], []

    def place_of(line, key):
        return {"open": "check", "line": line} if line in figures else {"open": "field", "field": key}

    for line, name in shown_lines(card):
        boxes = on_card.get(line, {})
        count = len(missing.intersection(boxes))
        if count:
            where = " in %d slum%s" % (count, "" if count == 1 else "s") if line.startswith("work") else ""
            without.append(dict({"message": "%s: number missing%s. The card shows – for it." % (name, where)},
                                **place_of(line, next(key for key in boxes if key in missing))))
        elif line in figures and untyped_gaps(figures[line], last_events):
            partly.append({"message": "%s: the records fill it only partly." % name, "open": "check", "line": line})
        for key in boxes:
            if key in moved:
                partly.append(dict({"message": "%s: %s" % (name, moved[key])}, **place_of(line, key)))
                break
    return without + partly


def fallen(figure, on_card, previous, missing=()):
    """The boxes whose total is lower than on last month's card."""
    if figure.rule in MAY_FALL:
        return []
    return [key for key, value in on_card.items()
            if key not in missing and previous.get(key) is not None and value < previous[key]]


def disagreeing(card, figures, on_card, missing):
    """[(line, name, total, other name, other total)]: lines counted by one rule that say different totals. A line
    with a missing number has no total to compare."""
    first, found = {}, []
    for line, name in shown_lines(card):
        if line not in figures or missing.intersection(on_card.get(line, {})):
            continue
        rule, total = figures[line].rule, sum(on_card.get(line, {}).values())
        if rule not in first:
            first[rule] = (name, total)
        elif first[rule][1] != total:
            found.append((line, name, total) + first[rule])
    return found


def disagreements(monthly_report, card):
    """The same, as sentences for the finish box: [(line, sentence)]."""
    return [(line, "%s adds up to %d, but %s says %d. They count the same thing." % (name, total, other, other_total))
            for line, name, total, other, other_total in disagreeing(
                card, figures_of(monthly_report), fields_of(monthly_report), missing_boxes(monthly_report))]


def shown_lines(card):
    """[(line, name)] of the lines this month's card shows, in the card's order."""
    return (
        [("deliverable:%d" % item["deliverable_id"], item["name"]) for item in card["deliverables"]]
        + [("work:%d" % row["parameter_id"], row["name"]) for row in card["work"]["rows"]]
        + [("beneficiary:%d" % item["indicator_id"], item["name"]) for item in card["beneficiaries"]])


def shown_line_ids(project_report, deliverable_ids=None, active=None):
    """The lines a project's cards show, from its settings alone. The lists can be given, for many projects at once."""
    from reports.services.donor_card import project_settings

    chosen = project_settings(project_report, active)
    if deliverable_ids is None:
        deliverable_ids = project_report.project_deliverables.values_list("deliverable_id", flat=True)
    return {"deliverable:%d" % i for i in deliverable_ids} | {"work:%d" % i for i in chosen["parameters"]} | {
        "beneficiary:%d" % i for i in chosen["indicators"]}


def unchecked(monthly_report, card):
    """[(line, name)] of the lines on the card that have a figure from the records and no tick beside what it says now.
    A line whose every number is missing has nothing to tick."""
    figures, missing, on_card = figures_of(monthly_report), missing_boxes(monthly_report), fields_of(monthly_report)
    return [(line, name) for line, name in shown_lines(card)
            if line in figures and not is_settled(figures[line]) and not missing.issuperset(on_card.get(line, {}))]


def check_rows(monthly_report, card):
    """The lines of the check box in the editor: what is on the card, what the records say, and what to look at.

    Lines that need a decision come first, then the ones still to tick, then the checked ones."""
    figures = figures_of(monthly_report)
    if not figures:
        return []
    from reports.services.donor_card import previous_values

    on_card, previous = fields_of(monthly_report), previous_values(monthly_report)
    last_events, why_missing = donor_history.last_number_events(monthly_report), missing_words(monthly_report)
    missing = set(why_missing)
    finished = monthly_report.status == "completed"
    places = {"work:%d" % row.id: row.location_id for row in monthly_report.work_progress.all()}
    names = {place["id"]: place["name"] for place in card["work"]["locations"]}
    against = {line: sentence for line, sentence in disagreements(monthly_report, card)}
    moved = moved_since_brought(monthly_report)
    rows = []

    def place_of(key):
        return names.get(places.get(key), "")

    for line, name in shown_lines(card):
        figure = figures.get(line)
        if figure is None:
            continue
        typed, cells, by_hand = on_card.get(line, {}), cells_of(figure), part(figure, "by_hand")
        open_boxes, gaps = not_typed(figure, last_events), untyped_gaps(figure, last_events)
        unread = [key for key in typed if key in missing and key not in by_hand]
        total = sum(cells.values())
        before = figure.records.get("before") if isinstance(figure.records, dict) else None
        seen = seen_cells(figure)
        row = {
            "line": line,
            "name": name,
            "field": next(iter(typed), ""),
            "card": sum(typed.values()),
            "records": total if cells else None,
            "before": before,
            "added": total - before if isinstance(before, int) and cells else None,
            "notes": part(figure, "notes"),
            "against": against.get(line, ""),
            "by_hand": [{"place": place_of(key), "why": why, "field": key, "card": typed.get(key, 0),
                         "typed": key not in open_boxes, "missing": key in missing,
                         "moved": moved.get(key, "")} for key, why in by_hand.items() if key in typed]
            + [{"place": place_of(key), "why": why_missing[key], "field": key, "card": 0, "typed": False,
                "missing": True, "moved": ""} for key in unread],
            "gaps": [{"place": place_of(key), "words": sentences, "field": key} for key, sentences in gaps.items()
                     if key in typed],
            "missing": len(missing.intersection(typed)),
            "nothing": bool(typed) and missing.issuperset(typed),
            "different": [{"place": place_of(key), "card": typed[key], "records": cells[key], "field": key}
                          for key in differs(figure, typed) if key not in missing],
            "fallen": [{"place": place_of(key), "card": typed[key], "previous": previous[key], "field": key}
                       for key in fallen(figure, typed, previous, missing)],
            "moved": {"was": sum(seen.values()), "now": total if cells else None} if finished and changed_since_check(figure) else None,
            "checked": is_settled(figure),
            "checked_by": figure.checked_by.get_username() if figure.checked_by else "",
            "checked_at": donor_history.when(figure.checked_at) if figure.checked_at else "",
            "reason": figure.reason,
            "read_at": donor_history.when(figure.read_at),
        }
        row["needs_reason"] = bool(row["different"] or row["fallen"])
        carried = set(open_boxes).intersection(typed) - missing
        row["to_decide"] = bool(row["moved"] or row["against"] or any(moved.get(key) for key in typed)
                                or (not row["checked"] and (row["needs_reason"] or carried)))
        rows.append(row)
    return sorted(rows, key=lambda row: (not row["missing"], not row["to_decide"], not row["gaps"], row["checked"]))


class NotChecked(Exception):
    """A tick was refused; the message says why."""


def tick(monthly_report, line, name, user, reason="", seen=None):
    """The data team confirms one line, for all its slums. Raises StaleDraft when the month moved since `seen`: nobody
    ticks a number they have not seen."""
    from reports.services.donor_card import lock_seen, previous_values

    reason = (reason or "").strip()[:255]
    if not can_check(user):
        raise NotChecked(NOT_A_CHECKER)
    with transaction.atomic():
        monthly_report = lock_seen(monthly_report, seen)
        figure = MonthlyFigure.objects.select_for_update().filter(monthly_report=monthly_report, line=line).first()
        if figure is None or not enabled():
            raise NotChecked(NO_LINE)
        typed, missing = fields_of(monthly_report).get(line, {}), missing_boxes(monthly_report)
        if typed and missing.issuperset(typed):
            raise NotChecked(NOTHING_THERE)
        if not reason:
            if set(differs(figure, typed)) - missing:
                raise NotChecked(REASON_NEEDED)
            if fallen(figure, typed, previous_values(monthly_report), missing):
                raise NotChecked(LOWER)
        values = {"card": typed, "records": cells_of(figure)}
        if figure.is_checked and figure.checked_values == values and figure.reason == reason:
            return figure  # pressed twice
        figure.is_checked = True
        figure.checked_by, figure.checked_at = user, timezone.now()
        figure.checked_values = values
        figure.reason = reason
        figure.save()
        donor_history.log_month(monthly_report, "tick", user, label=name, after="Checked: %d" % sum(typed.values()),
                                reason=reason)
    return figure


def untick(monthly_report, lines, user=None, why="", source="editor"):
    """Takes the tick off lines whose number changed."""
    for figure in MonthlyFigure.objects.filter(monthly_report=monthly_report, line__in=list(lines), is_checked=True):
        figure.is_checked = False
        figure.save(update_fields=["is_checked"])
        donor_history.log_month(monthly_report, "tick", user, source=source, label=line_name(figure.line),
                                before="Checked", after="Needs a check again", reason=why)


def untick_moved(monthly_report, user=None):
    """A finished month that is opened again: what was ticked beside other records needs a look before the next version."""
    lines = [line for line, figure in figures_of(monthly_report).items() if changed_since_check(figure)]
    if lines:
        untick(monthly_report, lines, user, "The records changed after it was checked", source="records")


def line_name(line):
    kind, _, number = line.partition(":")
    return MASTERS[kind].objects.filter(id=number).values_list("name", flat=True).first() or line


def records_values(monthly_report, line):
    """{field key: the records' number} for one line, to put on the card."""
    figure = figures_of(monthly_report).get(line)
    return cells_of(figure) if figure is not None else {}
