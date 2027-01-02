"""360 feedback: colleagues below and on the same level say how they see a person, beside the seniors' marks.

- The round asks everybody who reports to the person, and some colleagues of the same level, spread so that nobody gets
  many more than the others. The office can ask more, and with the round's leave people pick somebody themselves.
- Nothing shows who wrote what, and nobody opens feedback again once it is sent. Results are worked out once, at the first
  close: feedback stays as it was then also when the round opens again. They hold only groups of at least `feedback_least` givers. If one group is too small all colleagues are put together; if that is too few, nothing shows.
- The 360 mark = the seniors' final mark and the groups, each by its weight in the round. The final mark stays as it is.
"""

from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from appraisal import constants as c
from appraisal.models import Access, Feedback, FeedbackAnswer, Form, Person, Review, Round
from appraisal.services import answers, marks, rules
from appraisal.services.answers import Refused, Told
from appraisal.services.audit import note
from appraisal.services.people import Tree


# ---------------------------------------------------------------- who is asked

def side_of(giver, person, tree):
    """Where the giver stands towards the person."""
    if person.id in tree.above(giver.id):
        return c.BELOW
    if giver.id in tree.above(person.id):
        return c.HIGHER
    if giver.level and person.level and giver.level.rank != person.level.rank:
        return c.BELOW if giver.level.rank > person.level.rank else c.HIGHER
    return c.SAME


def nearness(giver, person):
    """Lower is nearer: the same boss, the same team, then anybody of the level."""
    if person.boss_id and giver.boss_id == person.boss_id:
        return 0
    return 1 if person.team_id and giver.team_id == person.team_id else 2


def givers_for(row, people, tree, same, load):
    """[(Person, side)] for one row of the plan. load: {person id: forms of others already given}, counted up here."""
    person, seniors = row["person"], {one.id for one in row["checkers"]}
    if not row["feedback_questions"]:
        return []
    others = [one for one in people if one.id != person.id and one.id not in seniors]
    below = [one for one in others if one.boss_id == person.id]
    level = [one for one in others if person.level_id and one.level_id == person.level_id or nearness(one, person) == 0]
    level = [one for one in level if side_of(one, person, tree) == c.SAME]
    level.sort(key=lambda one: (nearness(one, person), load[one.id], one.id))
    found = [(one, c.BELOW) for one in below] + [(one, c.SAME) for one in level[:same]]
    for one, _ in found:
        load[one.id] += 1
    return found


def choose(rows, same):
    """Fills "givers" of every row of a plan, among the people of that plan."""
    tree, load, people = Tree(), defaultdict(int), [row["person"] for row in rows]
    for row in rows:
        row["givers"] = givers_for(row, people, tree, same, load)


def named(rows, round):
    """Fills "givers" with the supervisor and the colleagues the office named for this round."""
    found = defaultdict(list)
    for one in round.evaluators.filter(giver__is_active=True).select_related("giver"):
        found[one.person_id].append((one.giver, one.role))
    for row in rows:
        row["givers"] = found[row["person"].id] if row["feedback_questions"] else []


def ask(form, givers, chosen_by=c.BY_ROUND):
    return [Feedback.objects.create(form=form, person=person, side=side, chosen_by=chosen_by) for person, side in givers]


def in_round(round):
    """People who may give feedback in this round: everybody with a form, or the whole staff list where the office names them."""
    if round.together:
        return Person.objects.filter(is_active=True)
    return Person.objects.filter(is_active=True, pk__in=Form.objects.filter(round=round).exclude(state=c.OUT).values("person_id"))


def join(form):
    """Somebody added late: colleagues for them, and their own feedback about their boss."""
    tree, load = Tree(), defaultdict(int)
    for giver in Feedback.objects.filter(form__round=form.round).values_list("person_id", flat=True):
        load[giver] += 1
    people = list(in_round(form.round).select_related("level", "team"))
    row = {"person": tree.people[form.person_id], "feedback_questions": form.feedback_questions,
           "checkers": [review.person for review in form.reviews.filter(step__gt=c.PERSON_STEP).select_related("person")]}
    ask(form, givers_for(row, people, tree, form.round.feedback_same, load))
    boss = Form.objects.filter(round=form.round, person_id=row["person"].boss_id).exclude(state=c.OUT).first()
    if boss and boss.feedback_questions and not writes_on(boss, row["person"]):
        ask(boss, [(row["person"], c.BELOW)])


