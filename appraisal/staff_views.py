"""Pages a member of staff uses: my tasks, the form with one question per screen, my result, and the mailed link."""

import json

from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from appraisal import access
from appraisal import constants as c
from appraisal.models import Link, Person, Review
from appraisal.services import answers, links, marks, papers, passwords
from appraisal.services.audit import note
from appraisal.words import MONTHS, WORDS, day_words

LANGUAGE = "appraisal_language"
BODY_LIMIT = 60000


def language_of(request, viewer=None):
    chosen = request.session.get(LANGUAGE)
    if chosen in WORDS:
        return chosen
    return viewer.person.language if viewer and viewer.person else c.ENGLISH


def page(request, template, context=None, viewer=None, status=200):
    language = language_of(request, viewer)
    context = dict(context or {}, w=WORDS[language], language=language, viewer=viewer)
    return render(request, template, context, status=status)


def body_of(request):
    """The JSON a page script posts. JSON bodies never reach request.POST, which the site writes to its log."""
    if len(request.body) > BODY_LIMIT:
        raise answers.Told("no_too_much")
    try:
        found = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        found = None
    if not isinstance(found, dict):
        raise answers.Told("no_unreadable")
    return found


def json_action(view):
    """Turns a refusal into a plain message for the page script."""
    def wrapped(request, *args, **kwargs):
        try:
            return JsonResponse(view(request, *args, **kwargs))
        except answers.Refused as refusal:
            viewer = access.viewer_of(request)
            return JsonResponse({"error": "refused", "name": refusal.name, "text": refusal.words(language_of(request, viewer)),
                                 "answers": newest(viewer, request, kwargs.get("key")) if refusal.name == "no_elsewhere" else None}, status=409)
    wrapped.__name__ = view.__name__
    return wrapped


def newest(viewer, request, key):
    """The stored answers of the form, after another page or phone changed one."""
    return {row.code: answer_data(row) for row in access.review_for(viewer, key).answers.all()}


# ---------------------------------------------------------------- my tasks

def progress(review):
    """(filled, all) for the line under a form's name."""
    questions = answers.questions_of(review)
    if review.step != c.PERSON_STEP:
        questions = [question for question in questions if answers.to_mark(question)]
    filled = {row.code for row in review.answers.all() if row.value or row.not_applicable}
    return sum(question["code"] in filled for question in questions), len(questions)


def task(review, words, language, today):
    done, total = progress(review) if review.state != c.SENT else (0, 0)
    due = review.form.round.answers_due if review.step == c.PERSON_STEP else review.form.round.checks_due
    return {
        "review": review, "done": done, "total": total, "sent": review.state == c.SENT, "waiting": review.state == c.WAITING,
        "late": review.state == c.OPEN and today > due,
        "line": (words["sent_on"].format(day=day_words(timezone.localtime(review.sent_at), language)) if review.sent_at else
                 words["done_of" if review.step == c.PERSON_STEP else "marked_of"].format(done=done, total=total)),
        "due": words["late" if today > due else "until"].format(day=day_words(due, language)),
        "button": words["start"] if not done else words["go_on"],
    }


@access.home_page
@require_GET
def home(request, viewer):
    """What this person has to do, own form first. Somebody of the office without a staff entry goes to the results."""
    if viewer.person is None:
        return redirect("appraisal:results")
    language = language_of(request, viewer)
    words, today = WORDS[language], timezone.localdate()
    reviews = list(access.my_reviews(viewer).exclude(state=c.SKIPPED).prefetch_related("answers").order_by("-form__round_id", "form__name"))
    own, others = [], []
    for review in reviews:
        entry = task(review, words, language, today)
        if review.step == c.PERSON_STEP:
            entry["checkers"] = list(review.form.reviews.filter(step__gt=c.PERSON_STEP).order_by("step").values_list("name", flat=True))
            own.append(entry)
        else:
            if review.state == c.WAITING:
                before = review.form.reviews.filter(state=c.OPEN).first()
                entry["line"] = (words["waiting_person"] if before is None or before.step == c.PERSON_STEP
                                 else words["waiting_step"].format(name=before.name))
            others.append(entry)
    others.sort(key=lambda entry: (entry["sent"], entry["waiting"], entry["review"].form.name.lower()))
    return page(request, "appraisal/tasks.html", {
        "own": own, "others": others, "old": access.old_forms(viewer), "notice": notice(own, language)}, viewer)


