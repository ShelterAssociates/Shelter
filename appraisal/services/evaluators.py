"""Who evaluates whom in a round where everybody is counted together: the rules, the saving, and the same table in Excel.

Nobody sees or sets who evaluates themselves, also not in the office. `own` is always the viewer's entry on the staff
list (access.own_entry); nothing here returns a name or a number of that row."""

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher

import openpyxl
from django.core.exceptions import ValidationError
from django.db import transaction

from appraisal import constants as c
from appraisal.models import Evaluator, Person, Question, Round
from appraisal.services import excel, people
from appraisal.services.answers import Refused
from appraisal.services.audit import note
from appraisal.services.excel import SheetProblem
from utils.uploads import file_extension, validate_spreadsheet

NOT_YOUR_ROW = "This is you. Somebody else of the office has to set who evaluates you."
SHEET = "Who evaluates whom"
NAME, SELF, SUPERVISOR, COLLEAGUE = "Name", "Self rating", "Supervisor rating", "Colleague {}"
SUPERVISOR_HEADING, COLLEAGUE_HEADING = re.compile(r"^supervi"), re.compile(r"^col+[ea]+gu?e")
MOST_LINES, MOST_COLUMNS, MOST_UNKNOWN = 5000, 40, 60
NEW = "new"
LONGEST_NAME = Person._meta.get_field("name").max_length


# ---------------------------------------------------------------- the table

def key_of(name):
    """The same for two spellings that differ only in capitals and spaces."""
    return " ".join(unicodedata.normalize("NFKC", name).replace("\u200b", "").replace("\ufeff", "").split()).casefold()


def is_own(person, own):
    return bool(own and person and person.pk == own.pk)


def being_prepared(round):
    if not round.together:
        raise Refused("In this evaluation the seniors check step by step, so nobody is named here.")
    if round.started_at:
        raise Refused("This evaluation has started. Change who evaluates somebody on that person's form.")


def givers_of(round):
    """{person id: ([supervisors], [colleagues])}"""
    found = defaultdict(lambda: ([], []))
    for row in round.evaluators.select_related("giver"):
        found[row.person_id][0 if row.role == c.HIGHER else 1].append(row.giver)
    return found


def table(round, own=None):
    """A row for everybody who is evaluated. The viewer's own row says only that it is theirs."""
    givers, rows = givers_of(round), []
    for person in Person.objects.filter(pk__in=list(givers)).select_related("team"):
        supervisors, colleagues = ([], []) if is_own(person, own) else givers[person.pk]
        rows.append({"person": person, "supervisors": supervisors, "colleagues": colleagues, "is_mine": is_own(person, own),
                     "few": not is_own(person, own) and sum(one.is_active for one in supervisors + colleagues) < round.least})
    return rows


def problem_of(person, supervisor, colleagues, own=None):
    """Why this row cannot be used, in words, or "". People not on the staff list yet come as unsaved Person."""
    givers = ([supervisor] if supervisor else []) + list(colleagues)
    keys = [one.pk or key_of(one.name) for one in givers]
    if is_own(person, own):
        return NOT_YOUR_ROW
    if not givers:
        return "Nobody evaluates {} yet. Name at least one person.".format(person.name)
    left = [one.name for one in [person] + givers if not one.is_active]
    if left:
        return "{} does not work here now.".format(left[0])
    if (person.pk or key_of(person.name)) in keys:
        return "{} gives the own answers anyway, and cannot be supervisor or colleague too.".format(person.name)
    twice = next((one.name for one, key in zip(givers, keys) if keys.count(key) > 1), "")
    if twice:
        return "{} is there twice.".format(twice)
    if len(givers) > c.MOST_EVALUATORS:
        return "At most {} people can evaluate one person.".format(c.MOST_EVALUATORS)
    return ""


def hold(round_id):
    round = Round.objects.select_for_update().get(pk=round_id)
    being_prepared(round)
    return round


def write(who, round, person, supervisor, colleagues):
    wanted = ([(supervisor, c.HIGHER)] if supervisor else []) + [(one, c.SAME) for one in colleagues]
    rows = round.evaluators.filter(person=person)
    if [(row.giver_id, row.role) for row in rows] == [(one.pk, role) for one, role in wanted]:
        return
    rows.delete()
    Evaluator.objects.bulk_create([Evaluator(round=round, person=person, giver=one, role=role, order=order) for order, (one, role) in enumerate(wanted, 1)])
    # Without the round itself: a round that has not started can still be removed, and history cannot.
    note(who, "evaluators set", person=person, name=str(round))


