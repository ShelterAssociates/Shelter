"""The life of a round: who is in it, start, hand-over from step to step, changes by the office, close, show results.

Each form keeps its own checking path from the start of the round. A later change of a path or of a boss in the set-up
touches no running form by itself; the office applies it (set_path). What a senior has sent stays and keeps its place.
"""

from django.db import transaction
from django.utils import timezone

from appraisal import constants as c
from appraisal.models import Feedback, Form, Person, Question, Review, Round
from appraisal.services import evaluators, feedback, marks, papers, passwords, questions
from appraisal.services.answers import Refused
from appraisal.services.audit import note
from appraisal.services.paths import Paths
from appraisal.services.people import Tree


def groups_of(person):
    return [(row.group_id, row.group.name) for row in person.memberships.all()]


def plan(round, people=None):
    """What would happen if the round started now: a row for every active person, with problems (stop) and hints."""
    paths, parts = Paths(Tree()), questions.active_parts()
    if people is None:
        active = Person.objects.filter(is_active=True).select_related("level", "team").prefetch_related("memberships__group")
        people = list(active.filter(pk__in=round.evaluators.values("person_id")) if round.together else active)
    rows = []
    for person in people:
        copied, alone, problems = questions.copy_for(person, parts)
        checkers, source, hints = ([], "", []) if round.together else paths.seniors(person, groups_of(person), round.levels)
        asked, trouble = questions.feedback_for(person, parts) if round.feedback_on else ([], [])
        if round.together:
            count_the_same(copied, asked)
        if not checkers and not round.together:
            hints.append("nobody checks, so no marks")
        if round.feedback_on and not asked:
            hints.append("no question for colleagues, so no 360 feedback")
        if not person.personal_email:
            hints.append("no personal email" + (", link by WhatsApp" if person.mobile else ""))
        rows.append({"person": person, "questions": copied, "alone": alone, "checkers": checkers, "source": source,
                     "problems": problems + trouble, "hints": hints, "feedback_questions": asked, "givers": []})
    return rows


def count_the_same(own, asked):
    """Self and others are compared, so only a question both sides answer counts in the percentages."""
    both = {one["code"] for one in own if one["scored"]} & {one["code"] for one in asked if one["scored"]}
    for question in own + asked:
        question["scored"] = question["code"] in both


def plan_all(round, left_out=()):
    """The plan of everybody not left out, with the colleagues each is given ("givers": [(Person, side)])."""
    rows = [row for row in plan(round) if row["person"].id not in left_out]
    if round.together:
        feedback.named(rows, round)
    elif round.feedback_on:
        feedback.choose(rows, round.feedback_same)
    return rows


def open_points():
    """Questions in use whose settings are not decided or not right."""
    found = []
    for question in Question.objects.filter(is_active=True, part__is_active=True).select_related("part"):
        for text in questions.problems_of(question):
            found.append({"question": question, "text": text, "stops": True})
        if question.to_settle:
            found.append({"question": question, "text": question.to_settle, "stops": False})
    return found


def add_form(round, row):
    person = row["person"]
    form = Form.objects.create(
        round=round, person=person, name=person.name, designation=person.designation,
        level_name=person.level.name if person.level else "", team_name=person.team.name if person.team else "",
        group_names=person.group_names(), questions=row["questions"], own_questions=row["alone"],
        feedback_questions=row["feedback_questions"],
    )
    Review.objects.create(form=form, step=c.PERSON_STEP, person=person, name=person.name, state=c.OPEN)
    for step, checker in enumerate(row["checkers"], 1):
        Review.objects.create(form=form, step=step, person=checker, name=checker.name)
    feedback.ask(form, row["givers"])
    return form


@transaction.atomic
def start(who, round_id, left_out, settled=False):
    """Copies the questions and the seniors for everybody not left out. Safe against a second press."""
    round = Round.objects.select_for_update().get(pk=round_id)
    if round.started_at:
        raise Refused("This evaluation has already started.")
    points = open_points()
    if any(point["stops"] for point in points):
        raise Refused("Some questions are not ready. They are listed on this page.")
    if round.together and evaluators.untranslated():
        raise Refused("Some questions have no Marathi words yet. They are listed on this page.")
    if points and not settled:
        raise Refused("Some questions have an open point. Settle them, or tick the box to start anyway.")
    rows = plan_all(round, left_out)
    if not rows:
        raise Refused("Nobody is in this evaluation.")
    bad = [row["person"].name for row in rows if row["problems"]]
    if bad:
        raise Refused("Put right or leave out: {}.".format(", ".join(bad[:10])))
    for row in rows:
        add_form(round, row)
    if round.together:
        forget_known_passwords(round)
    round.started_at = timezone.now()
    round.save()
    note(who, "evaluation started", round=round, people=len(rows), left_out=len(left_out))
    return len(rows)


def forget_known_passwords(round):
    """Whoever is evaluated may have set the password of an evaluator before. The first mail of the round brings a new one."""
    evaluated = Person.objects.filter(forms__round=round).select_related("user")
    names = {name for person in evaluated for name in (person.name, person.user.get_username() if person.user else "") if name}
    passwords.forget_those_of(names, Feedback.objects.filter(form__round=round).values("person_id"))


