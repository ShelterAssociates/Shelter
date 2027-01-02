"""Pages a member of staff uses: my tasks, the form with one question per screen, 360 feedback, my result, and the mailed link."""

import json

from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from appraisal import access
from appraisal import constants as c
from appraisal.models import Feedback, FeedbackAnswer, Form, Link, Person, Review, Round
from appraisal.services import answers, feedback, links, marks, papers, passwords
from appraisal.services.audit import note
from appraisal.words import MONTHS, WORDS, day_words, guide_of, words_for

LANGUAGE = "appraisal_language"
BODY_LIMIT = 60000


def language_of(request, viewer=None):
    chosen = request.session.get(LANGUAGE)
    if chosen in WORDS:
        return chosen
    return viewer.person.language if viewer and viewer.person else c.ENGLISH


def offered(forms, language):
    """[(code, name)] to choose from: an optional language only where every question of a form has it, or while it is in
    use. forms: the questions of each form on the page."""
    return [(code, name) for code, name in c.LANGUAGES if code in c.NEEDED_LANGUAGES or code == language
            or any(questions and all(question.get("title_" + code) for question in questions) for questions in forms)]


def page(request, template, context=None, viewer=None, status=200, together=False, forms=()):
    language = language_of(request, viewer)
    context = dict(context or {}, w=words_for(language, together), language=language, languages=offered(forms, language), viewer=viewer)
    return render(request, template, context, status=status)


def body_of(request):
    """The JSON a page script posts. JSON bodies never reach request.POST, which the site writes to its log."""
    if len(request.body) > BODY_LIMIT:
        raise answers.Told("no_too_much")
    try:
        found = json.loads(request.body.decode("utf-8"))
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        raise answers.Told("no_unreadable")
    return found


def json_action(view, mine=access.review_for):
    """Turns a refusal into a plain message for the page script. mine: finds what this viewer writes by its key."""
    def wrapped(request, *args, **kwargs):
        try:
            return JsonResponse(view(request, *args, **kwargs))
        except answers.Refused as refusal:
            viewer = access.viewer_of(request)
            return JsonResponse({"error": "refused", "name": refusal.name, "text": refusal.words(language_of(request, viewer)),
                                 "answers": newest(mine(viewer, kwargs.get("key"))) if refusal.name == "no_elsewhere" else None}, status=409)
    wrapped.__name__ = view.__name__
    return wrapped


def feedback_action(view):
    return json_action(view, access.feedback_for)


def newest(writing):
    """The stored answers of a review or feedback, after another page or phone changed one."""
    return {row.code: answer_data(row) for row in writing.answers.all()}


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


def feedback_task(row, language, today):
    words = words_for(language, row.form.round.together)
    questions, due = feedback.questions_of(row), row.form.round.answers_due
    filled = {one.code for one in row.answers.all() if one.value or one.not_applicable}
    done, sent = sum(question["code"] in filled for question in questions), row.state == c.SENT
    return {
        "row": row, "sent": sent, "side": side_words(row, words), "late": not sent and today > due,
        "line": words["sent_on"].format(day=day_words(timezone.localtime(row.sent_at), language)) if sent else
                words["done_of"].format(done=done, total=len(questions)),
        "due": words["late" if today > due else "until"].format(day=day_words(due, language)), "button": words["go_on" if done else "start"],
    }


def side_words(row, words):
    """Where the person stands towards this giver. Left out where everybody is counted together: the role matters to nobody."""
    return row.form.designation if row.form.round.together else words["side_" + row.side]


def feedback_lines(rounds, language):
    """What to know before writing about somebody, and how few people can be that are still shown, in any of these rounds."""
    if not rounds:
        return []
    words = words_for(language, rounds[0].together)
    least = min(round.least for round in rounds)
    two = [words["feedback_two"]] if least == c.LEAST_TOGETHER and "feedback_two" in words else []
    return [words["feedback_name"], words["feedback_groups"].format(n=least)] + two + [words["feedback_texts"], words["feedback_office"]]


def own_lines(round, language):
    """What to know before the own form of a round without seniors: who reads it, then what the office wrote itself."""
    words, text = words_for(language, True), notice_of(round, language)
    standard = text in (c.NOTICE_EN, c.NOTICE_MR, words["notice"])
    return [words["own_read"]] + ([] if standard or not text else [text]) + [words["feedback_office"]]


