"""The office's pages for a round: prepare, start, send links, follow, change one form, close and show the results."""

from collections import Counter

from django.contrib import messages
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Case, Count, Exists, OuterRef, ProtectedError, Q, When
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from appraisal import access
from appraisal import constants as c
from appraisal.forms import RoundForm
from appraisal.models import Access, Feedback, Form, Link, Part, Password, Person, Review, Round
from appraisal.office_people import NOT_YOURS, UPLOADS, office
from appraisal.services import evaluators, excel, feedback, mail, paths
from appraisal.services import rounds as round_service
from appraisal.services.answers import Refused
from appraisal.services.audit import note
from appraisal.words import day_words, guide_of
from helpers.financial_year import current_financial_year, financial_year_range
from notification.services import queue as jobs

EVALUATOR_ROWS = "appraisal_evaluator_rows"
UPLOADS.add(EVALUATOR_ROWS)


@access.office_page
@require_GET
def rounds(request, viewer):
    rows = [{"round": row, "counts": round_service.steps_over(row), "way": way_of(row)} for row in Round.objects.all()]
    return office(request, viewer, "rounds.html", {"rows": rows}, "rounds")


STEPS = ("Prepare and start", "Mail the links", "People answer", "Close the evaluation", "Show the results")


def way_of(round):
    """Where a round is: {"steps": [(name, "done", "now" or "later")], "next": what the office does now}."""
    sent = Link.objects.filter(round=round)
    until = round.answers_due if round.together else round.checks_due
    if not round.started_at:
        place, text = 0, "{}Put right what is marked, then press Start the evaluation.".format("Set who evaluates whom. " if round.together else "")
    elif round.is_open and not sent.filter(Q(mailed_at__isnull=False) | Q(opened_at__isnull=False)).exists():
        place, text = 1, "Nobody has the link yet. Press Mail the links."
    elif round.is_open and timezone.localdate() <= until:
        place, text = 2, "People fill in their forms until {}. Mail a reminder to those who are not ready. When everybody has sent, close the evaluation.".format(day_words(until, c.ENGLISH))
    elif round.is_open:
        place, text = 3, "The last day, {}, has passed. Close the evaluation, or give more days under Change days and text.".format(day_words(until, c.ENGLISH))
    elif not round.results_at:
        place, text = 4, "Look at the results first. Then press Show results to staff."
    elif not sent.filter(result_mailed_at__isnull=False).exists():
        place, text = 5, "Everybody can read their result. Mail them that it is ready."
    else:
        place, text = 5, "This evaluation is finished."
    return {"steps": [(name, "done" if at < place else "now" if at == place else "later") for at, name in enumerate(STEPS)], "next": text}


@access.office_page
@require_GET
def guide(request, viewer):
    """How to use all this: who does what, where and when. Starts with where the newest round is now."""
    newest = Round.objects.first()
    return office(request, viewer, "guide.html", {
        "round": newest, "way": way_of(newest) if newest else None, "least": newest.least if newest else c.LEAST_GIVERS, "wait": mail.REMIND_AGAIN_HOURS,
        "staff_steps": list(zip(guide_of(c.ENGLISH), guide_of(c.MARATHI))), "may_give": Access.objects.filter(level=c.FULL, user__is_active=True).select_related("user")}, "guide")


def new_round():
    """A round that starts with sensible days: two weeks to answer, two more to check, papers of the year so far."""
    year, today = current_financial_year(), timezone.localdate()
    first, last = financial_year_range(year)
    return Round(name="Yearly appraisal", year=year, answers_due=today + timezone.timedelta(days=14), checks_due=today + timezone.timedelta(days=28),
                 papers_from=first, papers_until=last)


@access.office_page
def round_edit(request, viewer, pk=None):
    found = get_object_or_404(Round, pk=pk) if pk else new_round()
    back = pk and sent_back(request, viewer, found)
    if back:
        return back
    if found.closed_at:
        messages.error(request, "This evaluation is closed.")
        return redirect("appraisal:round", pk=pk)
    form = RoundForm(request.POST or None, instance=found)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        note(viewer.name, "evaluation saved", round=saved if saved.started_at else None, name=str(saved), fields=sorted(form.changed_data))
        return redirect("appraisal:round", pk=saved.pk)
    return office(request, viewer, "round_edit.html", {"form": form, "round": found if pk else None}, "rounds")


