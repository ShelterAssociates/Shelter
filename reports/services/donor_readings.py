"""What the records said for a donor card's boxes each night, kept in the History as "reading" lines.

A month's first reading decides, once, whether the nightly job may put numbers on its card (FILLS) or only reads it
(READ_ONLY): an old month people typed by hand before auto-fill is never written to. A box the records move after that
first reading is marked in the editor until the data team has seen it (a "seen" line, or a tick of its line).
"""

from django.db.models import Max, Min
from django.utils import timezone

from reports.models import (
    DonorCardEvent, MonthlyFigure, SponsorProjectDeliverable, SponsorProjectMonthlyReportDetails,
    SponsorProjectReportDetails,
)
from reports.services import donor_card, donor_figures, donor_history
from reports.services.donor_history import EMPTIED, once

FILLS = "fills the card"
READ_ONLY = "read only"
READINGS_SHOWN = 10
OFF = "Numbers from the records are switched off."


def lines_of(monthly_report):
    return DonorCardEvent.objects.filter(monthly_report=monthly_report, kind="reading")


def mode(monthly_report):
    """FILLS or READ_ONLY, as the month's first reading decided; None before it was ever read."""
    return lines_of(monthly_report).order_by("id").values_list("reason", flat=True).first() or None


def first_mode(monthly_report, latest):
    """The month that just ended, one nobody has entered anything in, or one the job filled before is filled."""
    if monthly_report.month == latest or donor_card.untouched(monthly_report) or monthly_report.figures.exists():
        return FILLS
    return READ_ONLY


@once
def last_readings(monthly_report):
    """{field: the newest reading line of that box}."""
    return {line.field: line for line in lines_of(monthly_report).order_by("field", "-id").distinct("field")}


def box_names(monthly_report, fields):
    """{field: "Toilets Completed · Bhimjyoti"} for the given boxes; a work box carries its slum."""
    rows = {}
    for kind, (related, column) in donor_figures.ROWS.items():
        ids = [int(field.partition(":")[2]) for field in fields if field.startswith(kind + ":")]
        if not ids:
            continue
        found = getattr(monthly_report, related).filter(id__in=ids)
        if kind == "work":
            found = found.select_related("location")
        for row in found:
            rows["%s:%d" % (kind, row.id)] = (kind, getattr(row, column), row)
    names = {}
    for kind in {kind for kind, _, _ in rows.values()}:
        ids = {master_id for each, master_id, _ in rows.values() if each == kind}
        names.update({(kind, row.id): row.name for row in donor_figures.MASTERS[kind].objects.filter(id__in=ids)})
    return {field: names.get((kind, master_id), field) + (" · %s" % row.location.name if kind == "work" else "")
            for field, (kind, master_id, row) in rows.items()}


def record(monthly_report, lines, month_mode, at):
    """Writes a reading line, all at `at`, for every box whose number in the records is new or has changed.

    `lines` is autofill.month_lines(); `month_mode` is stored on the month's first reading. Returns the fields written."""
    found = {field: str(number) for figure in lines.values() for field, number in figure["records"]["cells"].items()}
    last = last_readings(monthly_report)
    changed = sorted(field for field in set(found) | set(last)
                     if found.get(field, "") != (last[field].after if field in last else ""))
    if not changed:
        return set()
    names = box_names(monthly_report, changed)
    donor_history.save_all([
        donor_history.build(
            monthly_report.project_report, "reading", month=monthly_report, source="records", field=field,
            label=names.get(field) or (last[field].label if field in last else field),
            before=last[field].after if field in last else "", after=found.get(field, ""),
            reason="" if last else month_mode, at=at)
        for field in changed
    ])
    return set(changed)


def day_text(moment):
    return timezone.localtime(moment).strftime("%d %b").lstrip("0")


def value_of(month, name):
    return month[name] if isinstance(month, dict) else getattr(month, name)


