"""How marks become a result.

- Only the seniors' marks count; the person's own answers are shown beside them.
- For each question the highest senior who gave a mark decides. One overall mark by the highest senior who sent
  replaces the question marks.
- Mark % = marks given / most marks possible, over the questions that show, count, and were not "does not apply".
  A blank or hidden question is left out of both, never counted as 0.
"""

from decimal import Decimal

from appraisal import constants as c
from appraisal.services import rules


def given(review):
    """{code: value} of a review's answers that say something."""
    return {row.code: row.value for row in review.answers.all() if not row.not_applicable and row.value != ""}


def shown_codes(form, own, checker=None):
    """Questions that show on a form: by the person's answers, and for seniors-only questions by that senior's marks."""
    values = given(own) if own else {}
    if checker is not None:
        only = {question["code"] for question in form.questions if question["asked"] == c.CHECKERS_ONLY}
        values.update({code: value for code, value in given(checker).items() if code in only})
    return rules.shown(form.questions, values)


def points_for(question, value):
    """Marks of a picked answer; None when the question has none."""
    for option in question["options"]:
        if option["code"] == value:
            return Decimal(str(option["points"]))
    return None


def share(points, out_of):
    return (Decimal(points) * 100 / Decimal(out_of)).quantize(Decimal("0.01")) if out_of else None


def tally(questions, points):
    """(marks, most possible, counted, countable) for {code: marks or None}."""
    got, most, counted, countable = Decimal(0), Decimal(0), 0, 0
    for question in questions:
        if not question["scored"]:
            continue
        countable += 1
        if points.get(question["code"]) is not None:
            got += points[question["code"]]
            most += Decimal(str(question["most"]))
            counted += 1
    return got, most, counted, countable


def own_percent(form, own):
    """The person's own answers as a percentage, for comparison only."""
    if own is None or own.state != c.SENT:
        return None
    shown = set(shown_codes(form, own))
    questions = [q for q in form.questions if q["code"] in shown and q["asked"] == c.BOTH and q["kind"] in c.PICK_KINDS]
    got, most, _, _ = tally(questions, {row.code: row.points for row in own.answers.all()})
    return share(got, most)


def review_percent(form, own, review):
    if review.uses_overall:
        return review.overall
    shown = set(shown_codes(form, own, review))
    got, most, _, _ = tally([q for q in form.questions if q["code"] in shown], {row.code: row.points for row in review.answers.all()})
    return share(got, most)


def deciding(form, reviews):
    """(own review, seniors who sent, highest first)."""
    own = next((row for row in reviews if row.step == c.PERSON_STEP), None)
    sent = sorted((row for row in reviews if row.step > c.PERSON_STEP and row.state == c.SENT), key=lambda row: -row.step)
    return own, sent


def final_marks(form, reviews):
    """{code: (marks, review)} as decided by the highest senior who marked each question; {} with an overall mark."""
    return decided(form, reviews)[0]


def decided(form, reviews):
    """(final_marks, codes of the questions that show in the end).

    What shows is worked out once more from the deciding marks: where a senior changed a seniors-only answer that other
    questions depend on, the marks of the questions now hidden no longer count.
    """
    own, sent = deciding(form, reviews)
    if not sent or sent[0].uses_overall:
        return {}, set()
    found, values = {}, given(own) if own else {}
    only = {question["code"] for question in form.questions if question["asked"] == c.CHECKERS_ONLY}
    for review in sent:
        if review.uses_overall:
            continue
        shown = set(shown_codes(form, own, review))
        for row in review.answers.all():
            if row.code in shown and row.points is not None and row.code not in found:
                found[row.code] = (row.points, review)
            if row.code in only and row.code not in values and not row.not_applicable and row.value:
                values[row.code] = row.value
    shown = set(rules.shown(form.questions, values))
    return {code: pair for code, pair in found.items() if code in shown}, shown


def settle(form, reviews=None):
    """Works out and saves the result of a form from what has been sent so far."""
    reviews = reviews if reviews is not None else list(form.reviews.prefetch_related("answers"))
    _, sent = deciding(form, reviews)
    form.points = form.out_of = form.percent = form.core_percent = None
    form.counted = form.countable = 0
    if sent and sent[0].uses_overall:
        form.percent = sent[0].overall
    elif sent:
        final, shown = decided(form, reviews)
        marks = {code: pair[0] for code, pair in final.items()}
        questions = [question for question in form.questions if question["code"] in shown]
        got, most, form.counted, form.countable = tally(questions, marks)
        if most:
            form.points, form.out_of, form.percent = got, most, share(got, most)
        got, most, _, _ = tally([question for question in questions if question["core"]], marks)
        form.core_percent = share(got, most)
    form.save()
    return form


def few_answers(form):
    return bool(form.countable) and form.counted < c.ENOUGH_COUNTED * form.countable