def writes_on(form, person):
    """Already the person, a senior of the path, or asked before."""
    return form.person_id == person.id or Review.objects.filter(form=form, person=person).exists() or form.feedback.filter(person=person).exists()


def hold(form_id):
    Round.objects.select_for_update().get(forms=form_id)
    form = Form.objects.select_for_update().select_related("round").get(pk=form_id)
    if not form.round.takes_feedback:
        raise Told("feedback_over")
    if form.state == c.OUT or not form.feedback_questions:
        raise Told("feedback_not_possible")
    return form


def may_choose(round, person):
    """Forms of the round this person may still pick for feedback; none when the round does not allow it. Nobody picks
    somebody of the office: the office hands out the passwords, and could write about itself in the name of others."""
    if round.together or not round.takes_feedback or not round.feedback_choose or not in_round(round).filter(pk=person.pk).exists():
        return Form.objects.none()
    written = list(Review.objects.filter(form__round=round, person=person).values_list("form_id", flat=True))
    written += Feedback.objects.filter(form__round=round, person=person).values_list("form_id", flat=True)
    office = Access.objects.filter(level=c.FULL).values("user")
    rows = Form.objects.filter(round=round, person__is_active=True).exclude(state=c.OUT).exclude(pk__in=written).exclude(person__user__in=office)
    # Compared here, because the column holds JSON text.
    return rows.filter(pk__in=[pk for pk, asked in rows.values_list("pk", "feedback_questions") if asked]).order_by("name")


def chosen_by(round, person):
    return Feedback.objects.filter(form__round=round, person=person, chosen_by=c.BY_SELF)


@transaction.atomic
def pick(form_id, person):
    """Somebody picks a colleague themselves. The same rules as the list on the page, checked again."""
    form = hold(form_id)
    if not may_choose(form.round, person).filter(pk=form.pk).exists():
        raise Told("feedback_not_possible")
    if chosen_by(form.round, person).count() >= c.MOST_CHOSEN:
        raise Told("feedback_enough", n=c.MOST_CHOSEN)
    tree = Tree()
    return ask(form, [(person, side_of(tree.people[person.id], tree.people[form.person_id], tree))], c.BY_SELF)[0]


@transaction.atomic
def add(who, form_id, people, role=""):
    """The office asks more colleagues. role: one of c.ROLES, where everybody is counted together."""
    form, tree = hold(form_id), Tree()
    allowed = set(in_round(form.round).values_list("id", flat=True))
    for person in people:
        if person.id not in allowed:
            raise Refused("{} is not in this evaluation.".format(person.name))
        if writes_on(form, person):
            raise Refused("{} already writes on this form.".format(person.name))
        ask(form, [(person, role or side_of(tree.people[person.id], tree.people[form.person_id], tree))], c.BY_OFFICE)
    if not people:
        raise Refused("Pick somebody first.")
    note(who, "colleagues asked", round=form.round, form=form, people=len(people))


@transaction.atomic
def remove(who, form_id, feedback_id):
    """Takes off somebody who was asked. What was sent stays: choosing which feedback counts would sway the result."""
    form = hold(form_id)
    row = form.feedback.select_for_update().filter(pk=feedback_id).first()
    if row is None:
        raise Refused("This colleague is no longer asked.")
    if row.state == c.SENT:
        raise Refused("Feedback that was sent stays.")
    row.delete()
    note(who, "colleague taken off", round=form.round, form=form)


# ---------------------------------------------------------------- writing

