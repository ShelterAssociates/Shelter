"""AVNI forms as mastersheet sections the team picks, like the old page's section buttons.

Each form a slum has visits on (an encounter type, a programme visit or a programme enrolment) can be added to
the grid as its own section: how many visits the house has, the last one, and the answers of its newest visit,
one column per question. New forms appear by themselves once AVNI data for them is synced into the survey tables.
"""

import hashlib
from collections import Counter, OrderedDict

from mastersheet.sheet import visits

KINDS = ("enrolment", "encounter", "program_encounter")
MAX_QUESTIONS = 80
MAX_FORMS = 6


def form_key(subject_type, program, encounter_type, kind):
    text = "|".join((subject_type or "", program or "", encounter_type or "", kind or ""))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def form_name(subject_type, program, encounter_type, kind):
    if kind == "enrolment":
        name = (program or "Programme") + " enrolment"
    else:
        name = encounter_type or program or subject_type or "Form"
    if subject_type and subject_type not in visits.HOUSEHOLD_TYPES:
        name += " ({})".format(subject_type)
    return name


def catalog(slum_id):
    """[{key, name, subject_type, program, encounter_type, kind, visits, houses}] of the slum's forms, busiest
    first."""
    rows = visits.live(slum_id, kind__in=KINDS)
    counts = Counter()
    houses = {}
    for row in rows:
        if not row["house"] or row["cancel_datetime"] is not None:
            continue
        ident = (row["subject_type"], row["program"], row["encounter_type"], row["kind"])
        counts[ident] += 1
        houses.setdefault(ident, set()).add(row["house"])
    found = []
    for ident, count in counts.items():
        found.append({
            "key": form_key(*ident),
            "name": form_name(*ident),
            "subject_type": ident[0], "program": ident[1], "encounter_type": ident[2], "kind": ident[3],
            "visits": count,
            "houses": len(houses[ident]),
        })
    found.sort(key=lambda item: (-item["houses"], item["name"]))
    return found


def question_key(question):
    """A column's key from its question, so an answer stays under its heading when newer visits change the order."""
    return hashlib.sha1(question.encode("utf-8")).hexdigest()[:10]


def for_household(form):
    """Filled on the household itself; a form filled on a family member names members (MHM and the like)."""
    return form["subject_type"] in visits.HOUSEHOLD_TYPES


def is_media(value):
    return isinstance(value, str) and value.startswith("http")


def shown(values):
    """One cell: values joined, photos counted (their links are opened from the household drawer)."""
    photos = [value for value in values if is_media(value)]
    rest = [value.isoformat() if hasattr(value, "isoformat") else value for value in values if not is_media(value)]
    text = ", ".join(str(value) for value in rest if value not in (None, ""))
    if photos:
        text = (text + "; " if text else "") + "{} photo{}".format(len(photos), "" if len(photos) == 1 else "s")
    return text


def section(slum_id, form):
    """The grid section of one catalog entry: {"group": {...}, "values": {house: {column key: value}}}."""
    filters = {"kind": form["kind"], "subject_type": form["subject_type"], "program": form["program"]}
    if form["kind"] != "enrolment":
        filters["encounter_type"] = form["encounter_type"]
    rows = [row for row in visits.live(slum_id, **filters) if row["house"] and row["cancel_datetime"] is None]
    if form["kind"] != "enrolment":
        rows = visits.done(rows)
    by_house = visits.by_house(rows)
    newest = {}
    for house, items in by_house.items():
        dated = [item for item in items if item["record_datetime"]]
        newest[house] = max(dated, key=lambda item: item["record_datetime"]) if dated else items[-1]
    answers = visits.answers([row["id"] for row in newest.values()])

    seen = Counter()
    order = OrderedDict()
    for row in sorted(newest.values(), key=lambda item: item["id"]):
        for question in answers[row["id"]]:
            seen[question] += 1
            order.setdefault(question, len(order))
    questions = sorted(order, key=lambda q: order[q])
    if len(questions) > MAX_QUESTIONS:
        kept = {q for q, _ in seen.most_common(MAX_QUESTIONS)}
        questions = [q for q in questions if q in kept]

    prefix = "form:" + form["key"] + ":"
    member_form = form["subject_type"] not in visits.HOUSEHOLD_TYPES
    columns = [{"data": prefix + "visits", "title": "Visits" if form["kind"] != "enrolment" else "Enrolments",
                "kind": "number"},
               {"data": prefix + "last", "title": "Last visit" if form["kind"] != "enrolment" else "Last enrolment",
                "kind": "date"}]
    if member_form:
        columns.append({"data": prefix + "people", "title": "Members with this form", "kind": "number"})
    columns += [{"data": prefix + question_key(question), "title": question, "kind": ""} for question in questions]

    values = {}
    for house, items in by_house.items():
        last = newest[house]
        found = answers[last["id"]]
        cells = {prefix + "visits": len(items)}
        when = visits.visit_day(last["record_datetime"])
        if when:
            cells[prefix + "last"] = when.isoformat()
        if member_form:
            cells[prefix + "people"] = len({item["subject_external_id"] for item in items})
        for question in questions:
            text = shown(found.get(question, []))
            if text:
                cells[prefix + question_key(question)] = text
        values[house] = cells
    return {"group": {"key": "form:" + form["key"], "title": form["name"], "columns": columns, "form": True},
            "values": values}