@transaction.atomic
def put(who, round_id, person, supervisor, colleagues, own=None):
    """Sets one person's row."""
    round, problem = hold(round_id), problem_of(person, supervisor, colleagues, own)
    if problem:
        raise Refused(problem)
    write(who, round, person, supervisor, colleagues)


@transaction.atomic
def remove(who, round_id, person, own=None):
    round = hold(round_id)
    if is_own(person, own):
        raise Refused(NOT_YOUR_ROW)
    if not round.evaluators.filter(person=person).exists():
        raise Refused("{} is not in this table.".format(person.name))
    round.evaluators.filter(person=person).delete()
    note(who, "evaluators removed", person=person, name=str(round))


# ---------------------------------------------------------------- Excel: reading

def cell_name(text):
    """A cell as a name; a dash or a dot stands for an empty one."""
    return " ".join(text.split()) if any(sign.isalnum() for sign in text) else ""


def headed(lines):
    """(place of the heading line, its headings). The owner's tables often have an empty line or a title first."""
    for place, line in enumerate(lines[:10]):
        heads = [excel.plain(cell) for cell in line]
        if "name" in heads and any(SUPERVISOR_HEADING.match(one) or COLLEAGUE_HEADING.match(one) for one in heads):
            return place, heads
    raise SheetProblem('The sheet needs the headings "{}", "{}" and "{}".'.format(NAME, SUPERVISOR, COLLEAGUE.format(1)))


def read(upload):
    """([{"row", "name", "self", "supervisor", "colleagues"}] as text, [headings that are not used])."""
    try:
        validate_spreadsheet(upload)
    except ValidationError as problem:
        raise SheetProblem(problem.messages[0])
    if file_extension(upload.name) != "xlsx":
        raise SheetProblem("Save the file as .xlsx and upload that.")
    try:
        book = openpyxl.load_workbook(upload, read_only=True, data_only=True)
        sheet = book[SHEET] if SHEET in book.sheetnames else book.worksheets[0]
        lines = [[excel.cell_text(cell) for cell in line] for line in sheet.iter_rows(max_row=MOST_LINES, max_col=MOST_COLUMNS, values_only=True)]
    except Exception:  # noqa: BLE001 - whatever is wrong inside, the office can only make a new file
        raise SheetProblem("This file could not be read. Download the template and copy your rows into it.")
    top, heads = headed(lines)
    colleagues = [place for place, head in enumerate(heads) if COLLEAGUE_HEADING.match(head)]
    # A name further right without a heading is one more colleague, not something to lose silently.
    colleagues = [place for place in range(MOST_COLUMNS) if place in colleagues or colleagues and place > colleagues[0] and not "".join(heads[place:place + 1])]
    single = {"name": heads.index("name"), "self": next((place for place, head in enumerate(heads) if head.startswith("self")), None),
              "supervisor": next((place for place, head in enumerate(heads) if SUPERVISOR_HEADING.match(head)), None)}
    rows = []
    for number, line in enumerate(lines[top + 1:], top + 2):
        found = {name: cell_name(line[place]) if place is not None and place < len(line) else "" for name, place in single.items()}
        found["colleagues"] = [cell_name(line[place]) for place in colleagues if place < len(line) and cell_name(line[place])]
        if any(found.values()):
            rows.append(dict(found, row=number))
    if not rows:
        raise SheetProblem("The sheet has no rows under its headings.")
    if len(rows) > excel.MAX_ROWS:
        raise SheetProblem("At most {} rows at a time.".format(excel.MAX_ROWS))
    used = set(colleagues) | set(single.values())
    return rows, [lines[top][place] for place, head in enumerate(heads) if head and place not in used and holds_words(lines[top + 1:], place)]


def holds_words(lines, place):
    return any(sign.isalpha() for line in lines for sign in "".join(line[place:place + 1]))


def not_a_name(text):
    if len(text) > LONGEST_NAME:
        return "A name can have at most {} letters.".format(LONGEST_NAME)
    if any(sign in text for sign in ",;/|"):
        return "Write one name in each cell, not \"{}\".".format(text)
    if text[0] in "=+-@#" or any(sign in text for sign in "<>=") or not any(sign.isalpha() for sign in text):
        return "\"{}\" is not a name.".format(text)
    return ""