def sent_back(request, viewer, round):
    """The way back for somebody who is evaluated in this round themselves, or None."""
    if not access.kept_from(viewer, round):
        return None
    messages.error(request, NOT_YOURS)
    return redirect("appraisal:rounds")


@access.office_page
@require_GET
def round_page(request, viewer, pk):
    round = get_object_or_404(Round, pk=pk)
    back = sent_back(request, viewer, round)
    if back:
        return back
    if not round.started_at:
        plan, points = round_service.plan_all(round), round_service.open_points() + (evaluators.untranslated() if round.together else [])
        given = who_gives(round, plan, access.own_entry(viewer))
        planned = {row["person"].pk for row in plan}
        return office(request, viewer, "round_plan.html", {
            "round": round, "way": way_of(round), "plan": plan, "given": given,
            "gone": [row["person"] for row in evaluators.table(round, access.own_entry(viewer)) if row["person"].pk not in planned] if round.together else [],
            "mine": any(row["is_mine"] for row in plan) and round.together, "no_entry": without_entry() if round.together else [], "topics": evaluators.english_topics() if round.together else [],
            "no_mail": [person for person, _ in given if not person.personal_email] if round.together else [], "few": sum(bool(row["few"]) for row in plan), "points": points, "stops": any(point["stops"] for point in points) or not plan,
            "to_settle": any(point["question"].to_settle for point in points),
            "bad": sum(bool(row["problems"]) for row in plan),
            "for_nobody": Part.objects.filter(is_active=True, audiences__isnull=True)}, "rounds")
    forms = list(round.forms.prefetch_related("reviews").order_by("name"))
    counts = round_service.steps_over(round)
    rows, today, me = [], timezone.localdate(), access.own_entry(viewer)
    # Count(filter=...) needs PostgreSQL 9.4; the server has 9.3.
    asked = {row["form"]: row for row in asked_on(round).order_by().values("form").annotate(asked=Count("id"), sent=Count(Case(When(state=c.SENT, then="id"))))}
    for form in forms:
        reviews = list(form.reviews.all())
        turn = next((review for review in reviews if review.state == c.OPEN), None) if form.state != c.OUT else None
        due = round.answers_due if turn and turn.step == c.PERSON_STEP else round.checks_due
        rows.append({"form": form, "turn": turn, "first": reviews[0], "late": bool(turn and round.is_open and today > due), "own": bool(turn and turn.step == c.PERSON_STEP),
                     "is_mine": bool(me and me.pk == form.person_id), "feedback": asked.get(form.pk),
                     "path": [review for review in reviews if review.step > c.PERSON_STEP]})
    # Of the viewer's own form not even a number: from one day to the next it would tell who has written.
    seen = [row["feedback"] for row in rows if row["feedback"] and not row["is_mine"]]
    for row in rows:
        row["short"] = round.together and form_counts(row) and not row["is_mine"] and (row["feedback"] or {"asked": 0})["asked"] < round.least
    links = link_rows(round, me) if round.is_open or round.results_at else []
    of_person = {row["person"].pk: row for row in links}
    for row in rows:
        row["link"] = of_person.pop(row["form"].person_id, None)
    total = {"asked": sum(row["asked"] for row in seen), "sent": sum(row["sent"] for row in seen), "without_own": any(row["is_mine"] for row in rows)}
    return office(request, viewer, "round.html", {
        "total": total, "close_text": close_text(round, total, rows), "near": no_whatsapp(viewer, round),
        "round": round, "way": way_of(round), "others": list(of_person.values()), "rows": rows, "counts": counts, "people": len(forms) - counts[c.OUT], "late": sum(row["late"] for row in rows),
        "links": links, "changed": round_service.changed_paths(round) if round.is_open else [],
        "not_in": round_service.not_in(round) if round.is_open else [], "sending": jobs.pending(mail.JOB_KEY).exists(), "password_choices": mail.PASSWORD_CHOICES,
        "remind": mail.people_for(mail.REMINDER, round).count() if round.is_open else 0}, "rounds")


