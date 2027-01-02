"""Saving one answer or mark at a time, and sending a whole form. Every rule is checked here, whatever the page did."""

import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from appraisal import constants as c
from appraisal.models import Answer, Review, Round
from appraisal.services import marks
from appraisal.services.audit import note
from appraisal.words import WORDS

SEEN = "seen"
MOST = Decimal("9999999999")


class Refused(Exception):
    """Something that cannot be done, with a text that is shown as it is. The office's pages are in English."""

    name = ""

    def words(self, language):
        return str(self)


class Told(Refused):
    """A refusal a member of staff can meet: its words are in words.py, in both languages."""

    def __init__(self, name, **values):
        self.name, self.values = name, values
        super().__init__(self.words(c.ENGLISH))

    def words(self, language):
        return WORDS[language][self.name].format(**self.values)


def locked_review(review_id):
    """The review and its form, held until the end of the transaction. The round is held first, as everywhere, so that
    saving and closing the round wait for each other instead of colliding."""
    Round.objects.select_for_update().get(forms__reviews=review_id)
    return Review.objects.select_for_update().select_related("form", "form__round").get(pk=review_id)


def must_be_open(review):
    if not review.form.round.is_open:
        raise Told("no_closed")
    if review.state == c.SENT:
        raise Told("no_sent")
    if review.state != c.OPEN or review.form.state == c.OUT:
        raise Told("no_not_yours")


def own_review(form):
    return Review.objects.filter(form=form, step=c.PERSON_STEP).first()


def questions_of(review, own=None):
    """The questions this writer works on, in order, as the rules show them now."""
    own = review if review.step == c.PERSON_STEP else own or own_review(review.form)
    shown = marks.shown_codes(review.form, own, None if review.step == c.PERSON_STEP else review)
    hide = c.CHECKERS_ONLY if review.step == c.PERSON_STEP else None
    return [question for question in review.form.questions if question["code"] in shown and question["asked"] != hide]


def clean(text):
    """What a page sent, as text the database can keep."""
    return str(text if text is not None else "").replace("\r\n", "\n").replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


def stamp(row):
    return row.saved_at.isoformat() if row else ""


def to_mark(question):
    """A senior gives a mark or a tick; questions only for the person are read, not marked."""
    return question["asked"] != c.PERSON_ONLY


def decimal_of(text):
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        raise Told("no_number")
    if not value.is_finite():
        raise Told("no_number")
    if abs(value) > MOST:
        raise Told("no_too_large")
    if value != value.quantize(Decimal("0.01")):
        raise Told("no_two_digits")
    return value