# ---------------------------------------------------------------- Excel: who is meant

def alike(one, other):
    """From 0 to 1, without working out what cannot be near."""
    match = SequenceMatcher(None, one, other)
    return match.ratio() if min(match.real_quick_ratio(), match.quick_ratio()) >= 0.75 else 0


class Staff:
    """Finds the person behind a typed name. choices: {key: person id or NEW}, what the office said about unclear names."""

    def __init__(self, choices):
        self.choices, self.by_name, self.fresh, self.unclear = choices, defaultdict(list), {}, {}
        for person in Person.objects.select_related("team", "level"):
            self.by_name[key_of(person.name)].append(person)
        self.working = {key: [one for one in found if one.is_active] for key, found in self.by_name.items()}

    def near(self, key):
        """Up to four people with a close spelling, or whose name holds every word that was typed."""
        found = []
        for other, working in self.working.items():
            words = all(max((alike(word, part) for part in other.split()), default=0) >= 0.8 for word in key.split())
            value = max(alike(key, other), 0.8 if words else 0)
            found += [(-value, person.name, person.pk, person) for person in working if value >= 0.75]
        return [person for *_, person in sorted(found)[:4]]

    def find(self, text, row):
        """A Person. For a name nobody settled yet it is an unsaved one, and the name is kept in `unclear`."""
        key = key_of(text)
        here = self.working.get(key, [])
        if len(here) == 1:
            return here[0]
        if not here and self.by_name.get(key):
            return self.by_name[key][0]  # does not work here now, which problem_of says
        if key not in self.unclear:
            if len(self.unclear) >= MOST_UNKNOWN:
                raise SheetProblem("More than {} names are not on the staff list. Put the staff on the page People first.".format(MOST_UNKNOWN))
            self.unclear[key] = {"key": key, "typed": text, "offers": here or self.near(key), "can_add": not here, "rows": [], "picked": ""}
            self.fresh[key] = Person(name=text)
        name = self.unclear[key]
        if row not in name["rows"]:
            name["rows"].append(row)
        picked = self.choices.get(key, "")
        person = next((one for one in name["offers"] if str(one.pk) == picked), self.fresh[key] if picked == NEW and name["can_add"] else None)
        name["picked"] = picked if person else ""
        return person or self.fresh[key]


def entry_of(row, staff, now, taken, own):
    """What one row of the sheet would do. Whose row it is comes first: of the viewer's own row nothing else is looked at."""
    entry = {"row": row["row"], "name": row["name"], "supervisor": row["supervisor"], "colleagues": row["colleagues"], "problem": "", "is_mine": False, "action": "", "before": ""}
    cells = [text for text in [row["name"], row["supervisor"]] + row["colleagues"] if text]
    entry["problem"] = next((not_a_name(text) for text in cells if key_of(text) not in staff.by_name and not_a_name(text)), "") if row["name"] else "The name is missing."
    if entry["problem"]:
        return entry
    person = staff.find(row["name"], row["row"])
    if is_own(person, own):
        return dict(entry, name=person.name, problem=NOT_YOUR_ROW, is_mine=True, supervisor="", colleagues=[])
    key = person.pk or key_of(person.name)
    if key in taken:
        return dict(entry, problem="This is the same person as row {}.".format(taken[key]))
    taken[key] = row["row"]
    if row["self"] and key_of(row["self"]) not in (key_of(row["name"]), key_of(person.name)):
        return dict(entry, problem="Self rating must be {} or empty.".format(row["name"]))
    supervisor = staff.find(row["supervisor"], row["row"]) if row["supervisor"] else None
    colleagues = [staff.find(text, row["row"]) for text in row["colleagues"]]
    entry.update(full=(person, supervisor, colleagues), name=person.name, supervisor=supervisor.name if supervisor else "", colleagues=[one.name for one in colleagues])
    entry["problem"] = problem_of(person, supervisor, colleagues, own)
    if not entry["problem"]:
        had = now.get(person.pk, ([], []))
        same = [[one.pk for one in side] for side in had] == [[supervisor.pk] if supervisor else [], [one.pk for one in colleagues]]
        entry["action"] = "same" if same else "change" if any(had) else "add"
        entry["before"] = ", ".join(one.name for side in had for one in side) if entry["action"] == "change" else ""
    return entry


