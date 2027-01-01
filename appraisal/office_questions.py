"""The office's pages for questions: the parts and who gets them, one question, and the Excel upload."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import ProtectedError, Q
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_GET, require_http_methods

from appraisal import access
from appraisal import constants as c
from appraisal.forms import PartForm, QuestionForm
from appraisal.models import Audience, Level, Part, Person, Question, Rule, StaffGroup, Team
from appraisal.office_people import QUESTION_ROWS, office, upload
from appraisal.services import excel, question_excel, questions, rules
from appraisal.services.audit import note


def audience_choices():
    """[(heading, [(value, words)])] of who a part can be for."""
    levels = list(Level.objects.all())
    return [
        ("", [("everyone:0", "Everybody")]),
        ("Level", [("level:{}".format(row.pk), row.name) for row in levels]),
        ("Level and everybody above", [("level_up:{}".format(row.pk), "{} and above".format(row.name)) for row in levels]),
        ("Team", [("team:{}".format(row.pk), row.name) for row in Team.objects.all()]),
        ("Group", [("group:{}".format(row.pk), row.name) for row in StaffGroup.objects.all()]),
        ("Person", [("person:{}".format(row.pk), row.name) for row in Person.objects.filter(is_active=True)]),
    ]


FIELD_OF = {c.LEVEL: "level", c.LEVEL_UP: "level", c.TEAM: "team", c.GROUP: "group", c.PERSON: "person"}


def audience_value(row):
    return "{}:{}".format(row.kind, getattr(row, FIELD_OF[row.kind] + "_id") if row.kind != c.EVERYONE else 0)


def read_audiences(values):
    allowed = {value for _, pairs in audience_choices() for value, _ in pairs}
    found = []
    for value in values:
        if value and value not in found:
            if value not in allowed:
                raise ValidationError("Pick who gets this part from the list.")
            found.append(value)
    return found


@access.office_page
@require_http_methods(["GET", "HEAD", "POST"])
def parts(request, viewer):
    """All questions, and the list that says at once which of them colleagues are asked too."""
    ticked, problems = None, []
    if request.method == "POST":
        listed, ticked = (set(numbers(request.POST.getlist(name))) for name in ("listed", "colleagues"))
        changed, problems = ask_colleagues(listed, ticked)
        if not problems:
            note(viewer.name, "questions for colleagues set", **changed)
            messages.success(request, "Saved. Colleagues are asked {} more and {} fewer questions than before.".format(len(changed["added"]), len(changed["taken_off"])))
            return redirect("appraisal:parts")
    rows = Part.objects.prefetch_related("audiences__level", "audiences__team", "audiences__group", "audiences__person", "questions__rules__source")
    return office(request, viewer, "parts.html", {
        "parts": rows, "problems": problems, "circles": circles(rows, ticked), "count": Question.objects.filter(is_active=True, part__is_active=True).count(),
        "open_count": Question.objects.filter(is_active=True, part__is_active=True).exclude(to_settle="").count()}, "questions")


def numbers(values):
    return [int(value) for value in values if value.isdecimal()]


def circles(parts, ticked=None):
    """[(part, [(question, asked of colleagues too?)])] of the questions that can be switched. ticked: as it was sent, when
    that could not be saved."""
    found = []
    for part in parts:
        rows = [(question, question.asked == c.EVERYBODY if ticked is None else question.pk in ticked)
                for question in part.questions.all() if question.asked in (c.BOTH, c.EVERYBODY)]
        if rows:
            found.append((part, rows))
    return found


def ask_colleagues(listed, ticked):
    """Switches the listed questions between "the person and the seniors" and "colleagues too", all or none.
    ({"added": codes, "taken_off": codes}, [problem])."""
    rows = Question.objects.filter(pk__in=listed)
    added, off = rows.filter(asked=c.BOTH, pk__in=ticked), rows.filter(asked=c.EVERYBODY).exclude(pk__in=ticked)
    changed = {"added": list(added.values_list("code", flat=True)), "taken_off": list(off.values_list("code", flat=True))}
    with transaction.atomic():
        # Both are picked before either is changed.
        for asked, codes in ((c.EVERYBODY, changed["added"]), (c.BOTH, changed["taken_off"])):
            for question in Question.objects.filter(code__in=codes):
                question.asked = asked
                question.save()
        problems = []
        for rule in Rule.objects.select_related("question", "source"):
            trouble = rules.who_problem(rule.question.asked, rule.source.asked)
            if trouble:
                problems.append("Question {} shows only after an answer to question {}. {}".format(rule.question.code, rule.source.code, trouble.format(rule.source.code)))
        if problems:
            transaction.set_rollback(True)
    return changed, problems


@access.office_page
def part(request, viewer, pk=None):
    found = get_object_or_404(Part, pk=pk) if pk else Part(order=Part.objects.count() + 1)
    chosen = [audience_value(row) for row in found.audiences.all()] if pk else ["everyone:0"]
    if request.POST.get("act") == "delete" and pk:
        return delete(request, viewer, found, "appraisal:parts", {})
    form = PartForm(request.POST or None, instance=found)
    if request.method == "POST":
        chosen = [value for value in request.POST.getlist("audience") if value]
        try:
            wanted = read_audiences(chosen)
            if form.is_valid():
                with transaction.atomic():
                    saved = form.save()
                    saved.audiences.all().delete()
                    for value in wanted:
                        kind, _, number = value.partition(":")
                        Audience.objects.create(part=saved, kind=kind, **({FIELD_OF[kind] + "_id": int(number)} if kind != c.EVERYONE else {}))
                    trouble = broken_rules()
                    if trouble:
                        raise ValidationError(trouble)
                note(viewer.name, "part saved", part=saved.name)
                messages.success(request, "{} is saved.".format(saved.name))
                return redirect("appraisal:parts")
        except ValidationError as problem:
            form.is_valid()
            form.add_error(None, problem)
    return office(request, viewer, "part.html", {"form": form, "part": found if pk else None, "chosen": chosen, "choices": audience_choices()}, "questions")


def broken_rules(saved=None):
    """The first condition that cannot work after a part or a question was saved, or ''."""
    order = questions.order_of_all()
    for rule in Rule.objects.select_related("question", "source"):
        trouble = rules.problem(order, rule.question, rule.source, rule.test, rule.value)
        if trouble and rule.question == saved:
            return "This condition cannot be used. {}".format(trouble)
        if trouble:
            return "The condition of question {} would stop working. {}".format(rule.question.code, trouble)
    return ""


def delete(request, viewer, row, to, where):
    words = str(row)
    try:
        with transaction.atomic():
            Rule.objects.filter(question__part=row).delete() if isinstance(row, Part) else row.rules.all().delete()
            row.delete()
    except ProtectedError:
        messages.error(request, "Another question has a condition on this. Change that condition first.")
        return redirect(request.path)
    note(viewer.name, "{} removed".format(type(row).__name__.lower()), name=words)
    messages.success(request, "{} is removed. Evaluations that have started keep their copy.".format(words))
    return redirect(to, **where)


def option_rows(post):
    """(code, English, Marathi, Hindi, marks) of every row; a page opened before there was Hindi sends none."""
    columns = [post.getlist("option_" + name) for name in ("code", "en", "mr", "hi", "points")]
    columns[3] = columns[3] or [""] * len(columns[0])
    return zip(*columns)


def read_options(post):
    """The answers to pick from, out of the rows of the page; a row without words is left out."""
    found = []
    for code, english, marathi, hindi, points in option_rows(post):
        if not (english.strip() or marathi.strip() or hindi.strip()):
            continue
        taken = {option["code"] for option in found}
        code = code.strip() or next(str(number) for number in range(1, 999) if str(number) not in taken)
        found.append(questions.option_of(code, english, marathi, points, hindi))
    return questions.checked_options(found)


def read_rules(post):
    """[(source question, test, value)] out of the condition rows; a row without a question is left out."""
    found = []
    for source, test, value in zip(post.getlist("rule_source"), post.getlist("rule_test"), post.getlist("rule_value")):
        if not source.isdecimal():
            continue
        question = Question.objects.filter(pk=int(source)).first()
        if question is None or test not in c.TEST_NAMES:
            raise ValidationError("Pick the question of each condition from the list.")
        found.append((question, test, "" if test == "answered" else rules.tidy(question, value)[:80]))
    return found


def put_in_place(question):
    """Gives the question the place asked for and closes the numbers up again."""
    others = list(question.part.questions.exclude(pk=question.pk).order_by("order", "id"))
    others.insert(max(0, min(question.order - 1, len(others))), question)
    for place, row in enumerate(others, 1):
        if row.order != place:
            Question.objects.filter(pk=row.pk).update(order=place)


@access.office_page
def question(request, viewer, pk=None, part_pk=None):
    found = get_object_or_404(Question.objects.select_related("part"), pk=pk) if pk else Question(
        part=get_object_or_404(Part, pk=part_pk), options=[dict(option) for option in c.DEFAULT_OPTIONS[c.SCALE]])
    if not pk:
        found.order = found.part.questions.count() + 1
    if request.POST.get("act") == "delete" and pk:
        return delete(request, viewer, found, "appraisal:parts", {})
    form = QuestionForm(request.POST or None, instance=found)
    options = found.options
    conditions = [{"source": rule.source_id, "test": rule.test, "value": rule.value} for rule in found.rules.all()] if pk else []
    if request.method == "POST":
        options = [{"code": code, "en": english, "mr": marathi, "hi": hindi, "points": points} for code, english, marathi, hindi, points in option_rows(request.POST)]
        conditions = [{"source": int(source) if source.isdecimal() else 0, "test": test, "value": value} for source, test, value in zip(
            *[request.POST.getlist("rule_" + name) for name in ("source", "test", "value")])]
        try:
            if form.is_valid():
                saved = store(form, read_options(request.POST), read_rules(request.POST))
                note(viewer.name, "question saved", code=saved.code)
                messages.success(request, "Question {} is saved.".format(saved.code))
                then = request.POST.get("then", "")
                if then.isdecimal() and Question.objects.filter(pk=int(then)).exists():
                    return redirect("appraisal:question", pk=then)
                return redirect("{}#part-{}".format(redirect("appraisal:parts").url, saved.part_id))
        except ValidationError as problem:
            form.add_error(None, problem)
    # Every question, as the page offers those that fit who answers; one that is stored or was sent is always there.
    kept = [condition["source"] for condition in conditions]
    sources = Question.objects.filter(Q(is_active=True) | Q(pk__in=kept)).exclude(pk=pk).select_related("part")
    listed = list(Question.objects.select_related("part").order_by("part__order", "part_id", "order", "id"))
    after = [row for row, before in zip(listed[1:], listed) if before.pk == found.pk]
    circles_of = {asked: [one for one, _ in c.ASKED if not rules.who_problem(asked, one)] for asked, _ in c.ASKED}
    return office(request, viewer, "question.html", {
        "form": form, "question": found, "is_new": not pk, "part": found.part, "listed": listed, "next": after[0] if after else None, "option_rows": options, "conditions": conditions, "sources": sources, "circles": circles_of,
        "source_options": {str(row.pk): [[option["code"], option["en"]] for option in row.options] for row in sources if row.kind in c.PICK_KINDS},
        "source_dates": [str(row.pk) for row in sources if row.kind == c.DATE], "defaults": c.DEFAULT_OPTIONS, "tests": c.TESTS, "max_options": c.MAX_OPTIONS}, "questions")


@transaction.atomic
def store(form, options, conditions):
    saved = form.save(commit=False)
    saved.options = options if saved.kind in c.PICK_KINDS else []
    trouble = questions.problems_of(saved)
    if trouble:
        raise ValidationError("This question {}.".format("; ".join(trouble)))
    saved.save()
    put_in_place(saved)
    saved.rules.all().delete()
    for source, test, value in conditions:
        Rule.objects.create(question=saved, source=source, test=test, value=value)
    trouble = broken_rules(saved)
    if trouble:
        raise ValidationError(trouble)
    return saved


@access.office_page
def questions_excel(request, viewer):
    context = {"title": "Questions from Excel", "template_url": "appraisal:questions_template", "back": "appraisal:parts", "what": "questions",
               "keeps": QUESTION_ROWS,
               "words": "One row per question, found again by its code. Nothing is removed. The template holds the questions there are now."}
    return upload(request, viewer, context, question_excel, question_excel.check, question_excel.save)


@access.office_page
@require_GET
def questions_template(request, viewer):
    return excel.download("question-template.xlsx", question_excel.template())