def locked(feedback_id):
    """Held until the end of the transaction, the round first, as everywhere."""
    Round.objects.select_for_update().get(forms__feedback=feedback_id)
    row = Feedback.objects.select_for_update().select_related("form", "form__round").get(pk=feedback_id)
    if not row.form.round.takes_feedback:
        raise Told("feedback_over")
    if row.state == c.SENT:
        raise Told("no_sent")
    if row.state != c.OPEN or row.form.state == c.OUT:
        raise Told("no_not_yours")
    return row


def questions_of(row):
    """The questions that show, by this giver's own answers."""
    shown = set(rules.shown(row.form.feedback_questions, marks.given(row)))
    return [question for question in row.form.feedback_questions if question["code"] in shown]


@transaction.atomic
def save(feedback_id, code, value, not_applicable=False, base=None, comment=None):
    """Stores one answer. Without an answer and a comment it goes away; a comment alone stays, and answers nothing yet.
    base: see answers.save. comment: None leaves it as it is."""
    row = locked(feedback_id)
    question = next((one for one in questions_of(row) if one["code"] == code), None)
    if question is None:
        raise Told("no_question")
    answer = FeedbackAnswer.objects.filter(feedback=row, code=code).first()
    if base is not None and base != answers.stamp(answer):
        raise Told("no_elsewhere")
    answer = answer or FeedbackAnswer(feedback=row, code=code)
    value, points = answers.clean(value), None
    value = value if value.strip() and not not_applicable else ""
    if value:
        value, points = answers.person_value(question, value)
    if comment is not None and row.form.round.together and question["kind"] in c.PICK_KINDS:
        answer.note = answers.clean(comment).strip()
        if len(answer.note) > c.NOTE_LENGTH:
            raise Told("no_long", most=c.NOTE_LENGTH, n=len(answer.note))
    if not value and not not_applicable and not answer.note:
        if answer.pk:
            answer.delete()
        return None
    answer.value, answer.not_applicable, answer.points, answer.saved_at = value, not_applicable, points, timezone.now()
    answer.save()
    return answer


@transaction.atomic
def save_end(feedback_id, good, better):
    """The last page: what goes well and what could be better."""
    row = locked(feedback_id)
    good, better = answers.clean(good).strip(), answers.clean(better).strip()
    if row.form.round.together:
        good = better = ""
    for text in (good, better):
        if len(text) > c.NOTE_LENGTH:
            raise Told("no_long", most=c.NOTE_LENGTH, n=len(text))
    row.good, row.better = good, better
    row.save()
    return row


def missing(row):
    """Codes of the questions still to answer."""
    done = {one.code for one in row.answers.all() if one.value or one.not_applicable}
    return [question["code"] for question in questions_of(row) if question["required"] and question["code"] not in done]


@transaction.atomic
def send(feedback_id, seen=None):
    """Locks the feedback for good. Not noted in the history: the time would help to tell whose it is."""
    row = locked(feedback_id)
    if seen is not None and any(seen.get(one.code, "") != answers.stamp(one) for one in row.answers.all()):
        raise Told("no_elsewhere")
    left = missing(row)
    if left:
        raise Told("no_still", n=len(left))
    row.answers.exclude(code__in=[question["code"] for question in questions_of(row)]).delete()
    row.state, row.sent_at = c.SENT, timezone.now()
    row.save()
    return row


@transaction.atomic
def decline(feedback_id):
    """ "I do not know this person well enough." What was written is removed."""
    row = locked(feedback_id)
    row.answers.all().delete()
    row.state, row.good, row.better = c.DECLINED, "", ""
    row.save()
    return row


# ---------------------------------------------------------------- the result

def counting(form):
    """Sent feedback that counts. Somebody who came onto the checking path later gives marks there, not here too."""
    seniors = Review.objects.filter(form=form).values("person_id")
    return list(form.feedback.filter(state=c.SENT).exclude(person_id__in=seniors).prefetch_related("answers"))


def percent_of(form, row):
    shown = set(rules.shown(form.feedback_questions, marks.given(row)))
    got, most, _, _ = marks.tally([one for one in form.feedback_questions if one["code"] in shown], {one.code: one.points for one in row.answers.all()})
    return marks.share(got, most)