def late_by_month(months):
    """{month id: {field: change}} for `months` (each with id, status, project_report_id), in a fixed number of queries.

    A change is a box the records moved after the later of the month's first reading, the last "seen" of that box or of
    the whole month, and the last tick of its line: {"was", "now", "since", "words", "upto"} (upto: the newest reading
    behind it, which Seen sends back). Only boxes the editor shows count."""
    if not donor_figures.enabled():
        return {}
    months = {value_of(month, "id"): month for month in months}
    spans = DonorCardEvent.objects.filter(monthly_report_id__in=list(months), kind="reading").order_by().values(
        "monthly_report_id").annotate(first=Min("at"), last=Max("at"))
    moved = {row["monthly_report_id"]: row["first"] for row in spans if row["last"] > row["first"]}
    if not moved:
        return {}
    readings, modes = {}, {}
    for row in DonorCardEvent.objects.filter(monthly_report_id__in=list(moved), kind="reading").order_by("id").values(
            "id", "monthly_report_id", "field", "before", "after", "at", "reason"):
        modes.setdefault(row["monthly_report_id"], row["reason"])
        if row["at"] > moved[row["monthly_report_id"]]:
            readings.setdefault(row["monthly_report_id"], []).append(row)
    seen = {}
    for month_id, field, number, upto in DonorCardEvent.objects.filter(
            monthly_report_id__in=list(moved), kind="seen").order_by("id").values_list(
            "monthly_report_id", "field", "id", "before"):
        boxes = seen.setdefault(month_id, {})
        boxes[field] = max(boxes.get(field, 0), int(upto) if upto.isdigit() else number)
    ticks = {}
    for month_id, line, checked_at in MonthlyFigure.objects.filter(
            monthly_report_id__in=list(moved), checked_at__isnull=False).values_list(
            "monthly_report_id", "line", "checked_at"):
        ticks.setdefault(month_id, {})[line] = checked_at
    typed = {}
    for month_id, field, source, after in DonorCardEvent.objects.filter(
            monthly_report_id__in=list(moved), kind="number").order_by("monthly_report_id", "field", "-id").distinct(
            "monthly_report_id", "field").values_list("monthly_report_id", "field", "source", "after"):
        if source in donor_figures.BY_PEOPLE and after != EMPTIED:
            typed.setdefault(month_id, set()).add(field)
    on_card = editor_boxes(list(moved), {value_of(months[month], "project_report_id") for month in moved})
    return {month: changes(readings.get(month, []), seen.get(month, {}), ticks.get(month, {}), on_card.get(month, {}),
                           typed.get(month, set()), value_of(months[month], "status") == "completed",
                           modes.get(month) == READ_ONLY)
            for month in moved}


def editor_boxes(month_ids, project_ids):
    """{month id: {field: (line, number)}} for the boxes the editor shows: the project's deliverables, every active work
    parameter (on the card or internal) in the project's slums, and the chosen beneficiary indicators."""
    active = donor_card.active_lists()
    deliverables = {}
    for project_id, deliverable_id in SponsorProjectDeliverable.objects.filter(
            project_report_id__in=project_ids).values_list("project_report_id", "deliverable_id"):
        deliverables.setdefault(project_id, []).append(deliverable_id)
    shown = {project.id: donor_figures.shown_line_ids(project, deliverables.get(project.id, []), active)
             | {"work:%d" % parameter for parameter in active[0]}
             for project in SponsorProjectReportDetails.objects.filter(id__in=project_ids)}
    slums = {}
    for project_id, slum_id in SponsorProjectReportDetails.project_locations.through.objects.filter(
            sponsorprojectreportdetails_id__in=project_ids).values_list("sponsorprojectreportdetails_id", "slum_id"):
        slums.setdefault(project_id, set()).add(slum_id)
    projects_of = dict(SponsorProjectMonthlyReportDetails.objects.filter(id__in=month_ids).values_list(
        "id", "project_report_id"))
    boxes = {}
    for kind, (related, column) in donor_figures.ROWS.items():
        model = SponsorProjectMonthlyReportDetails._meta.get_field(related).related_model
        names = ["id", "monthly_report_id", "value", column] + (["location_id"] if kind == "work" else [])
        for row in model.objects.filter(monthly_report_id__in=month_ids).values(*names):
            project_id = projects_of[row["monthly_report_id"]]
            line = "%s:%d" % (kind, row[column])
            if line not in shown.get(project_id, ()) or (
                    kind == "work" and row["location_id"] not in slums.get(project_id, ())):
                continue
            boxes.setdefault(row["monthly_report_id"], {})["%s:%d" % (kind, row["id"])] = (line, row["value"])
    return boxes