def without_entry():
    """Logins that see every result and are on nobody's staff entry: if that person is evaluated, nothing hides their own form."""
    rows = User.objects.filter(is_active=True, appraisal_person__isnull=True)
    return rows.filter(appraisal_access__isnull=False).order_by("username")


def form_counts(row):
    return row["form"].state != c.OUT


def who_gives(round, plan, me):
    """Fills in who is asked about each person, by side, and returns [(Person, forms)], most first. Of the viewer's own row
    only a number is given, and not even that where the office names the evaluators. The forms leave it out, so nothing
    here tells who is asked about them."""
    given, names = Counter(), ((c.HIGHER, "Supervisor"), (c.SAME, "Colleagues")) if round.together else ((c.BELOW, c.GROUP_NAMES[c.BELOW]), (c.SAME, c.GROUP_NAMES[c.SAME]))
    for row in plan:
        row["is_mine"] = bool(me and me.pk == row["person"].pk)
        sides = [(name, [person for person, one in row["givers"] if one == side]) for side, name in names]
        row["sides"] = [] if row["is_mine"] else [pair for pair in sides if pair[1]]
        row["few"] = too_few(round, row) if row["feedback_questions"] and not (round.together and row["is_mine"]) else ""
        if round.together and row["is_mine"]:
            row["givers"] = []
        row["supervisors"], row["colleagues"] = (dict(row["sides"]).get(name, []) for _, name in names)
        if not row["is_mine"]:
            given.update(person for person, _ in row["givers"])
    return sorted(given.items(), key=lambda pair: (-pair[1], pair[0].name))


def too_few(round, row):
    """What the least number of givers does to this person's result, in words."""
    if len(row["givers"]) < round.least:
        return ("fewer than {} evaluators, so the report stays empty" if round.together else
                "fewer than {} colleagues, so the 360 result stays empty unless more give feedback").format(round.least)
    if not round.together and any(len(people) < round.least for _, people in row["sides"]):
        return "one side has fewer than {}, so all colleagues are put together".format(round.least)
    return ""


def asked_on(round):
    """Feedback that is still waited for or sent: nobody who stepped back, and nobody who checks that form by now."""
    checks = Review.objects.filter(form=OuterRef("form"), person=OuterRef("person"))
    return Feedback.objects.filter(~Exists(checks), form__round=round).exclude(form__state=c.OUT).exclude(state=c.DECLINED)


def close_text(round, total, rows=()):
    if round.together:
        return close_together(round, total, rows)
    text, left = "Nothing can be filled or marked after this. You can open it again.", total["asked"] - total["sent"]
    if not round.takes_feedback:
        return text
    text += " The feedback of colleagues ends for good: it stays closed also when you open the evaluation again."
    if not left:
        return text
    return "{} feedback{} of colleagues {} not sent yet and will not count{}. {}".format(
        left, "" if left == 1 else "s", "is" if left == 1 else "are", " (without your own form)" if total["without_own"] else "", text)


def close_together(round, total, rows):
    text, left = "Nothing can be filled after this.", total["asked"] - total["sent"]
    if not round.takes_feedback:
        return text + " The reports keep the answers from the first close."
    empty = sum(form_counts(row) and not row["is_mine"] and (row["feedback"] or {"sent": 0})["sent"] < round.least for row in rows)
    found = []
    if left:
        found.append("{} not sent yet and will not count.".format("1 answer about somebody is" if left == 1 else "{} answers about others are".format(left)))
    if empty:
        found.append("{} answers from fewer than {} people, so none of them show in the report.".format("1 person has" if empty == 1 else "{} people have".format(empty), round.least))
    if found and total["without_own"]:
        found.append("Your own form is not counted here.")
    return " ".join(found + [text, "Answers about others end for good: they stay closed also when you open the evaluation again."])


def no_whatsapp(viewer, round):
    """Whom the viewer gets no WhatsApp button for. Where they are evaluated by named people it is everybody, so that a
    missing button tells nothing."""
    me = access.own_entry(viewer)
    if round.together and me and round.forms.filter(person=me).exists():
        return set(Person.objects.values_list("pk", flat=True))
    return access.could_write_on(viewer)