def grouped(rows, least, together=False):
    """{group: [(row, percent)]}, each with at least `least` givers, or everybody together, or nothing."""
    if together:
        return {c.MIXED: rows} if len(rows) >= least else {}
    groups = defaultdict(list)
    for row, percent in rows:
        groups[c.BELOW if row.side == c.BELOW else c.SAME].append((row, percent))
    if all(len(group) >= least for group in groups.values()):
        return dict(groups)
    return {c.MIXED: rows} if len(rows) >= least else {}


def middle(values):
    return (sum(values, Decimal(0)) / len(values)).quantize(Decimal("0.01"))


def mixed_up(texts):
    """In the order of the alphabet, so the place of a text tells nothing about who or when."""
    return sorted(text for text in texts if text)


def result_of(form):
    """What the result pages may show. Holds no name, no key, no time and no single answer."""
    round, rows = form.round, counting(form)
    least, together = round.least, round.together
    asked = form.feedback.all() if together else form.feedback.exclude(state=c.DECLINED)
    found = {"asked": asked.count(), "sent": len(rows), "groups": [], "questions": [], "texts": [], "good": [], "better": []}
    marked = [(row, percent) for row, percent in ((row, percent_of(form, row)) for row in rows) if percent is not None]
    groups = grouped(marked, least, together)
    names = [name for name in (c.SAME, c.BELOW, c.MIXED) if name in groups]
    for name in names:
        percent = middle([percent for _, percent in groups[name]])
        found["groups"].append({"group": name, "people": len(rows) if together else len(groups[name]), "percent": float(percent)})
    for question in form.feedback_questions:
        if question["scored"] or together and question["kind"] in c.PICK_KINDS:
            points = {}
            for name in names:
                given = [one.points for row, _ in groups[name] for one in row.answers.all() if one.code == question["code"] and one.points is not None]
                if len(given) >= least:
                    points[name] = float(middle(given))
            line = {"code": question["code"], "most": question["most"], "points": points}
            if together:
                line.update(picked(rows if len(rows) >= least else [], question))
            found["questions"].append(line)
        elif len(rows) >= least and question["kind"] not in c.PICK_KINDS:
            texts = mixed_up(one.value for row in rows for one in row.answers.all() if one.code == question["code"])
            if len(texts) >= least or together and texts:
                found["texts"].append({"code": question["code"], "texts": texts})
    if len(rows) >= least:
        found["good"], found["better"] = mixed_up(row.good for row in rows), mixed_up(row.better for row in rows)
    return found


def picked(rows, question):
    """How many chose each answer, and the comments; only where everybody is counted together."""
    given = [one for row in rows for one in row.answers.all() if one.code == question["code"]]
    return {"counts": {option["code"]: sum(one.value == option["code"] and not one.not_applicable for one in given) for option in question["options"]},
            "cannot_say": sum(one.not_applicable for one in given), "comments": mixed_up(one.note for one in given)}


def mark_of(form):
    """The 360 mark, or None without a group, or without the seniors' mark where it counts."""
    round = form.round
    if round.together:
        return next((Decimal(str(one["percent"])) for one in form.feedback_result.get("groups", ())), None)
    weights = {c.SAME: round.weight_same, c.BELOW: round.weight_below, c.MIXED: round.weight_same + round.weight_below}
    sides = [(Decimal(str(one["percent"])), weights[one["group"]]) for one in form.feedback_result.get("groups", ())]
    if not sum(weight for _, weight in sides) or form.percent is None and round.weight_seniors:
        return None
    sides.append((form.percent or Decimal(0), round.weight_seniors))
    return (sum(percent * weight for percent, weight in sides) / sum(weight for _, weight in sides)).quantize(Decimal("0.01"))


def settle(form):
    """When the round closes, after marks.settle. The groups are kept from the first close; only the seniors' part can change."""
    if form.round.feedback_on and form.feedback_questions and not form.feedback_result:
        form.feedback_result = result_of(form)
    form.percent_360 = mark_of(form)
    form.save(update_fields=["feedback_result", "percent_360"])