def choices_of(viewer):
    """[(round, forms to pick from, how many more may be picked)] of the open rounds, without those with nobody left."""
    found = []
    for round in Round.objects.filter(started_at__isnull=False, closed_at__isnull=True, feedback_on=True, feedback_choose=True) if viewer.person else ():
        more = c.MOST_CHOSEN - feedback.chosen_by(round, viewer.person).count()
        forms = feedback.may_choose(round, viewer.person) if more > 0 else Form.objects.none()
        if forms.exists():
            found.append((round, forms, more))
    return found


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
            round = review.form.round
            entry["lines"] = own_lines(round, language) if round.together else []
            entry["checkers"] = list(review.form.reviews.filter(step__gt=c.PERSON_STEP).order_by("step").values_list("name", flat=True))
            # Who declined still counts, and who came by themselves does not: a changing number would tell something.
            asked = review.form.feedback.exclude(chosen_by=c.BY_SELF).count()
            entry["asked"] = words_for(language, round.together)["feedback_asked"].format(n=asked) if asked else ""
            own.append(entry)
        else:
            if review.state == c.WAITING:
                before = review.form.reviews.filter(state=c.OPEN).first()
                entry["line"] = (words["waiting_person"] if before is None or before.step == c.PERSON_STEP
                                 else words["waiting_step"].format(name=before.name))
            others.append(entry)
    others.sort(key=lambda entry: (entry["sent"], entry["waiting"], entry["review"].form.name.lower()))
    rows = access.my_feedback(viewer).exclude(state=c.DECLINED).prefetch_related("answers").order_by("-form__round_id", "form__name")
    written = sorted((feedback_task(row, language, today) for row in rows), key=lambda entry: entry["sent"])
    colleagues, evaluations = ([entry for entry in written if entry["row"].form.round.together == together] for together in (False, True))
    colleague_lines, evaluation_lines = (feedback_lines([entry["row"].form.round for entry in entries if not entry["sent"]], language) for entries in (colleagues, evaluations))
    return page(request, "appraisal/tasks.html", {
        "own": own, "guide": guide_of(language, bool(own)), "others": others, "old": access.old_forms(viewer), "notice": notice(own, language), "colleagues": colleagues, "colleague_lines": colleague_lines,
        "evaluations": evaluations, "evaluation_lines": evaluation_lines, "evaluation_words": words_for(language, True), "may_choose": bool(choices_of(viewer))},
        viewer, forms=[questions_met(review) for review in reviews] + [entry["row"].form.feedback_questions for entry in written])


def notice_of(round, language):
    """The office's text in this language. In one it has no field for: the standard text, or else the English one."""
    text = getattr(round, "notice_" + language, None)
    if text is None and round.notice_en == c.NOTICE_EN:
        return WORDS[language]["notice"]
    return text or round.notice_en


def notice(own, language):
    return next((notice_of(entry["review"].form.round, language) for entry in own if not entry["sent"] and not entry["lines"]), "")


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

PUBLIC = ("code", "kind", "options", "required", "na", "max_chars", "min", "max", "most", "match", "rules", "asked")
SAID = ("part", "topic", "title", "text")
CODES = tuple(code for code, _ in c.LANGUAGES)


def question_for(question, checker):
    """What the page may know of a question. The person never gets the marks behind an answer."""
    found = {name: question[name] for name in PUBLIC + SAID}
    found.update({name + "_" + code: question.get(name + "_" + code, "") for name in SAID for code in CODES if code != c.ENGLISH})
    if not checker:
        found["options"] = [{name: option.get(name) for name in ("code",) + CODES} for option in question["options"]]
        found["ranks"] = ranks(question) if question["used"] else {}
        found["most"] = 0
    return found


def ranks(question):
    """{option code: place}: enough for "is above" and "is below", without the marks."""
    steps = sorted({option["points"] for option in question["options"]})
    return {option["code"]: steps.index(option["points"]) for option in question["options"]}


def questions_met(review):
    """The questions of a form as this writer can meet them."""
    return [question for question in review.form.questions if review.step != c.PERSON_STEP or question["asked"] != c.CHECKERS_ONLY]


def questions_for(questions, checker):
    """Questions this writer can meet. The seniors-only ones are left out of the person's page entirely."""
    used = {rule["source"] for question in questions for rule in question["rules"] if rule["test"] in ("gt", "gte", "lt", "lte")}
    return [question_for(dict(question, used=question["code"] in used), checker) for question in questions
            if checker or question["asked"] != c.CHECKERS_ONLY]


def answer_data(row):
    found = {"value": row.value, "na": row.not_applicable, "note": row.note, "agreed": False, "locked": False, "saved": answers.stamp(row)}
    if not isinstance(row, FeedbackAnswer):
        found.update(agreed=row.agreed, locked=bool(row.locked_at))
    return found


def below_data(review):
    return {code: {"value": row.value, "note": row.note, "name": name} for code, (row, name) in answers.below_marks(review).items()}


def script_words(language, questions, round):
    """The languages the page script offers, and the words of each."""
    languages = offered([questions], language)
    return {"language": language, "languages": languages, "words": {code: words_for(code, round.together) for code, _ in languages}, "months": MONTHS, "together": round.together}


