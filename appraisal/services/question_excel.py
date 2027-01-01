"""Questions from Excel: the template, the check before saving, and the saving.

One row is one question, found again by its code: a known code is changed, a new one is added. Nothing is removed by an
upload, and what has no column in the file stays as it is. Conditions are written like "13 = yes" or "5 >= 3; 7 < 2" (";" means all of them, "|" any one of them).
"""

import re

import openpyxl
from django.core.exceptions import ValidationError
from django.db import transaction
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from appraisal import constants as c
from appraisal.models import Part, Question, Rule
from appraisal.services import excel, questions, rules
from appraisal.services.excel import Wrong

SHEET = "Questions"
COLUMNS = [
    ("code", "Code"), ("part", "Part"), ("topic_en", "Topic (English)"), ("topic_mr", "Topic (Marathi)"),
    ("title_en", "Question (English)"), ("title_mr", "Question (Marathi)"), ("text_en", "Explanation (English)"),
    ("text_mr", "Explanation (Marathi)"), ("kind", "Type"), ("options", "Answers"), ("asked", "Who answers"), ("required", "Required"),
    ("allow_na", "Does not apply"), ("max_chars", "Most characters"), ("min_value", "Lowest number"), ("max_value", "Highest number"),
    ("scored", "Counts"), ("max_mark", "Most marks"), ("show", "Show only if"), ("to_settle", "Open point"),
    ("topic_hi", "Topic (Hindi)"), ("title_hi", "Question (Hindi)"), ("text_hi", "Explanation (Hindi)"),
]
NEEDED = ("code", "part", "title_en", "kind")
TEXTS = ("topic_en", "topic_mr", "topic_hi", "title_en", "title_mr", "title_hi", "text_en", "text_mr", "text_hi", "to_settle")
ANSWER = re.compile(r"^\s*([^=]+?)\s*=\s*(.*?)\s*=\s*([^=]+?)\s*$")
KIND_WORDS = {
    c.SCALE: ("4 point scale", "scale"), c.YES_NO: ("yes/no", "yes no", "yes / no"), c.CHOICE: ("choice", "one of several"),
    c.NUMBER: ("number",), c.DATE: ("date",), c.TEXT: ("text", "free text"),
}
# "both" means what it meant in files from before the 360 feedback: no colleagues.
ASKED_WORDS = {
    c.EVERYBODY: ("everybody", "all"), c.BOTH: ("both", ""), c.PERSON_ONLY: ("person", "self"), c.CHECKERS_ONLY: ("seniors", "senior"),
    c.COLLEAGUES: ("colleagues", "colleague"),
}
SIGNS = (("has answer", "answered"), (">=", "gte"), ("<=", "lte"), ("!=", "ne"), ("<>", "ne"), (">", "gt"), ("<", "lt"), ("=", "eq"))
SIGN_OF = {"gte": ">=", "lte": "<=", "ne": "!=", "gt": ">", "lt": "<", "eq": "="}


def word_key(words, text):
    text = " ".join(text.lower().split())
    return next((key for key, names in words.items() if text in names), None)


def options_of(kind, text):
    """Answers like "1 = Rarely / क्वचितच = 1; 2 = Sometimes / कधीकधी = 2": code = English / Marathi = marks. Hindi can follow after one more /."""
    if not text:
        return [dict(option) for option in c.DEFAULT_OPTIONS[kind]]
    found = []
    for piece in re.split(r"[;\n]+", text):
        if not piece.strip():
            continue
        parts = ANSWER.match(piece)
        if parts is None:
            raise Wrong('Write each answer as "code = English / Marathi / Hindi = marks" (Hindi only if you have it), with ; between them.')
        code, words, marks = parts.groups()
        english, marathi, hindi, *more = words.split(" / ") + ["", ""]
        if any(more):
            raise Wrong("Answer {} has more than three languages.".format(code))
        found.append(questions.option_of(code, english, marathi, marks, hindi))
    return questions.checked_options(found)


def options_text(question):
    return "; ".join("{} = {}{} = {:g}".format(one["code"], one["en"], "".join(" / " + one.get(name, "") for name in ("mr", "hi")[:2 if one.get("hi") else 1 if one.get("mr") else 0]), one["points"])
                     for one in question.options) if question.kind in c.PICK_KINDS else ""


