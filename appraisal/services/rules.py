"""Which questions show. static/appraisal/form.js holds the same rules for the screen; the server's word counts.

A question's rules look only at earlier questions. A hidden question counts as not answered, so hiding one also hides
the questions that depend on it.
"""

import datetime

from appraisal import constants as c


def number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def is_day(text):
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%d").strftime("%Y-%m-%d") == text
    except ValueError:
        return False


def tidy(source, value):
    """The value of a condition as it is compared: ordinary digits, and a day written day first turned year first."""
    value = value.strip()
    if source.kind == c.NUMBER and number(value) is not None:
        return "{:d}".format(int(number(value))) if number(value) == int(number(value)) else str(number(value))
    if source.kind == c.DATE:
        for form in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
            try:
                return datetime.datetime.strptime(value, form).strftime("%Y-%m-%d")
            except ValueError:
                continue
    return value


def rank(question, value):
    """What above and below compare: the marks of a picked answer, a number, or a day (written year first)."""
    if question["kind"] in c.PICK_KINDS:
        for option in question["options"]:
            if option["code"] == str(value):
                return float(option["points"])
        return number(value)
    if question["kind"] == c.DATE:
        return str(value)
    return number(value)


def met(source, answer, test, value):
    """answer: the stored value of the source question, or None when it is hidden, blank or does not apply."""
    if answer in (None, ""):
        return False
    if test == "answered":
        return True
    if test in ("eq", "ne"):
        same = str(answer).strip().lower() == str(value).strip().lower()
        if not same and source["kind"] == c.NUMBER:
            same = number(answer) is not None and number(answer) == number(value)
        return same if test == "eq" else not same
    left, right = rank(source, answer), rank(source, value)
    if left is None or right is None or type(left) is not type(right):
        return False
    return {"gt": left > right, "gte": left >= right, "lt": left < right, "lte": left <= right}[test]


def shown(questions, values):
    """Codes of the questions that show, in order. values: {code: value} of every answer given (not "does not apply")."""
    by_code, found = {}, []
    for question in questions:
        results = []
        for rule in question["rules"]:
            source = by_code.get(rule["source"])
            answer = values.get(rule["source"]) if source and rule["source"] in found else None
            results.append(bool(source) and met(source, answer, rule["test"], rule["value"]))
        by_code[question["code"]] = question
        if not results or (any(results) if question["match"] == c.MATCH_ANY else all(results)):
            found.append(question["code"])
    return found


def who_problem(asked, source_asked):
    """Why a question for one circle cannot depend on a question for another, or ''. {}: the code of the source."""
    if asked in (c.EVERYBODY, c.COLLEAGUES) and source_asked not in (c.EVERYBODY, c.COLLEAGUES):
        return "Colleagues do not answer question {}, so a question for them cannot depend on it."
    if source_asked == c.COLLEAGUES and asked != c.COLLEAGUES:
        return "Question {} is answered only by colleagues, so this one cannot depend on it."
    if source_asked == c.CHECKERS_ONLY and asked != c.CHECKERS_ONLY:
        return "Question {} is answered only by seniors, so the person's form cannot depend on it."
    return ""


def problem(question_order, question, source, test, value):
    """Why a rule cannot be used, or ''. question_order: {question id: place} over all parts."""
    if source.id == question.id:
        return "A question cannot depend on itself."
    if question_order.get(source.id, 0) >= question_order.get(question.id, 10 ** 9):
        return "Question {} comes later. A question can only depend on an earlier one.".format(source.code)
    trouble = who_problem(question.asked, source.asked)
    if trouble:
        return trouble.format(source.code)
    if test == "answered":
        return ""
    if value == "":
        return "Say what the answer to question {} is compared with.".format(source.code)
    if source.kind in c.PICK_KINDS and value not in {option["code"] for option in source.options}:
        return "Question {} has no answer {}.".format(source.code, value)
    if source.kind == c.DATE and test in ("eq", "ne", "gt", "gte", "lt", "lte") and not is_day(value):
        return "Question {} is a date, so compare it with a day.".format(source.code)
    if source.kind == c.NUMBER and number(value) is None:
        return "Question {} is a number, so compare it with a number.".format(source.code)
    if source.kind == c.TEXT and test not in ("eq", "ne"):
        return "Question {} is text: only is, is not and has an answer can be used.".format(source.code)
    return ""