def notice(own, language):
    for entry in own:
        if not entry["sent"]:
            round = entry["review"].form.round
            return round.notice_mr or round.notice_en if language == c.MARATHI else round.notice_en
    return ""


@access.home_page
@require_POST
def choose_language(request, viewer):
    wanted = request.POST.get("language")
    if wanted in WORDS:
        request.session[LANGUAGE] = wanted
        if viewer.person and viewer.person.language != wanted:
            Person.objects.filter(pk=viewer.person.pk).update(language=wanted)
    back = request.POST.get("back", "")
    return redirect(back if back.startswith(reverse("appraisal:home")) and "//" not in back and "\\" not in back else "appraisal:home")


# ---------------------------------------------------------------- the form

PUBLIC = ("code", "part", "part_mr", "topic", "topic_mr", "title", "title_mr", "text", "text_mr", "kind", "options", "required", "na",
          "max_chars", "min", "max", "most", "match", "rules", "asked")


def question_for(question, checker):
    """What the page may know of a question. The person never gets the marks behind an answer."""
    found = {name: question[name] for name in PUBLIC}
    if not checker:
        found["options"] = [{name: option.get(name) for name in ("code", "en", "mr")} for option in question["options"]]
        found["ranks"] = ranks(question) if question["used"] else {}
        found["most"] = 0
    return found


def ranks(question):
    """{option code: place}: enough for "is above" and "is below", without the marks."""
    steps = sorted({option["points"] for option in question["options"]})
    return {option["code"]: steps.index(option["points"]) for option in question["options"]}


def questions_for(review):
    """Questions this writer can meet. The seniors-only ones are left out of the person's page entirely."""
    checker = review.step != c.PERSON_STEP
    used = {rule["source"] for question in review.form.questions for rule in question["rules"] if rule["test"] in ("gt", "gte", "lt", "lte")}
    return [question_for(dict(question, used=question["code"] in used), checker) for question in review.form.questions
            if checker or question["asked"] != c.CHECKERS_ONLY]


def answer_data(row):
    return {"value": row.value, "na": row.not_applicable, "note": row.note, "agreed": row.agreed, "locked": bool(row.locked_at), "saved": answers.stamp(row)}


def below_data(review):
    return {code: {"value": row.value, "note": row.note, "name": name} for code, (row, name) in answers.below_marks(review).items()}


def page_data(review, language):
    """Everything the page script needs, in one piece, so Next never waits for the network."""
    form, checker = review.form, review.step != c.PERSON_STEP
    own = answers.own_review(form) if checker else None
    found = {
        "checker": checker, "name": form.name, "language": language, "words": WORDS, "readOnly": review.state == c.SENT,
        "lockEach": form.round.lock_each, "questions": questions_for(review),
        "answers": {row.code: answer_data(row) for row in review.answers.all()},
        "noteLength": c.NOTE_LENGTH, "months": MONTHS,
        "urls": {"save": reverse("appraisal:save", args=[review.key]), "send": reverse("appraisal:send", args=[review.key]),
                 "end": reverse("appraisal:save_end", args=[review.key]), "keep": reverse("appraisal:keep", args=[review.key]),
                 "home": reverse("appraisal:home"), "language": reverse("appraisal:language")},
    }
    if checker:
        found["own"] = {row.code: {"value": row.value, "na": row.not_applicable} for row in own.answers.all()} if own and own.state == c.SENT else {}
        found["below"] = below_data(review)
        found["belowName"] = next(iter(found["below"].values()))["name"] if found["below"] else ""
        found["end"] = {"usesOverall": review.uses_overall, "overall": answers.plain(review.overall) if review.overall is not None else "",
                        "person": review.remark_person, "office": review.remark_office}
    return found


