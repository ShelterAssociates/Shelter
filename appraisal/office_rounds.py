"""The office's pages for a round: prepare, start, send links, follow, change one form, close and show the results."""

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from appraisal import access
from appraisal import constants as c
from appraisal.forms import RoundForm
from appraisal.models import Form, Link, Part, Password, Person, Review, Round
from appraisal.office_people import office
from appraisal.services import mail, paths
from appraisal.services import rounds as round_service
from appraisal.services.answers import Refused
from appraisal.services.audit import note
from helpers.financial_year import current_financial_year, financial_year_range
from notification.services import queue as jobs


@access.office_page
@require_GET
def rounds(request, viewer):
    rows = [{"round": row, "counts": round_service.steps_over(row)} for row in Round.objects.all()]
    return office(request, viewer, "rounds.html", {"rows": rows}, "rounds")


def new_round():
    """A round that starts with sensible days: two weeks to answer, two more to check, papers of the year so far."""
    year, today = current_financial_year(), timezone.localdate()
    first, last = financial_year_range(year)
    return Round(name="Yearly appraisal", year=year, answers_due=today + timezone.timedelta(days=14), checks_due=today + timezone.timedelta(days=28),
                 papers_from=first, papers_until=last)


@access.office_page
def round_edit(request, viewer, pk=None):
    found = get_object_or_404(Round, pk=pk) if pk else new_round()
    if found.closed_at:
        messages.error(request, "This round is closed.")
        return redirect("appraisal:round", pk=pk)
    form = RoundForm(request.POST or None, instance=found)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        note(viewer.name, "round saved", round=saved if saved.started_at else None, name=str(saved), fields=sorted(form.changed_data))
        return redirect("appraisal:round", pk=saved.pk)
    return office(request, viewer, "round_edit.html", {"form": form, "round": found if pk else None}, "rounds")


@access.office_page
@require_GET
def round_page(request, viewer, pk):
    round = get_object_or_404(Round, pk=pk)
    if not round.started_at:
        plan, points = round_service.plan(round), round_service.open_points()
        return office(request, viewer, "round_plan.html", {
            "round": round, "plan": plan, "points": points, "stops": any(point["stops"] for point in points) or not plan,
            "bad": sum(bool(row["problems"]) for row in plan),
            "for_nobody": Part.objects.filter(is_active=True, audiences__isnull=True)}, "rounds")
    forms = list(round.forms.prefetch_related("reviews").order_by("name"))
    counts = round_service.steps_over(round)
    rows, today = [], timezone.localdate()
    for form in forms:
        reviews = list(form.reviews.all())
        turn = next((review for review in reviews if review.state == c.OPEN), None) if form.state != c.OUT else None
        due = round.answers_due if turn and turn.step == c.PERSON_STEP else round.checks_due
        rows.append({"form": form, "turn": turn, "late": bool(turn and round.is_open and today > due), "own": bool(turn and turn.step == c.PERSON_STEP),
                     "path": [review for review in reviews if review.step > c.PERSON_STEP]})
    return office(request, viewer, "round.html", {
        "round": round, "rows": rows, "counts": counts, "people": len(forms) - counts[c.OUT], "late": sum(row["late"] for row in rows),
        "links": link_rows(round) if round.is_open or round.results_at else [], "changed": round_service.changed_paths(round) if round.is_open else [],
        "not_in": round_service.not_in(round) if round.is_open else [], "sending": jobs.pending(mail.JOB_KEY).exists(), "password_choices": mail.PASSWORD_CHOICES,
        "remind": mail.people_for(mail.REMINDER, round).count() if round.is_open else 0}, "rounds")


def link_rows(round):
    """Everybody who needs a link, with what was mailed, opened and is missing."""
    have = {link.person_id: link for link in Link.objects.filter(round=round)}
    known = set(Password.objects.values_list("person_id", flat=True))
    return [{"person": person, "link": have.get(person.pk), "has_password": person.pk in known,
             "mailed": getattr(have.get(person.pk), "result_mailed_at" if round.results_at else "mailed_at", None)}
            for person in mail.people_for(mail.RESULT if round.results_at else mail.LINK, round).order_by("name")]


def chosen_people(post):
    return Person.objects.filter(pk__in=[int(value) for value in post.getlist("person") if value.isdecimal()])


def send_mails(viewer, round, post):
    """Queues the mails; the queue sends them one by one within two minutes."""
    kind, choice = post.get("kind"), post.get("password", mail.MISSING)
    if kind not in (mail.LINK, mail.REMINDER, mail.RESULT) or choice not in dict(mail.PASSWORD_CHOICES):
        raise Http404
    if kind == mail.RESULT and not round.results_at:
        raise Refused("Show the results first.")
    if kind != mail.RESULT and not round.is_open:
        raise Refused("This round is not open.")
    if jobs.pending(mail.JOB_KEY).exists():
        raise Refused("Mails are still on their way. Wait until they have gone.")
    people = mail.people_for(kind, round).exclude(personal_email="")
    if choice != mail.NEW:
        people = people.exclude(pk__in=mail.have_it(kind, round))
    if not people:
        raise Refused("Everybody was reminded in the last {} hours.".format(mail.REMIND_AGAIN_HOURS) if kind == mail.REMINDER else
                      "There is nobody left to mail. Use a person's own page to send again.")
    mail.queue(viewer.user, kind, round, people, choice)
    note(viewer.name, "mails asked for", round=round, kind=kind, people=len(people), password=choice)
    return "{} mails are on their way. Look again in a few minutes.".format(len(people))