def page_data(review, language):
    """Everything the page script needs, in one piece, so Next never waits for the network."""
    form, checker = review.form, review.step != c.PERSON_STEP
    own = answers.own_review(form) if checker else None
    found = {
        "checker": checker, "name": form.name, "readOnly": review.state == c.SENT,
        "lockEach": form.round.lock_each, "questions": questions_for(form.questions, checker),
        "answers": {row.code: answer_data(row) for row in review.answers.all()},
        "noteLength": c.NOTE_LENGTH,
        "urls": {"save": reverse("appraisal:save", args=[review.key]), "send": reverse("appraisal:send", args=[review.key]),
                 "end": reverse("appraisal:save_end", args=[review.key]), "keep": reverse("appraisal:keep", args=[review.key]),
                 "home": reverse("appraisal:home"), "language": reverse("appraisal:language")},
    }
    found.update(script_words(language, questions_met(review), form.round))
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
        "papers": paper_lines(figures, language) if figures else None}, viewer, together=review.form.round.together)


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


# ---------------------------------------------------------------- 360 feedback

def feedback_data(row, language):
    """What the page script needs for feedback: this giver's own answers, and nothing anybody else wrote."""
    found = {
        "checker": False, "rater": True, "name": row.form.name, "readOnly": False,
        "lockEach": False, "questions": questions_for(row.form.feedback_questions, False),
        "answers": {one.code: answer_data(one) for one in row.answers.all()}, "noteLength": c.NOTE_LENGTH,
        "urls": {"save": reverse("appraisal:feedback_save", args=[row.key]), "send": reverse("appraisal:feedback_send", args=[row.key]),
                 "end": reverse("appraisal:feedback_end", args=[row.key]), "home": reverse("appraisal:home"), "language": reverse("appraisal:language")},
    }
    if not row.form.round.together:
        found["end"] = {"good": row.good, "better": row.better}
    return dict(found, **script_words(language, row.form.feedback_questions, row.form.round))


@access.task_page
@require_GET
def feedback_form(request, viewer, key):
    """First a page that says who reads what, then the questions. ?page=start opens the first one again, ?page=form skips it."""
    row = access.feedback_for(viewer, key)
    if row.state == c.SENT:
        # Nobody reads it again, so a new password does not open it to anybody either.
        return redirect("appraisal:home")
    if row.opened_at is None:
        Feedback.objects.filter(pk=row.pk, opened_at__isnull=True).update(opened_at=timezone.now())
    language, started, together = language_of(request, viewer), row.answers.exists(), row.form.round.together
    if request.GET.get("page", "form" if started else "start") == "start":
        return page(request, "appraisal/feedback_start.html", {
            "row": row, "form": row.form, "started": started, "lines": feedback_lines([row.form.round], language),
            "side": "" if together else side_words(row, WORDS[language])}, viewer, together=together, forms=[row.form.feedback_questions])
    return page(request, "appraisal/form.html", {"rater": row, "form": row.form, "data": feedback_data(row, language)}, viewer, together=together)


@access.task_page
@require_POST
@feedback_action
def feedback_save(request, viewer, key):
    row, sent = access.feedback_for(viewer, key), body_of(request)
    answer = feedback.save(row.pk, str(sent.get("code", "")), sent.get("value", ""), not_applicable=sent.get("na") is True,
                           base=str(sent["base"]) if "base" in sent else None, comment=sent.get("note"))
    return {"answer": answer_data(answer) if answer else None}


@access.task_page
@require_POST
@feedback_action
def feedback_end(request, viewer, key):
    row, sent = access.feedback_for(viewer, key), body_of(request)
    feedback.save_end(row.pk, sent.get("good", ""), sent.get("better", ""))
    return {"saved": True}


@access.task_page
@require_POST
@feedback_action
def feedback_send(request, viewer, key):
    row = access.feedback_for(viewer, key)
    seen = body_of(request).get("seen")
    feedback.send(row.pk, seen if isinstance(seen, dict) else None)
    following = access.my_feedback(viewer).filter(state=c.OPEN).order_by("form__name").first()
    return {"next": {"name": following.form.name, "url": reverse("appraisal:feedback", args=[following.key])} if following else None}


@access.task_page
@require_POST
def feedback_decline(request, viewer, key):
    try:
        feedback.decline(access.feedback_for(viewer, key).pk)
    except answers.Refused:
        pass  # sent or closed a moment ago: the list of tasks shows it as it is
    return redirect("appraisal:home")