@access.task_page
@require_GET
def form(request, viewer, key):
    review = access.review_for(viewer, key)
    if review.opened_at is None and review.state == c.OPEN:
        Review.objects.filter(pk=review.pk, opened_at__isnull=True).update(opened_at=timezone.now())
    language = language_of(request, viewer)
    figures = papers.for_forms([review.form], review.form.round)[review.form_id] if review.step != c.PERSON_STEP else None
    return page(request, "appraisal/form.html", {
        "review": review, "form": review.form, "checker": review.step != c.PERSON_STEP, "data": page_data(review, language),
        "papers": paper_lines(figures, language) if figures else None}, viewer)


def paper_lines(figures, language):
    """The figures of rejected papers as ready lines, or one line that says why there are none."""
    words = WORDS[language]
    if not figures.get("known"):
        return {"none": words["papers_unknown"]}
    if figures.get("nothing_checked") or not (figures["challans"] or figures["agreements"]):
        return {"none": words["papers_none"]}
    since = max(figures["since"], figures["checked_since"])
    day = timezone.datetime.strptime(since, "%Y-%m-%d").date()
    return {
        "rows": [(words[name], words["x_of_y"].format(x=figures[name + "_back"], y=figures[name])) for name in ("challans", "agreements")],
        "reasons": figures["reasons"], "since": words["papers_since"].format(day=day_words(day, language)),
    }


@access.task_page
@require_POST
@json_action
def save(request, viewer, key):
    review, sent = access.review_for(viewer, key), body_of(request)
    row = answers.save(review.pk, str(sent.get("code", "")), sent.get("value", ""), not_applicable=sent.get("na") is True,
                       remark=sent.get("note", ""), agreed=sent.get("agreed") is True, lock=sent.get("lock") is True,
                       base=str(sent["base"]) if "base" in sent else None)
    return {"answer": answer_data(row) if row else None}


@access.task_page
@require_POST
@json_action
def save_end(request, viewer, key):
    review, sent = access.review_for(viewer, key), body_of(request)
    answers.save_end(review.pk, sent.get("usesOverall") is True, sent.get("overall", ""), sent.get("person", ""), sent.get("office", ""))
    return {"saved": True}


@access.task_page
@require_POST
@json_action
def keep(request, viewer, key):
    review = access.review_for(viewer, key)
    answers.keep_marks(review.pk)
    return {"answers": {row.code: answer_data(row) for row in Review.objects.get(pk=review.pk).answers.all()}}


@access.task_page
@require_POST
@json_action
def send(request, viewer, key):
    review = access.review_for(viewer, key)
    seen = body_of(request).get("seen")
    answers.send(review.pk, seen if isinstance(seen, dict) else None)
    following = None
    if review.step != c.PERSON_STEP:
        following = access.my_reviews(viewer).filter(state=c.OPEN, step__gt=c.PERSON_STEP).order_by("form__name").first()
    return {"next": {"name": following.form.name, "url": reverse("appraisal:form", args=[following.key])} if following else None}


# ---------------------------------------------------------------- my result

def value_words(question, value, language, not_applicable=False):
    """An answer in words: the picked option, a date as people write it, or the text itself."""
    if not_applicable:
        return WORDS[language]["not_applied"]
    if question["kind"] in c.PICK_KINDS:
        for option in question["options"]:
            if option["code"] == value:
                return option.get(language) or option["en"]
    if question["kind"] == c.DATE and value:
        return day_words(timezone.datetime.strptime(value, "%Y-%m-%d").date(), language)
    return value


def said(question, name, language):
    return question[name + "_mr"] if language == c.MARATHI and question[name + "_mr"] else question[name]