def changes(readings, seen, ticks, on_card, typed, finished, read_only):
    """The marked boxes of one month, from its readings after the first one; see late_by_month."""
    by_box = {}
    for reading in readings:
        by_box.setdefault(reading["field"], []).append(reading)
    follows = not finished and not read_only
    found = {}
    for field, rows in by_box.items():
        if field not in on_card:
            continue
        line, card = on_card[field]
        upto = max(seen.get(field, 0), seen.get("", 0))
        ticked = ticks.get(line)
        unseen = [row for row in rows if row["id"] > upto and (ticked is None or row["at"] > ticked)]
        if not unseen or unseen[-1]["after"] == "":
            continue
        now = int(unseen[-1]["after"])
        was = int(unseen[0]["before"]) if unseen[0]["before"] != "" else None
        if was == now:
            continue  # the records went back to what they said when last seen
        since = day_text(unseen[0]["at"])
        change = {"since": since, "upto": unseen[-1]["id"], "now": now}
        if card != now:
            change.update(was=card, words=(
                "Records now say %d; the card was finished with %d" % (now, card) if finished
                else "Records now say %d (card has %d), since %s" % (now, card, since)))
        elif follows and field not in typed:
            change.update(was=was, words=("Changed from %d to %d on %s" % (was, now, since) if was is not None
                                          else "Filled with %d on %s" % (now, since)))
        else:
            continue
        found[field] = change
    return found


@once
def late_changes(monthly_report):
    """{field: change} for one month; see late_by_month."""
    return late_by_month([monthly_report]).get(monthly_report.id, {})


def to_see(monthly_report):
    return len(late_changes(monthly_report))


def mark_seen(monthly_report, user, field="", upto=None):
    """The data team has seen the changes of one box, or of the whole month, up to reading `upto` (what their page
    showed; a reading that came later stays marked). The month itself is left as it is."""
    if not donor_figures.can_check(user):
        raise donor_figures.NotChecked(donor_figures.NOT_A_CHECKER)
    reading = last_readings(monthly_report).get(field) if field else None
    label = "All changes" if not field else (reading.label if reading is not None else field)
    donor_history.log_month(monthly_report, "seen", user, source="editor", field=field, label=label,
                            before=str(upto) if isinstance(upto, int) and upto > 0 else "", after="Seen")


def as_number(text):
    return int(text) if text != "" else None


def readings(monthly_report, most=READINGS_SHOWN):
    """(the newest `most` readings, whether there are older ones) for the "From the records" panel.

    A reading: {"when", "first", "changed", "rows": [{"name", "before", "after", "typed"}]}; `typed` is the number on
    the card when a person typed it, else None."""
    if not donor_figures.enabled():
        return [], False
    most = max(1, min(most, donor_history.MOST_ROWS))
    times = list(lines_of(monthly_report).values_list("at", flat=True).distinct().order_by("-at")[:most + 1])
    if not times:
        return [], False
    first_at = lines_of(monthly_report).order_by("id").values_list("at", flat=True).first()
    on_card = {field: number for boxes in donor_figures.fields_of(monthly_report).values()
               for field, number in boxes.items()}
    last_events = donor_history.last_number_events(monthly_report)
    grouped = {}
    for line in lines_of(monthly_report).filter(at__in=times[:most]).order_by("label", "id"):
        grouped.setdefault(line.at, []).append({
            "name": line.label, "before": as_number(line.before), "after": as_number(line.after),
            "typed": on_card.get(line.field) if donor_figures.is_typed(line.field, last_events) else None,
        })
    return [
        {"when": donor_history.when(moment), "first": moment == first_at, "changed": len(grouped[moment]),
         "rows": grouped[moment]}
        for moment in times[:most]
    ], len(times) > most