def link_rows(round, me=None):
    """Everybody who needs a link, with what was mailed, opened and is missing. Evaluators need no form of their own, so
    somebody who is here only because of the viewer's form is left out: the list would name them."""
    people = mail.people_for(mail.RESULT if round.results_at else mail.LINK, round)
    if round.together and me:
        on_others = mail.open_feedback(round).exclude(form__person=me).values("person_id")
        people = people.filter(Q(pk__in=Review.objects.filter(form__round=round).values("person_id")) | Q(pk__in=on_others))
    have = {link.person_id: link for link in Link.objects.filter(round=round)}
    known = set(Password.objects.values_list("person_id", flat=True))
    return [{"person": person, "link": have.get(person.pk), "has_password": person.pk in known,
             "mailed": getattr(have.get(person.pk), "result_mailed_at" if round.results_at else "mailed_at", None)}
            for person in people.order_by("name")]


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
        raise Refused("This evaluation is not open.")
    if jobs.pending(mail.JOB_KEY).exists():
        raise Refused("Mails are still on their way. Wait until they have gone.")
    people = mail.people_for(kind, round).exclude(personal_email="")
    if choice != mail.NEW:
        people = people.exclude(pk__in=mail.have_it(kind, round))
    if not people:
        raise Refused("Everybody was reminded in the last {} hours.".format(mail.REMIND_AGAIN_HOURS) if kind == mail.REMINDER else
                      "There is nobody left to mail. Use a person's own page to send again.")
    mail.queue(viewer.user, kind, round, choice)
    note(viewer.name, "mails asked for", round=round, kind=kind, people=len(people), password=choice)
    if kind == mail.REMINDER:
        # No number: with the viewer's own form in it, it would tell how many have not written about them.
        return "The reminders are on their way."
    if round.together:
        return "The mails are on their way. Look again in a few minutes."  # no number either, see link_rows
    return "{} mails are on their way. Look again in a few minutes.".format(len(people))