def conditions_of(text):
    """(match, [(source code, test, value)])."""
    if not text:
        return c.MATCH_ALL, []
    if ";" in text and "|" in text:
        raise Wrong('Use ";" (all) or "|" (any one) between conditions, not both.')
    found = []
    for piece in re.split(r"[;|\n]+", text):
        piece = piece.strip()
        if not piece:
            continue
        for sign, test in SIGNS:
            if sign in piece.lower():
                place = piece.lower().index(sign)
                found.append((piece[:place].strip(), test, piece[place + len(sign):].strip()))
                break
        else:
            raise Wrong('Write a condition like "13 = yes" or "5 >= 3".')
    return (c.MATCH_ANY if "|" in text else c.MATCH_ALL), found


def conditions_text(question):
    joint = " | " if question.show_match == c.MATCH_ANY else "; "
    return joint.join("{} has answer".format(rule.source.code) if rule.test == "answered" else
                      "{} {} {}".format(rule.source.code, SIGN_OF[rule.test], rule.value) for rule in question.rules.all())


def number_of(text, name, whole=False):
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        raise Wrong("{} is not a number.".format(name))
    if abs(value) > 9999999999 or (whole and (value != int(value) or value < 1)):
        raise Wrong("{} cannot be {}.".format(name, text))
    return int(value) if whole else value


def flag(row, key, name, default):
    found = excel.yes(row[key], default)
    if found is None:
        raise Wrong("{}: write yes or no.".format(name))
    return found


def limits(row):
    for key, name, most in (("topic_en", "Topic", 160), ("topic_mr", "Topic in Marathi", 240), ("title_en", "Question", 240), ("title_mr", "Question in Marathi", 360),
                            ("part", "Part", 120), ("to_settle", "Open point", 300), ("text_en", "Explanation", 4000), ("text_mr", "Explanation in Marathi", 4000),
                            ("topic_hi", "Topic in Hindi", 240), ("title_hi", "Question in Hindi", 360), ("text_hi", "Explanation in Hindi", 4000)):
        if len(row[key]) > most:
            raise Wrong("{} is longer than {} characters.".format(name, most))


def fields(row):
    """The Question fields of one sheet row, checked one by one."""
    if not questions.CODE.match(row["code"]):
        raise Wrong(questions.CODE_WORDS)
    if not row["part"] or not row["title_en"]:
        raise Wrong("Part and Question (English) are needed.")
    limits(row)
    kind = word_key(KIND_WORDS, row["kind"])
    if kind is None:
        raise Wrong("Type must be one of: {}.".format(", ".join(words[0] for words in KIND_WORDS.values())))
    asked = word_key(ASKED_WORDS, row["asked"])
    if asked is None:
        raise Wrong("Who answers must be one of: {}.".format(", ".join(words[0] for words in ASKED_WORDS.values())))
    found = {name: row[name] for name in TEXTS}
    found.update({
        "kind": kind, "asked": asked, "options": options_of(kind, row["options"]) if kind in c.PICK_KINDS else [],
        "required": flag(row, "required", "Required", True), "allow_na": flag(row, "allow_na", "Does not apply", False),
        "scored": flag(row, "scored", "Counts", kind in c.PICK_KINDS),
        "max_chars": number_of(row["max_chars"], "Most characters", whole=True) or c.DEFAULT_TEXT_LENGTH,
        "min_value": number_of(row["min_value"], "Lowest number"), "max_value": number_of(row["max_value"], "Highest number"),
        "max_mark": number_of(row["max_mark"], "Most marks") or 0,
    })
    if not 0 <= found["max_mark"] <= 999:
        raise Wrong("Most marks must be from 0 to 999.")
    trouble = questions.problems_of(Question(**dict(found, code=row["code"])))
    if trouble:
        raise Wrong("This question {}.".format("; ".join(trouble)))
    return found


def filled_up(rows):
    """The rows with every column: one that is not in the file holds what the question has now, or nothing for a new one."""
    known = {question.code: question for question in Question.objects.select_related("part").prefetch_related("rules__source")}
    names = [key for key, _ in COLUMNS]
    found = []
    for row in rows:
        now = in_words(known[row["code"]]) if row["code"] in known else {name: "" for name in names}
        if row.get("kind", now["kind"]) != now["kind"]:
            now["options"] = ""  # the answers of another type do not fit
        found.append(dict(now, **row))
    return found, known


def in_words(question):
    return {key: excel.cell_text(value) for key, value in row_values(question).items()}