@access.task_page
def feedback_choose(request, viewer):
    """Somebody picks a colleague themselves, in whichever open round allows it."""
    message, language = "", language_of(request, viewer)
    if request.method == "POST":
        picked = request.POST.get("form", "")
        picked = int(picked) if picked.isdecimal() and len(picked) < 10 else 0
        # Pressed twice, or asked in the meantime: the same feedback opens.
        row = access.my_feedback(viewer).filter(form_id=picked).exclude(state=c.DECLINED).first()
        if row is None and not picked:
            message = WORDS[language]["choose_missing"]
        elif row is None:
            try:
                if not Form.objects.filter(pk=picked).exists():
                    raise answers.Told("feedback_not_possible")
                row = feedback.pick(picked, viewer.person)
            except answers.Refused as refusal:
                message = refusal.words(language)
        if row:
            return redirect("appraisal:feedback", key=row.key)
    rounds = [{"round": round, "more": WORDS[language]["choose_text"].format(n=more), "teams": by_team(forms, WORDS[language]["no_team"])}
              for round, forms, more in choices_of(viewer)]
    return page(request, "appraisal/feedback_choose.html", {"rounds": rounds, "message": message}, viewer, status=409 if message else 200)


def by_team(forms, without):
    """[(team, [form])] in the order of the names, people without a team last."""
    teams = {}
    for form in forms:
        teams.setdefault(form.team_name, []).append(form)
    return [(name or without, teams[name]) for name in sorted(teams, key=lambda name: (not name, name.lower()))]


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
    return question.get(name + "_" + language) or question[name]


def feedback_part(form, own, mine, final, language):
    """The 360 part of a shown result, or None when there was no feedback for this form."""
    found, words, round = form.feedback_result, WORDS[language], form.round
    if not found:
        return None
    weights = {c.SAME: round.weight_same, c.BELOW: round.weight_below, c.MIXED: round.weight_same + round.weight_below}
    groups = [dict(one, name=words["group_" + one["group"]]) for one in found["groups"]]
    asked, scored = {question["code"]: question for question in form.feedback_questions}, {question["code"] for question in form.questions if question["scored"]}
    rows = []
    for one in found["questions"]:
        question, row, code = asked[one["code"]], mine.get(one["code"]), one["code"]
        said_by = [(group["name"], one["points"][group["group"]]) for group in groups if group["group"] in one["points"]]
        if not said_by:
            continue
        if code in final and code in scored:
            said_by.insert(0, (words["your_seniors"], final[code][0]))
        lines = [(name, words["of_most"].format(points="{:g}".format(float(points)), most="{:g}".format(one["most"]))) for name, points in said_by]
        if row:
            lines.insert(0, (words["own_answer"], value_words(question, row.value, language, row.not_applicable)))
        rows.append({"title": said(question, "title", language), "lines": lines})
    texts = [(said(asked[one["code"]], "title", language), one["texts"]) for one in found["texts"]]
    texts += [(words["feedback_" + name], found[name]) for name in ("good", "better") if found[name]]
    parts = [(words["seniors_mark"], round.weight_seniors)] + [(one["name"], weights[one["group"]]) for one in groups]
    return {
        "groups": [dict(one, count=words["people_count"].format(n=one["people"])) for one in groups], "rows": rows, "texts": texts,
        "own": marks.own_percent(form, own), "few": not groups and not texts, "same": any(one["group"] == c.SAME for one in groups),
        "how": words["feedback_how"].format(parts=", ".join("{} {}".format(name, weight) for name, weight in parts)),
    }


def others_part(form, own, language):
    """What a shown result says where everybody is counted together: both percents, or that too few evaluated. The rest is in the report."""
    found = form.feedback_result
    enough = found.get("sent", 0) >= form.round.least
    group = next(iter(found["groups"]), None) if enough else None
    return {"own": marks.own_percent(form, own), "percent": group and group["percent"], "people": group and group["people"],
            "count": words_for(language, True)["people_count"].format(n=group["people"]) if group else "",
            "enough": enough}


@access.task_page
def my_result(request, viewer, key):
    """A form of a round that is over, only to read: the answers, and once results are shown the final marks and the
    remarks meant for the person. Who gave which mark is not shown here."""
    form = access.old_forms(viewer).filter(key=key).first()
    if form is None:
        raise Http404
    shown, together = bool(form.round.results_at), form.round.together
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
        "remarks": remarks, "limit": c.NOTE_LENGTH, "circle": feedback_part(form, own, mine, final, language) if shown and not together else None,
        "others": others_part(form, own, language) if shown and together else None}, viewer, together=together, forms=[[question for question in form.questions if question["asked"] != c.CHECKERS_ONLY]])


# ---------------------------------------------------------------- the personal link and its password

def open_link(request):
    """GET: the page that reads the part after "#". POST (by its script): checks it and says where to go."""
    if request.method != "POST":
        return access.private(page(request, "appraisal/open.html", {"all_words": [(code, WORDS[code]) for code in CODES]}))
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