def not_in(round):
    """Active people without a form in a started round."""
    return Person.objects.filter(is_active=True).exclude(forms__round=round).order_by("name")


def must_be_running(round):
    if not round.is_open:
        raise Refused("This evaluation is not open.")


@transaction.atomic
def add_late(who, round, person):
    round = Round.objects.select_for_update().get(pk=round.pk)
    must_be_running(round)
    if round.together and round.feedback_over_at:
        raise Refused("Answers about others are over in this evaluation, so nobody can be added.")
    if Form.objects.filter(round=round, person=person).exists():
        raise Refused("{} is already in this evaluation.".format(person.name))
    row = plan(round, [Person.objects.select_related("level", "team").prefetch_related("memberships__group").get(pk=person.pk)])[0]
    if row["problems"]:
        raise Refused("{} {}.".format(person.name, "; ".join(row["problems"])))
    if round.together:
        feedback.named([row], round)
    form = add_form(round, row)
    if round.together:
        forget_known_passwords(round)
    if round.takes_feedback and not round.together:
        feedback.join(form)
    note(who, "person added to the evaluation", round=round, form=form, person=person)
    return form


def move_on(form):
    """Opens the next step that is not sent or skipped, or finishes the form."""
    reviews = list(form.reviews.order_by("step"))
    for review in reviews:
        if review.state in (c.SENT, c.SKIPPED):
            continue
        if review.state == c.WAITING:
            review.state = c.OPEN
            review.save()
        form.state = c.ANSWERING if review.step == c.PERSON_STEP else c.CHECKING
        form.papers = {}
        marks.settle(form)
        return form
    form.state = c.DONE
    marks.settle(form)
    form.papers = papers.for_forms([form], form.round)[form.id]
    form.save()
    return form


def hold(form_id):
    """The round first, then the form: the same order as saving an answer and closing."""
    Round.objects.select_for_update().get(forms=form_id)
    form = Form.objects.select_for_update().select_related("round").get(pk=form_id)
    must_be_running(form.round)
    return form


@transaction.atomic
def skip_answers(who, form_id, reason):
    """Goes on without the person's own answers, e.g. somebody on long leave. The seniors can still give marks."""
    form = hold(form_id)
    review = form.reviews.get(step=c.PERSON_STEP)
    if form.state == c.OUT or review.state != c.OPEN:
        raise Refused("This step is already over.")
    if not reason.strip():
        raise Refused("Write the reason.")
    review.answers.all().delete()
    review.state = c.SKIPPED
    review.save()
    note(who, "own answers skipped", round=form.round, form=form, person=review.person, reason=reason.strip())
    return move_on(form)


@transaction.atomic
def set_path(who, form_id, people, reason, by_hand=True):
    """Changes who checks a running form from here on; the last one is final. by_hand: for this form only, so a later
    change of the set-up is not offered for it.

    Steps already sent stay, in their order, at the front; to change one, open it again first. A senior who stays keeps
    unsent marks; those of a senior taken off are removed. Without any step left open the last sent step becomes final.
    """
    form = hold(form_id)
    if form.round.together:
        raise Refused("In this evaluation nobody checks step by step.")
    if form.state == c.OUT:
        raise Refused("This person is taken out of the evaluation.")
    if not reason.strip():
        raise Refused("Write the reason.")
    if len({person.id for person in people}) != len(people):
        raise Refused("The same person is there twice.")
    if any(person.id == form.person_id for person in people):
        raise Refused("Nobody checks their own form.")
    if len(people) > c.MAX_STEPS:
        raise Refused("A path can have at most {} steps.".format(c.MAX_STEPS))
    steps = list(form.reviews.filter(step__gt=c.PERSON_STEP).order_by("step"))
    sent = [review for review in steps if review.state == c.SENT]
    if [person.id for person in people[:len(sent)]] != [review.person_id for review in sent]:
        raise Refused("These steps were already sent and stay first: {}. Open one again to change it.".format(
            ", ".join(review.name for review in sent)))
    if [person.id for person in people] == [review.person_id for review in steps]:
        raise Refused("This is already the path.")
    left = [person for person in people[len(sent):] if not person.is_active]
    if left:
        raise Refused("{} is switched off on the staff list.".format(left[0].name))
    form.path_by_hand = by_hand
    before = [review.name for review in steps]
    have = {review.person_id: review for review in steps}
    wanted = {person.id for person in people}
    dropped = [review for review in steps if review.person_id not in wanted]
    removed = sum(review.answers.count() for review in dropped)
    for review in dropped:
        review.delete()
    # Two passes, because a step number is used once per form.
    for review in steps:
        if review.person_id in wanted:
            Review.objects.filter(pk=review.pk).update(step=review.step + 100)
    for step, person in enumerate(people, 1):
        review = have.get(person.id)
        if review is None:
            Review.objects.create(form=form, step=step, person=person, name=person.name)
        else:
            Review.objects.filter(pk=review.pk).update(step=step, state=c.SENT if review.state == c.SENT else c.WAITING)
    note(who, "checking path changed", round=form.round, form=form, before=before, after=[person.name for person in people],
         reason=reason.strip(), marks_removed=removed)
    return move_on(form)