@access.office_page
@require_POST
def round_act(request, viewer, pk):
    round, post = get_object_or_404(Round, pk=pk), request.POST
    acts = {
        "start": lambda: "Started for {} people. Nobody has been mailed yet.".format(
            round_service.start(viewer.name, pk, {int(value) for value in post.getlist("left_out") if value.isdecimal()}, settled=post.get("settled") == "1")),
        "close": lambda: round_service.close(viewer.name, pk) and "The round is closed.",
        "open_again": lambda: round_service.open_again(viewer.name, pk) and "The round is open again.",
        "show": lambda: round_service.show_results(viewer.name, pk) and "Everybody can read their result now.",
        "hide": lambda: round_service.hide_results(viewer.name, pk) and "The results are hidden again.",
        "mail": lambda: send_mails(viewer, round, post),
        "add": lambda: add_people(viewer, round, post),
        "apply_paths": lambda: apply_paths(viewer, round, post),
        "delete": lambda: remove(viewer, round),
    }
    if post.get("act") not in acts:
        raise Http404
    try:
        messages.success(request, acts[post["act"]]())
    except Refused as refusal:
        messages.error(request, str(refusal))
    return redirect("appraisal:rounds") if not Round.objects.filter(pk=pk).exists() else redirect("appraisal:round", pk=pk)


def remove(viewer, round):
    if round.started_at:
        raise Refused("A round that has started is kept.")
    name = str(round)
    round.delete()
    return "{} is removed.".format(name)


def add_people(viewer, round, post):
    people = list(chosen_people(post))
    if not people:
        raise Refused("Pick somebody first.")
    for person in people:
        round_service.add_late(viewer.name, round, person)
    return "{} added. Send the link next.".format(", ".join(person.name for person in people))


@transaction.atomic
def apply_paths(viewer, round, post):
    """Gives the picked running forms the checking path the set-up has today: all of them or none."""
    wanted = set(post.getlist("form"))
    done = 0
    for form, _, people in round_service.changed_paths(round):
        if form.key in wanted:
            not_own(viewer, form)
            round_service.set_path(viewer.name, form.pk, people, "Changed in the set-up", by_hand=False)
            done += 1
    if not done:
        raise Refused("Pick a form first.")
    return "The checking path of {} forms is changed.".format(done)


# ---------------------------------------------------------------- one form

def not_own(viewer, form):
    if viewer.person and viewer.person.pk == form.person_id:
        raise Refused("This is your own form. Somebody else of the office has to do that.")


def form_or_404(key):
    return get_object_or_404(Form.objects.select_related("round", "person"), key=key)


@access.office_page
@require_GET
def form_page(request, viewer, key):
    """Where one form stands and its history. Answers and marks are on the result page, not here."""
    form = form_or_404(key)
    reviews = list(form.reviews.select_related("person").order_by("step"))
    checkers = [review for review in reviews if review.step > c.PERSON_STEP]
    is_mine = bool(viewer.person and viewer.person.pk == form.person_id)
    may_change = form.round.is_open and form.state != c.OUT and not is_mine
    return office(request, viewer, "form.html", {
        "form": form, "round": form.round, "reviews": reviews, "sent": [review for review in checkers if review.state == c.SENT],
        "steps": ["person:{}".format(review.person_id) for review in checkers if review.state != c.SENT], "own": reviews[0], "checkers": checkers,
        "path_choices": [group for group in paths.choices(form.person_id) if group[0] == "A named person"],
        "events": form.events.all(), "is_mine": is_mine,
        "again": {review.pk for review in reviews if review.state in (c.SENT, c.SKIPPED)} if may_change else set()}, "rounds")


def read_people(post, form):
    """The seniors picked on the page after the steps already sent."""
    sent = list(form.reviews.filter(step__gt=c.PERSON_STEP, state=c.SENT).order_by("step").values_list("person_id", flat=True))
    wanted = sent + [int(value.partition(":")[2]) for value in post.getlist("step") if value.startswith("person:") and value[7:].isdecimal()]
    people = {person.pk: person for person in Person.objects.filter(pk__in=wanted)}
    return [people[one] for one in wanted if one in people]


@access.office_page
@require_POST
def form_act(request, viewer, key):
    form, post = form_or_404(key), request.POST
    reason = post.get("reason", "")[:500]
    acts = {
        "path": lambda: round_service.set_path(viewer.name, form.pk, read_people(post, form), reason) and "The checking path is changed.",
        "reopen": lambda: round_service.reopen(viewer.name, form.pk, int(post.get("number") or 0), reason) and "The step is open again.",
        "skip": lambda: round_service.skip_answers(viewer.name, form.pk, reason) and "The form goes on without the person's own answers.",
        "out": lambda: round_service.take_out(viewer.name, form.pk, reason) and "{} is taken out of the round.".format(form.name),
        "back": lambda: round_service.put_back(viewer.name, form.pk) and "{} is back in the round.".format(form.name),
    }
    if post.get("act") not in acts or not (post.get("number") or "0").isdecimal():
        raise Http404
    try:
        not_own(viewer, form)
        messages.success(request, acts[post["act"]]())
    except (Refused, Review.DoesNotExist) as refusal:
        messages.error(request, str(refusal) or "This step is not there.")
    return redirect("appraisal:office_form", key=key)