def check(round, rows, own=None, choices=None):
    """(one entry per row, [names that are unclear]). Nothing is saved."""
    staff, now, taken = Staff(choices or {}), dict(givers_of(round)), {}
    plan = [entry_of(row, staff, now, taken, own) for row in rows]
    return plan, list(staff.unclear.values())


def stopped(plan):
    return [entry for entry in plan if entry["problem"] and not entry["is_mine"]]


@transaction.atomic
def save(who, round_id, rows, choices, own=None):
    """All rows but the viewer's own, or none. Returns (people set, names added to the staff list)."""
    round = hold(round_id)
    plan, names = check(round, rows, own, choices)
    if any(not name["picked"] for name in names):
        raise SheetProblem("Say who is meant by each name below.")
    if stopped(plan):
        raise SheetProblem("Nothing is saved yet. Some rows have something to put right.")
    added = {}
    for entry in plan:
        if entry["is_mine"]:
            continue
        person, supervisor, colleagues = entry["full"]
        for one in [person] + ([supervisor] if supervisor else []) + colleagues:
            if one.pk is None:
                added[one.name] = people.save(who, one, [], [])
        write(who, round, person, supervisor, colleagues)
    return sum(entry["action"] in ("add", "change") for entry in plan), len(added)


# ---------------------------------------------------------------- Excel: the template

READ_ME = [
    "One row is one person who is evaluated. Self rating is that person, or empty. Supervisor rating can be empty.",
    "Add as many columns Colleague 4, Colleague 5 and so on as you need. Empty cells are fine. At most {} people evaluate one person.".format(c.MOST_EVALUATORS),
    "Write names as on the staff list. Capitals and extra spaces do not matter. Names that are not on the list are shown to you before anything is saved.",
    "An upload changes only the people who are in the file. Somebody who is not in it stays as before.",
    "Your own row is never in this file. Somebody else of the office has to set who evaluates you.",
    "This file says who evaluates whom. Keep it only as long as you need it and do not mail it around.",
]


def template(round, own=None):
    """The table as it is now, without the viewer's own row."""
    rows = [row for row in table(round, own) if not row["is_mine"]]
    most = max([3] + [len(row["colleagues"]) for row in rows])
    book = openpyxl.Workbook()
    sheet, notes = book.active, book.create_sheet("Read me")
    sheet.title = SHEET
    sheet.append([NAME, SELF, SUPERVISOR] + [COLLEAGUE.format(number) for number in range(1, most + 1)])
    for row in rows:
        name = row["person"].name
        sheet.append([name, name, ", ".join(one.name for one in row["supervisors"])] + [one.name for one in row["colleagues"]])
    for text in READ_ME:
        notes.append([text])
    for line in sheet.iter_rows():
        for cell in line:
            if cell.data_type == "f":
                cell.data_type = "s"
    excel.head_row(sheet, width=24)
    sheet.freeze_panes = "B2"
    notes.column_dimensions["A"].width = 130
    return excel.saved(book)


# ---------------------------------------------------------------- Marathi

def asked_here():
    """Questions in use, without those only for seniors: nobody checks in these rounds, so nobody reads them."""
    return Question.objects.filter(is_active=True, part__is_active=True).exclude(asked=c.CHECKERS_ONLY).select_related("part")


def untranslated():
    """Questions of these rounds without Marathi words; each stops the start."""
    found = []
    for question in asked_here():
        missing = [] if question.title_mr.strip() else ["no Marathi text"]
        if question.text_en.strip() and not question.text_mr.strip():
            missing.append("no Marathi explanation")
        answers = [str(option.get("en") or option["code"]) for option in question.options or [] if not str(option.get("mr") or "").strip()]
        if question.kind in c.PICK_KINDS and answers:
            missing.append("no Marathi words for the answers {}".format(", ".join(answers)))
        if missing:
            found.append({"question": question, "text": "has " + " and ".join(missing), "stops": True})
    return found


def english_topics():
    """Topics without Marathi words. They stop nothing: the English one shows instead."""
    return sorted({question.topic_en for question in asked_here() if question.topic_en.strip() and not question.topic_mr.strip()})
