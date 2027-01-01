"""Putting one person's questions together from the parts, and the copy a round keeps."""

import re

from django.core.exceptions import ValidationError

from appraisal import constants as c
from appraisal.models import Part, Question


CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,19}$")
CODE_WORDS = "The code must be 1 to 20 letters, digits, points or dashes, without spaces."


def option_of(code, english, marathi, marks, hindi=""):
    """One answer to pick from, checked; the marks as text."""
    english, marathi, hindi = english.strip(), marathi.strip(), hindi.strip()
    try:
        points = float(marks or 0)
    except ValueError:
        raise ValidationError("The marks of answer {} are not a number.".format(english or code))
    if not 0 <= points <= 999:
        raise ValidationError("The marks of answer {} must be from 0 to 999.".format(english or code))
    if ";" in english + marathi + hindi + code or "=" in code:
        raise ValidationError("An answer cannot hold the sign ; because the Excel file needs it.")
    if any(" / " in words for words in (english, marathi, hindi)):
        raise ValidationError("An answer cannot hold / with spaces around it: the Excel file puts it between the languages.")
    found = {"code": code.strip()[:20], "en": english[:200], "mr": marathi[:300], "points": int(points) if points == int(points) else points}
    return dict(found, hi=hindi[:300]) if hindi else found


def checked_options(options):
    if len(options) > c.MAX_OPTIONS:
        raise ValidationError("At most {} answers.".format(c.MAX_OPTIONS))
    return options


def active_parts():
    return list(Part.objects.filter(is_active=True).prefetch_related(
        "audiences__level", "audiences__team", "audiences__group", "questions__rules__source").order_by("order", "id"))


def matches(audience, person, group_ids):
    if audience.kind == c.EVERYONE:
        return True
    if audience.kind == c.LEVEL:
        return bool(person.level_id) and person.level_id == audience.level_id
    if audience.kind == c.LEVEL_UP:
        return bool(person.level and audience.level) and person.level.rank <= audience.level.rank
    if audience.kind == c.TEAM:
        return bool(person.team_id) and person.team_id == audience.team_id
    if audience.kind == c.GROUP:
        return audience.group_id in group_ids
    return audience.person_id == person.id


def parts_for(person, parts, group_ids=None):
    """(parts in order, problem). A part marked "replaces" stands alone; two of them for one person is a mistake."""
    if group_ids is None:
        group_ids = {row.group_id for row in person.memberships.all()}
    mine = [part for part in parts if any(matches(audience, person, group_ids) for audience in part.audiences.all())]
    alone = [part for part in mine if part.replaces]
    if len(alone) > 1:
        return alone[:1], "gets two parts that each replace the others: {}".format(", ".join(part.name for part in alone))
    return alone or mine, ""


def most_marks(question):
    if question.kind in c.PICK_KINDS:
        return max([float(option["points"]) for option in question.options] or [0])
    return float(question.max_mark)


def frozen(part, question, core):
    """The copy a form keeps. A form knows only its person and the seniors, so a question for everybody is "both" there."""
    return {
        "code": question.code, "part": part.name, "part_mr": part.name_mr or part.name, "part_hi": part.name_hi,
        "topic": question.topic_en, "topic_mr": question.topic_mr, "topic_hi": question.topic_hi,
        "title": question.title_en, "title_mr": question.title_mr, "title_hi": question.title_hi,
        "text": question.text_en, "text_mr": question.text_mr, "text_hi": question.text_hi, "kind": question.kind,
        "options": [dict(option) for option in question.options] if question.kind in c.PICK_KINDS else [],
        "asked": c.BOTH if question.asked in (c.EVERYBODY, c.COLLEAGUES) else question.asked, "required": question.required, "na": question.allow_na, "max_chars": question.max_chars,
        "min": None if question.min_value is None else float(question.min_value),
        "max": None if question.max_value is None else float(question.max_value),
        "scored": question.scored and question.asked != c.PERSON_ONLY and most_marks(question) > 0,
        "most": most_marks(question), "core": core, "match": question.show_match,
        "rules": [{"source": rule.source.code, "test": rule.test, "value": rule.value} for rule in question.rules.all()],
    }


def copied(chosen, wanted):
    """Frozen copies of the active questions whose "who answers" wanted() takes."""
    found = []
    for part in chosen:
        core = any(audience.kind == c.EVERYONE for audience in part.audiences.all())
        found += [frozen(part, question, core) for question in part.questions.all() if question.is_active and wanted(question.asked)]
    return found


def out_of_place(questions):
    """Problems with questions that depend on one that is not before them in this list."""
    problems, codes = [], set()
    for question in questions:
        missing = [rule["source"] for rule in question["rules"] if rule["source"] not in codes]
        if missing:
            problems.append("question {} depends on question {}, which is not before it in this form".format(
                question["code"], missing[0]))
        codes.add(question["code"])
    return problems


def feedback_for(person, parts, group_ids=None):
    """([frozen question], [problem]): what colleagues are asked about this person. Everything can be left with "I cannot say"."""
    chosen, _ = parts_for(person, parts, group_ids)
    # Colleagues only give marks by picking an answer; what they write is read, not marked.
    questions = [dict(question, na=True, scored=question["scored"] and question["kind"] in c.PICK_KINDS) for question in copied(chosen, lambda asked: asked in (c.EVERYBODY, c.COLLEAGUES))]
    return questions, ["for colleagues, " + text for text in out_of_place(questions)]


def copy_for(person, parts, group_ids=None):
    """([frozen question], replaces others?, [problem])."""
    chosen, trouble = parts_for(person, parts, group_ids)
    questions = copied(chosen, lambda asked: asked != c.COLLEAGUES)
    problems = ([trouble] if trouble else []) + out_of_place(questions)
    if not any(question["asked"] != c.CHECKERS_ONLY for question in questions):
        problems.append("gets no questions")
    return questions, bool(chosen and chosen[0].replaces), problems


def order_of_all():
    """{question id: place} over every part, as rules may look only backwards."""
    ids = Question.objects.order_by("part__order", "part_id", "order", "id").values_list("id", flat=True)
    return {one: place for place, one in enumerate(ids, 1)}


def problems_of(question):
    """What is wrong with one question's own settings, in plain words."""
    found = []
    if question.kind in c.PICK_KINDS:
        options = question.options or []
        codes = [option["code"] for option in options]
        if len(options) < 2:
            found.append("needs at least two answers to pick from")
        if len(set(codes)) != len(codes):
            found.append("has the same answer code twice")
        if any(not option.get("en") for option in options):
            found.append("has an answer without English words")
    if question.kind == c.TEXT and not 1 <= question.max_chars <= c.MAX_TEXT_LENGTH:
        found.append("must allow 1 to {} characters".format(c.MAX_TEXT_LENGTH))
    if question.min_value is not None and question.max_value is not None and question.min_value > question.max_value:
        found.append("has a lowest number above its highest")
    return found