def changed_paths(round):
    """Running forms whose path would be different today: [(form, [names now], [Person wanted])]. Steps already sent stay
    first. A form whose path the office changed by hand is left alone."""
    forms = list(round.forms.exclude(state__in=(c.OUT, c.DONE)).exclude(path_by_hand=True).prefetch_related("reviews__person"))
    people = Person.objects.filter(pk__in=[form.person_id for form in forms]).select_related("level", "team").prefetch_related(
        "memberships__group")
    rows = {row["person"].id: row for row in plan(round, list(people))}
    found = []
    for form in forms:
        now = [review for review in form.reviews.all() if review.step > c.PERSON_STEP]
        sent = [review.person for review in now if review.state == c.SENT]
        wanted = sent + [person for person in rows[form.person_id]["checkers"] if person not in sent]
        if [review.person_id for review in now] != [person.id for person in wanted]:
            found.append((form, [review.name for review in now], wanted))
    return found


def copy_of(review):
    return {"remark_person": review.remark_person, "remark_office": review.remark_office,
            "overall": str(review.overall) if review.overall is not None else "", "sent_at": review.sent_at.isoformat(),
            "answers": [{"code": row.code, "value": row.value, "na": row.not_applicable, "note": row.note}
                        for row in review.answers.all()]}


@transaction.atomic
def reopen(who, form_id, step, reason):
    """Opens a sent step again. What was sent is kept in the history; later steps wait and confirm their marks again."""
    form = hold(form_id)
    review = form.reviews.get(step=step)
    if review.state not in (c.SENT, c.SKIPPED):
        raise Refused("This step has not been sent.")
    if not reason.strip():
        raise Refused("Write the reason.")
    note(who, "opened again", round=form.round, form=form, person=review.person, step=step, reason=reason.strip(),
         sent=copy_of(review) if review.state == c.SENT else {})
    review.answers.update(locked_at=None)
    review.state, review.sent_at = c.OPEN, None
    review.save()
    for later in form.reviews.filter(step__gt=step).exclude(state=c.SKIPPED):
        if later.state == c.SENT:
            note(who, "has to be confirmed again", round=form.round, form=form, person=later.person, step=later.step,
                 reason=reason.strip(), sent=copy_of(later))
            later.answers.update(locked_at=None)
        later.state, later.sent_at = c.WAITING, None
        later.save()
    return move_on(form)


@transaction.atomic
def take_out(who, form_id, reason):
    form = hold(form_id)
    if not reason.strip():
        raise Refused("Write the reason.")
    form.state = c.OUT
    form.save()
    note(who, "taken out of the evaluation", round=form.round, form=form, person=form.person, reason=reason.strip())
    return form


@transaction.atomic
def put_back(who, form_id):
    form = hold(form_id)
    if form.state != c.OUT:
        raise Refused("This person is in the evaluation.")
    note(who, "put back into the evaluation", round=form.round, form=form, person=form.person)
    return move_on(form)


@transaction.atomic
def close(who, round_id):
    """Ends the round: nothing can be written any more, and every form gets its result from what was sent."""
    round = Round.objects.select_for_update().get(pk=round_id)
    must_be_running(round)
    round.closed_at = timezone.now()
    round.feedback_over_at = round.feedback_over_at or round.closed_at
    round.save()
    forms = list(round.forms.exclude(state=c.OUT).prefetch_related("reviews__answers"))
    for form_id, figures in papers.for_forms(forms, round).items():
        form = next(one for one in forms if one.id == form_id)
        form.papers = figures
        marks.settle(form, list(form.reviews.all()))
        feedback.settle(form)
    note(who, "evaluation closed", round=round, people=len(forms), finished=sum(form.state == c.DONE for form in forms))
    return round


@transaction.atomic
def open_again(who, round_id):
    round = Round.objects.select_for_update().get(pk=round_id)
    if not round.closed_at:
        raise Refused("This evaluation is not closed.")
    round.closed_at = round.results_at = None
    round.save()
    round.forms.exclude(state=c.DONE).update(papers={})
    round.forms.update(percent_360=None)
    round.links.update(result_mailed_at=None)
    note(who, "evaluation opened again", round=round)
    return round


@transaction.atomic
def show_results(who, round_id):
    round = Round.objects.select_for_update().get(pk=round_id)
    if not round.closed_at:
        raise Refused("Close the evaluation first.")
    if round.results_at:
        raise Refused("The results are already shown.")
    round.results_at = timezone.now()
    round.save()
    note(who, "results shown to staff", round=round)
    return round


@transaction.atomic
def hide_results(who, round_id):
    round = Round.objects.select_for_update().get(pk=round_id)
    round.results_at = None
    round.save()
    note(who, "results hidden from staff", round=round)
    return round


def steps_over(round):
    """{state: count} of the forms, for the progress line."""
    counts = {state: 0 for state, _ in c.FORM_STATES}
    for state in round.forms.values_list("state", flat=True):
        counts[state] += 1
    return counts