@access.office_page
@require_POST
def round_act(request, viewer, pk):
    round, post = get_object_or_404(Round, pk=pk), request.POST
    back = sent_back(request, viewer, round)
    if back:
        return back
    acts = {
        "start": lambda: start(viewer, round, post),
        "close": lambda: round_service.close(viewer.name, pk) and "The evaluation is closed.",
        "open_again": lambda: round_service.open_again(viewer.name, pk) and "The evaluation is open again.",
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


def start(viewer, round, post):
    if access.evaluated_together(access.own_entry(viewer)).filter(pk=round.pk).exists():
        raise Refused(NOT_YOURS)
    left_out = {int(value) for value in post.getlist("left_out") if value.isdecimal()}
    return "Started for {} people. Nobody has been mailed yet.".format(round_service.start(viewer.name, round.pk, left_out, settled=post.get("settled") == "1"))


def remove(viewer, round):
    if round.started_at:
        raise Refused("An evaluation that has started is kept.")
    name = str(round)
    try:
        round.delete()
    except ProtectedError:
        raise Refused("Something is already noted for this evaluation, so it is kept.")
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


# ---------------------------------------------------------------- who evaluates whom

def prepared_or_back(request, viewer, pk):
    """(round, None), or (round, the way back) when nobody is named in this round or it has started."""
    round = get_object_or_404(Round, pk=pk)
    back = sent_back(request, viewer, round)
    if back:
        return round, back
    try:
        evaluators.being_prepared(round)
    except Refused as refusal:
        messages.error(request, str(refusal))
        return round, redirect("appraisal:round", pk=pk)
    return round, None


def to_table(pk):
    """Back to who evaluates whom, on the page of the round."""
    return redirect("{}#who".format(reverse("appraisal:round", args=[pk])))


@access.office_page
def evaluator_row(request, viewer, pk, person_pk=None):
    """Sets one person's supervisor and colleagues. Without person_pk the person is picked on the page too."""
    round, back = prepared_or_back(request, viewer, pk)
    if back:
        return back
    own, staff = access.own_entry(viewer), {one.pk: one for one in Person.objects.select_related("team", "level")}
    person = staff.get(int(person_pk)) if person_pk else None
    if person_pk and person is None:
        raise Http404
    if evaluators.is_own(person, own):
        messages.error(request, evaluators.NOT_YOUR_ROW)
        return to_table(pk)
    givers, problem = evaluators.givers_of(round), ""
    supervisors, colleagues = givers[person.pk] if person else ([], [])
    if request.method == "POST":
        picked = {name: [staff[int(value)] for value in request.POST.getlist(name) if value.isdecimal() and int(value) in staff] for name in ("person", "supervisor", "colleague")}
        person, supervisors, colleagues = person or next(iter(picked["person"]), None), picked["supervisor"][:1], picked["colleague"]
        try:
            if person is None:
                raise Refused("Pick who is evaluated.")
            if request.POST.get("act") == "remove":
                evaluators.remove(viewer.name, pk, person, own)
                messages.success(request, "{} is taken out of the table.".format(person.name))
            else:
                if not person_pk and person.pk in givers and not evaluators.is_own(person, own):
                    raise Refused("{} is already in the table. Use Change there.".format(person.name))
                evaluators.put(viewer.name, pk, person, supervisors[0] if supervisors else None, colleagues, own)
                messages.success(request, "Who evaluates {} is saved.".format(person.name))
            return to_table(pk)
        except Refused as refusal:
            problem = str(refusal)
    working = [one for one in staff.values() if one.is_active]
    return office(request, viewer, "evaluators_edit.html", {
        "round": round, "person": person, "is_new": not person_pk, "problem": problem, "most": c.MOST_EVALUATORS - 1,
        "supervisor": supervisors[0].pk if supervisors else None, "colleagues": [one.pk for one in colleagues if one.is_active] or [None] * 3,
        "can_be_added": [one for one in working if one.pk not in givers and not evaluators.is_own(one, own)],
        "can_evaluate": [one for one in working if not person_pk or one.pk != person.pk]}, "rounds")


@access.office_page
def evaluators_excel(request, viewer, pk):
    """Step 1 reads the file, step 2 shows every row and asks about unclear names, and only Save writes."""
    round, back = prepared_or_back(request, viewer, pk)
    if back:
        return back
    own, act = access.own_entry(viewer), request.POST.get("act")
    kept = request.session.pop(EVALUATOR_ROWS, None) or {}
    context = {"round": round, "keeps": EVALUATOR_ROWS, "most": c.MOST_EVALUATORS}
    rows, choices = kept.get("rows") if kept.get("round") == round.pk else None, {}
    try:
        if act == "save" and rows:
            choices = {name[5:]: value for name, value in request.POST.items() if name.startswith("pick:")}
            done, added = evaluators.save(viewer.name, pk, rows, choices, own)
            messages.success(request, "{} {} set{}.".format(done, "row is" if done == 1 else "rows are",
                                                            ", {} {} added to the staff list".format(added, "name" if added == 1 else "names") if added else ""))
            return to_table(pk)
        if act == "check" and request.FILES.get("file"):
            rows = None
            rows, context["unread"] = evaluators.read(request.FILES["file"])
        elif request.method == "POST":
            rows = None
            context["problem"] = "Pick the file first."
        else:
            rows = None
    except (excel.SheetProblem, Refused) as problem:
        context["problem"] = str(problem)
    if rows:
        try:
            plan, names = evaluators.check(round, rows, own, choices)
        except excel.SheetProblem as problem:
            context["problem"] = str(problem)
        else:
            request.session[EVALUATOR_ROWS] = {"round": round.pk, "rows": rows}
            actions = Counter(entry["action"] for entry in plan)
            context.update(plan=plan, names=names, bad=len(evaluators.stopped(plan)), mine=any(entry["is_mine"] for entry in plan),
                           adds=actions["add"], changes=actions["change"], same=actions["same"], to_save=sum(not entry["is_mine"] for entry in plan))
    return office(request, viewer, "evaluators_excel.html", context, "rounds")


@access.office_page
@require_GET
def evaluators_template(request, viewer, pk):
    round, back = prepared_or_back(request, viewer, pk)
    if back:
        return back
    note(viewer.name, "evaluators downloaded", name=str(round))
    return excel.download("who-evaluates-whom.xlsx", evaluators.template(round, access.own_entry(viewer)))


# ---------------------------------------------------------------- one form

def is_own(viewer, form):
    me = access.own_entry(viewer)
    return bool(me and me.pk == form.person_id)


def not_own(viewer, form):
    if is_own(viewer, form):
        raise Refused("This is your own form. Somebody else of the office has to do that.")


def form_or_404(key):
    return get_object_or_404(Form.objects.select_related("round", "person"), key=key)


@access.office_page
@require_GET
def form_page(request, viewer, key):
    """Where one form stands and its history. Answers and marks are on the result page, not here."""
    form = form_or_404(key)
    back = sent_back(request, viewer, form.round)
    if back:
        return back
    reviews = list(form.reviews.select_related("person").order_by("step"))
    checkers = [review for review in reviews if review.step > c.PERSON_STEP]
    is_mine = is_own(viewer, form)
    may_change = form.round.is_open and form.state != c.OUT and not is_mine
    return office(request, viewer, "form.html", {
        "form": form, "round": form.round, "roles": c.ROLES, "reviews": reviews, "sent": [review for review in checkers if review.state == c.SENT],
        "steps": ["person:{}".format(review.person_id) for review in checkers if review.state != c.SENT], "own": reviews[0], "checkers": checkers,
        "path_choices": [group for group in paths.choices(form.person_id) if group[0] == "A named person"],
        "events": form.events.all(), "is_mine": is_mine, "may_change": may_change,
        "colleagues": form.feedback.select_related("person").order_by("person__name") if not is_mine else [],
        "can_be_asked": can_be_asked(form) if may_change and form.round.takes_feedback and form.feedback_questions else [],
        "again": {review.pk for review in reviews if review.state in (c.SENT, c.SKIPPED)} if may_change else set()}, "rounds")


def can_be_asked(form):
    """People of the round who do not write on this form yet."""
    people = feedback.in_round(form.round).exclude(pk=form.person_id).exclude(pk__in=form.feedback.values("person_id"))
    return people.exclude(pk__in=form.reviews.values("person_id")).select_related("team", "level").order_by("name")


def role_of(form, post):
    """Supervisor or colleague where everybody is counted together; else the service works the side out."""
    if not form.round.together:
        return ""
    if post.get("role") not in c.ROLE_NAMES:
        raise Refused("Say whether they evaluate as supervisor or as colleague.")
    return post["role"]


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
    back = sent_back(request, viewer, form.round)
    if back:
        return back
    reason = post.get("reason", "")[:500]
    acts = {
        "path": lambda: round_service.set_path(viewer.name, form.pk, read_people(post, form), reason) and "The checking path is changed.",
        "reopen": lambda: round_service.reopen(viewer.name, form.pk, int(post.get("number") or 0), reason) and "The step is open again.",
        "skip": lambda: round_service.skip_answers(viewer.name, form.pk, reason) and "The form goes on without the person's own answers.",
        "out": lambda: round_service.take_out(viewer.name, form.pk, reason) and "{} is taken out of the evaluation.".format(form.name),
        "back": lambda: round_service.put_back(viewer.name, form.pk) and "{} is back in the evaluation.".format(form.name),
        "ask": lambda: feedback.add(viewer.name, form.pk, list(chosen_people(post)), role=role_of(form, post)) or "They are asked for feedback. Mail a reminder or the link next.",
        "unask": lambda: feedback.remove(viewer.name, form.pk, int(post.get("number") or 0)) or "This colleague is no longer asked.",
    }
    if post.get("act") not in acts or not (post.get("number") or "0").isdecimal():
        raise Http404
    try:
        not_own(viewer, form)
        messages.success(request, acts[post["act"]]())
    except (Refused, Review.DoesNotExist) as refusal:
        messages.error(request, str(refusal) or "This step is not there.")
    return redirect("appraisal:office_form", key=key)