def check(rows):
    """One entry per row: {"row", "code", "title", "part", "action", "changes" or "problem"}. Nothing is saved."""
    rows, known = filled_up(rows)
    parts = {part.name.lower() for part in Part.objects.all()}
    seen, plan = set(), []
    for row in rows:
        entry = {"row": row["row"], "code": row["code"], "title": row["title_en"], "part": row["part"], "problem": "", "changes": [],
                 "new_part": row["part"].lower() not in parts}
        try:
            entry["fields"] = fields(row)
            entry["match"], entry["rules"] = conditions_of(row["show"])
            if row["code"] in seen:
                raise Wrong("This code is in the sheet twice.")
            entry["action"] = "change" if row["code"] in known else "add"
        except (Wrong, ValidationError) as wrong:
            entry["problem"] = " ".join(wrong.messages) if isinstance(wrong, ValidationError) else str(wrong)
        seen.add(row["code"])
        plan.append(entry)
    if not any(entry["problem"] for entry in plan):
        before = {code: in_words(question) for code, question in known.items()}
        excel.tried(lambda: (store(plan), note_changes(plan, before)))
    return plan


def note_changes(plan, before):
    """What each known question had and has, in the words of the sheet."""
    headings = dict(COLUMNS)
    for question in Question.objects.filter(code__in=list(before)).select_related("part").prefetch_related("rules__source"):
        entry = next((entry for entry in plan if entry["code"] == question.code), None)
        if entry and not entry["problem"]:
            now = in_words(question)
            entry["changes"] = excel.changes({headings[key]: text for key, text in before[question.code].items()},
                                             {headings[key]: now[key] for key in headings})
            entry["action"] = "change" if entry["changes"] else "same"


def put_in_order(made):
    """A part that is whole in the file takes the order of the file. Otherwise the questions there are keep their places
    and new ones come after them."""
    for part_id in {question.part_id for question in made}:
        sheet = [question.pk for question in made if question.part_id == part_id]
        now = list(Question.objects.filter(part_id=part_id).order_by("order", "id").values_list("pk", flat=True))
        for place, pk in enumerate(sheet if set(sheet) == set(now) else now, 1):
            Question.objects.filter(pk=pk).update(order=place)


def answer_code(source, text):
    """An answer may be written by its code or else by its English words, in any capitals."""
    if source is None:
        return text
    if source.kind not in c.PICK_KINDS:
        return rules.tidy(source, text)
    for name in ("code", "en"):
        for option in source.options:
            if option[name].lower() == text.lower():
                return option["code"]
    return text


def store(plan):
    """Writes every row, then its conditions; a condition that cannot work is noted on its entry."""
    parts = {part.name.lower(): part for part in Part.objects.all()}
    last = Part.objects.order_by("-order").values_list("order", flat=True).first() or 0
    made = []
    for entry in plan:
        part = parts.get(entry["part"].lower())
        if part is None:
            last += 1
            part = parts[entry["part"].lower()] = Part.objects.create(name=entry["part"], order=last)
        question = Question.objects.filter(code=entry["code"]).first() or Question(code=entry["code"])
        if question.part_id != part.id:
            question.order = 999
        question.part, question.show_match, question.is_active = part, entry["match"], True
        for name, value in entry["fields"].items():
            setattr(question, name, value)
        question.save()
        made.append(question)
    put_in_order(made)
    order = questions.order_of_all()
    by_code = {question.code: question for question in Question.objects.all()}
    for entry in plan:
        question = by_code[entry["code"]]
        question.rules.all().delete()
        for code, test, value in entry["rules"]:
            source = by_code.get(code)
            value = answer_code(source, value)
            trouble = "There is no question {} for the condition.".format(code) if source is None else rules.problem(order, question, source, test, value)
            if trouble:
                entry["problem"] = trouble
                break
            Rule.objects.create(question=question, source=source, test=test, value=value)
    for rule in Rule.objects.select_related("question", "source").exclude(question__code__in=[question.code for question in made]):
        if rules.problem(order, rule.question, rule.source, rule.test, rule.value):
            target = next((entry for entry in plan if entry["code"] == rule.source.code), plan[0])
            target["problem"] = target["problem"] or "Question {} depends on this one and would no longer work.".format(rule.question.code)


@transaction.atomic
def save(rows):
    """Checks again and saves all rows, or none. (added, changed)."""
    plan = check(rows)
    if any(entry["problem"] for entry in plan):
        raise excel.SheetProblem("Something changed since the check. Look at the list again.")
    store(plan)
    return excel.counted(plan)


# ---------------------------------------------------------------- the template