@access.task_page
def my_result(request, viewer, key):
    """A form of a round that is over, only to read: the answers, and once results are shown the final marks and the
    remarks meant for the person. Who gave which mark is not shown here."""
    form = access.old_forms(viewer).filter(key=key).first()
    if form is None:
        raise Http404
    shown = bool(form.round.results_at)
    if shown and request.method == "POST":
        text = answers.clean(request.POST.get("reply")).strip()[:c.NOTE_LENGTH]
        if text and not form.reply:
            form.reply = text
            form.save(update_fields=["reply"])
        return redirect("appraisal:my_result", key=form.key)
    if shown and form.seen_at is None:
        form.seen_at = timezone.now()
        form.save(update_fields=["seen_at"])
    language = language_of(request, viewer)
    reviews = list(form.reviews.prefetch_related("answers"))
    own, _ = marks.deciding(form, reviews)
    final = marks.final_marks(form, reviews) if shown else {}
    mine = {row.code: row for row in own.answers.all()} if own and own.state == c.SENT else {}
    rows = []
    for question in form.questions:
        code = question["code"]
        if question["asked"] == c.CHECKERS_ONLY or (code not in mine and code not in final):
            continue
        row = mine.get(code)
        rows.append({
            "title": said(question, "title", language),
            "own": value_words(question, row.value, language, row.not_applicable) if row else "",
            "mark": answers.plain(final[code][0]) if code in final and question["scored"] else "", "most": "{:g}".format(question["most"])})
    remarks = [row.remark_person for row in reviews if shown and row.step > c.PERSON_STEP and row.state == c.SENT and row.remark_person]
    return page(request, "appraisal/my_result.html", {"form": form, "shown": shown, "rows": rows, "hidden": any(question["asked"] == c.CHECKERS_ONLY and question["code"] in final for question in form.questions),
        "remarks": remarks, "limit": c.NOTE_LENGTH}, viewer)


# ---------------------------------------------------------------- the personal link and its password

def open_link(request):
    """GET: the page that reads the part after "#". POST (by its script): checks it and says where to go."""
    if request.method != "POST":
        return access.private(page(request, "appraisal/open.html"))
    try:
        link = links.find(body_of(request).get("token"))
    except answers.Refused:
        link = None
    if link is None:
        return access.private(JsonResponse({"error": "bad_link"}, status=404))
    viewer = access.viewer_of(request)
    if request.user.is_authenticated:
        own = bool(viewer.person and viewer.person.pk == link.person_id)
        return access.private(JsonResponse({"go": reverse("appraisal:home")} if own else {"error": "other_user"}, status=200 if own else 409))
    request.session[LANGUAGE] = link.person.language
    if viewer and viewer.person.pk == link.person_id:
        return access.private(JsonResponse({"go": reverse("appraisal:home")}))
    request.session.pop(access.SESSION, None)
    request.session[access.PENDING] = {"link": link.pk, "serial": link.serial}
    return access.private(JsonResponse({"go": reverse("appraisal:password")}))


@sensitive_post_parameters()
def password(request):
    """Asks for the password the office mailed. Nothing of the person but the name shows before it is right."""
    link = access.waiting_link(request)
    if link is None:
        return access.private(redirect("appraisal:home"))
    message = ""
    if request.method == "POST":
        if passwords.is_stopped(link.person):
            message = "password_stopped"
        elif passwords.is_right(link.person, request.POST.get("password")):
            access.enter(request, link)
            note(link.person.name, "opened with link and password", round=link.round, person=link.person)
            Link.objects.filter(pk=link.pk).update(opened_at=timezone.now())
            return access.private(redirect("appraisal:home"))
        else:
            message = "password_stopped" if passwords.is_stopped(link.person) else "password_wrong"
    language = language_of(request)
    return access.private(page(request, "appraisal/password.html", {
        "name": link.person.name, "message": WORDS[language].get(message, ""), "has_login": bool(link.person.user_id)}))


@require_POST
def leave(request):
    """Ends a visit on this phone. The link has to be opened again."""
    for name in (access.SESSION, access.PENDING):
        request.session.pop(name, None)
    request.session.cycle_key()
    return access.private(page(request, "appraisal/left.html"))