def plain(value):
    text = "{:f}".format(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def person_value(question, value):
    """(stored value, marks) of the person's answer."""
    kind = question["kind"]
    if kind in c.PICK_KINDS:
        if value not in {option["code"] for option in question["options"]}:
            raise Told("no_pick")
        return value, marks.points_for(question, value)
    if kind == c.NUMBER:
        number = decimal_of(value)
        if question["min"] is not None and number < Decimal(str(question["min"])):
            raise Told("no_lowest", n=plain(Decimal(str(question["min"]))))
        if question["max"] is not None and number > Decimal(str(question["max"])):
            raise Told("no_highest", n=plain(Decimal(str(question["max"]))))
        return plain(number), None
    if kind == c.DATE:
        try:
            return datetime.datetime.strptime(value, "%Y-%m-%d").date().isoformat(), None
        except ValueError:
            raise Told("no_date")
    value = value.strip()
    if len(value) > question["max_chars"]:
        raise Told("no_long", most=question["max_chars"], n=len(value))
    return value, None


def senior_value(question, value):
    """(stored value, marks) of a senior's mark."""
    if question["kind"] in c.PICK_KINDS:
        return person_value(question, value)
    if not question["most"]:
        if value != SEEN:
            raise Told("no_press_checked")
        return SEEN, None
    number = decimal_of(value)
    if not 0 <= number <= Decimal(str(question["most"])):
        raise Told("no_mark", most=plain(Decimal(str(question["most"]))))
    return plain(number), number


@transaction.atomic
def save(review_id, code, value, not_applicable=False, remark="", agreed=False, lock=False, base=None):
    """Stores one answer. An empty value takes the answer away. Returns the stored Answer or None.

    base: when the page last saw this answer saved (stamp). Another tab or phone may have changed it since."""
    review = locked_review(review_id)
    must_be_open(review)
    question = next((row for row in questions_of(review) if row["code"] == code), None)
    if question is None:
        raise Told("no_question")
    if review.step != c.PERSON_STEP and not to_mark(question):
        raise Told("only_read")
    row = Answer.objects.filter(review=review, code=code).first()
    if row and row.locked_at:
        raise Told("no_locked")
    if base is not None and base != stamp(row):
        raise Told("no_elsewhere")
    value, remark = clean(value), clean(remark).strip()
    value = value if value.strip() else ""
    if len(remark) > c.NOTE_LENGTH:
        raise Told("no_long", most=c.NOTE_LENGTH, n=len(remark))
    if not_applicable and not question["na"]:
        raise Told("no_needs_answer")
    points = None
    if not_applicable:
        value = ""
    elif value:
        value, points = (person_value if review.step == c.PERSON_STEP else senior_value)(question, value)
    if not value and not not_applicable and not remark:
        if row:
            row.delete()
        return None
    row = row or Answer(review=review, code=code)
    row.value, row.not_applicable, row.points, row.note = value, not_applicable, points, remark
    row.agreed, row.saved_at = bool(agreed and value), timezone.now()
    if lock and review.form.round.lock_each and (value or not_applicable):
        row.locked_at = row.saved_at
    row.save()
    return row


@transaction.atomic
def save_end(review_id, uses_overall, overall, remark_person, remark_office):
    """A senior's last page: one overall mark if they chose that, and the two remarks."""
    review = locked_review(review_id)
    must_be_open(review)
    if review.step == c.PERSON_STEP:
        raise Told("no_not_yours")
    remark_person, remark_office = clean(remark_person).strip(), clean(remark_office).strip()
    for text in (remark_person, remark_office):
        if len(text) > c.NOTE_LENGTH:
            raise Told("no_long", most=c.NOTE_LENGTH, n=len(text))
    review.uses_overall = bool(uses_overall)
    review.overall = None
    if review.uses_overall and str(overall or "").strip():
        number = decimal_of(overall)
        if not 0 <= number <= 100:
            raise Told("no_mark", most=100)
        review.overall = number
    review.remark_person, review.remark_office = remark_person, remark_office
    review.save()
    return review


def below_marks(review):
    """What the senior one or more steps below gave: {code: (Answer, name)}, nearest first. Empty for the first senior."""
    found = {}
    rows = Review.objects.filter(form=review.form, step__gt=c.PERSON_STEP, step__lt=review.step, state=c.SENT,
                                 uses_overall=False).order_by("-step").prefetch_related("answers")
    for row in rows:
        for answer in row.answers.all():
            if answer.code not in found and not answer.not_applicable and answer.value:
                found[answer.code] = (answer, row.name)
    return found


@transaction.atomic
def keep_marks(review_id):
    """A higher senior takes over every mark of the senior below that they have not touched themselves. Goes round until
    nothing is added, because a mark taken over can make a further question show."""
    review = locked_review(review_id)
    must_be_open(review)
    total = added = keep_round(review)
    while added:
        added = keep_round(review)
        total += added
    return total


def keep_round(review):
    have = set(review.answers.exclude(value="", not_applicable=False).values_list("code", flat=True))
    visible = {question["code"] for question in questions_of(review) if to_mark(question)}
    count = 0
    now = timezone.now()
    for code, (answer, _) in below_marks(review).items():
        if code in visible and code not in have:
            Answer.objects.filter(review=review, code=code).delete()
            Answer.objects.create(review=review, code=code, value=answer.value, points=answer.points, agreed=True, saved_at=now,
                                  locked_at=now if review.form.round.lock_each else None)
            count += 1
    return count


def missing(review):
    """[(code, why)] of everything still to do before this form can be sent."""
    rows = {row.code: row for row in review.answers.all()}
    found = []
    checker = review.step != c.PERSON_STEP
    if checker and review.uses_overall:
        if review.overall is None:
            found.append(("end", "Give the overall mark."))
        if not review.remark_office and not review.remark_person:
            found.append(("end", "Write a remark with an overall mark."))
        return found
    below = below_marks(review) if checker else {}
    for question in questions_of(review):
        code, row = question["code"], rows.get(question["code"])
        if checker and not to_mark(question):
            continue
        if row is None or not (row.value or row.not_applicable):
            if question["required"] or checker:
                found.append((code, "No mark yet." if checker else "No answer yet."))
        elif checker and code in below and not row.not_applicable and row.value != below[code][0].value and not row.note:
            found.append((code, "You changed the mark of {}. Write why in the remark.".format(below[code][1])))
    return found


@transaction.atomic
def send(review_id, seen=None):
    """Locks the whole form for good and hands it to the next senior. Answers the rules now hide are dropped.

    seen: {code: stamp} of the answers on the page that sends; nobody sends an answer they did not see."""
    from appraisal.services import rounds

    review = locked_review(review_id)
    must_be_open(review)
    if seen is not None and any(seen.get(row.code, "") != stamp(row) for row in review.answers.all()):
        raise Told("no_elsewhere")
    left = missing(review)
    if left:
        raise Told("no_still", n=len(left))
    now = timezone.now()
    keep = {question["code"] for question in questions_of(review) if review.step == c.PERSON_STEP or to_mark(question)}
    if review.uses_overall:
        keep = set()
    review.answers.exclude(code__in=keep).delete()
    review.answers.filter(locked_at__isnull=True).update(locked_at=now)
    review.state, review.sent_at = c.SENT, now
    review.save()
    note(review.name, "sent own answers" if review.step == c.PERSON_STEP else "sent marks", round=review.form.round,
         form=review.form, person=review.person, step=review.step)
    return rounds.move_on(review.form)