READ_ME = [
    ("How to use this file", ""),
    ("", "One row is one question. Keep the headings. Upload it under Questions, Upload Excel: you see every row checked before anything is saved."),
    ("Code", "A short name that never changes, for example 9A. The same code changes that question; a new code adds one. Nothing is deleted by an upload, and a column you leave out changes nothing."),
    ("Part", "The list the question belongs to, for example For everybody. Who gets a part is set on the Questions page."),
    ("Type", "4 point scale, yes/no, choice, number, date or text."),
    ("Answers", "For scale, yes/no and choice. code = English / Marathi = marks, with ; between them; Hindi can follow as English / Marathi / Hindi. Empty: the usual answers."),
    ("Who answers", "everybody (the person, the seniors, and colleagues in the 360 feedback), both (the person answers, the seniors mark; no colleagues), person (only the person), seniors (only the seniors) or colleagues (only the 360 feedback)."),
    ("Does not apply", "yes: the person can pick Does not apply, a senior I cannot say. Such a question is left out of the mark."),
    ("Most characters", "For text. Empty: {}.".format(c.DEFAULT_TEXT_LENGTH)),
    ("Lowest and Highest number", "For number. Empty: any number."),
    ("Counts", "no: the question never counts in the mark."),
    ("Most marks", "For text, number and date: the most marks a senior can give. Empty or 0: the senior only presses Checked."),
    ("Show only if", "A condition on an earlier question: 13 = yes, 5 >= 3, 5 < 2, 7 has answer. ; between two means both, | means either. A question colleagues answer can only depend on one they answer too."),
    ("Open point", "Something still to decide. The evaluation shows it before it starts."),
]
WIDTHS = {"code": 9, "part": 24, "title_en": 38, "title_mr": 38, "title_hi": 38, "text_hi": 50, "topic_hi": 24, "text_en": 50, "text_mr": 50, "options": 46, "topic_en": 24, "topic_mr": 24, "kind": 15, "to_settle": 44, "show": 20}


def row_values(question):
    number = lambda value: None if value is None else float(value)
    return {
        "code": question.code, "part": question.part.name, "kind": KIND_WORDS[question.kind][0], "options": options_text(question), "asked": ASKED_WORDS[question.asked][0],
        "required": "yes" if question.required else "no", "allow_na": "yes" if question.allow_na else "no", "max_chars": question.max_chars if question.kind == c.TEXT else None,
        "min_value": number(question.min_value), "max_value": number(question.max_value), "scored": "yes" if question.scored else "no",
        "max_mark": float(question.max_mark) or None, "show": conditions_text(question),
        **{name: getattr(question, name) for name in TEXTS},
    }


def template(rows=None):
    """The Excel file with the questions there are now, or the rows given."""
    if rows is None:
        rows = [row_values(question) for question in Question.objects.filter(is_active=True).select_related("part").prefetch_related("rules__source")]
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = SHEET
    sheet.append([heading + (" *" if key in NEEDED else "") for key, heading in COLUMNS])
    excel.head_row(sheet)
    for row in rows:
        sheet.append([row.get(key) for key, _ in COLUMNS])
        if row.get("to_settle"):
            sheet.cell(sheet.max_row, [key for key, _ in COLUMNS].index("to_settle") + 1).fill = PatternFill("solid", fgColor="FDF3E3")
    for line in sheet.iter_rows():
        for cell in line:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if cell.data_type == "f":
                cell.data_type = "s"
    lists = (("kind", [words[0] for words in KIND_WORDS.values()]), ("asked", [words[0] for words in ASKED_WORDS.values()]), ("required", ["yes", "no"]), ("allow_na", ["yes", "no"]), ("scored", ["yes", "no"]))
    letters = {}
    for place, (key, _) in enumerate(COLUMNS, 1):
        letters[key] = sheet.cell(1, place).column_letter
        sheet.column_dimensions[letters[key]].width = WIDTHS.get(key, 13)
    for key, values in lists:
        rule = DataValidation(type="list", formula1='"{}"'.format(",".join(values)), allow_blank=True)
        sheet.add_data_validation(rule)
        rule.add("{0}2:{0}{1}".format(letters[key], excel.MAX_ROWS))
    sheet.freeze_panes = "C2"
    notes = book.create_sheet("Read me")
    for heading, text in READ_ME:
        notes.append([heading, text])
    for line in notes.iter_rows():
        line[0].font = Font(bold=True)
        for cell in line:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    notes.column_dimensions["A"].width, notes.column_dimensions["B"].width = 26, 100
    return excel.saved(book)
