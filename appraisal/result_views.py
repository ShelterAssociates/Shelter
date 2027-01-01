"""The results: a table with filters, one person's page, and the Excel files."""

from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_GET

from appraisal import access
from appraisal import constants as c
from appraisal.services import excel, pdf, person_report, report
from appraisal.services.audit import note
from appraisal.staff_views import language_of, page as staff_page

FILTER_NAMES = (("year", "Year"), ("round", "Evaluation"), ("team", "Team"), ("level", "Level"), ("group", "Group"), ("checker", "Checked by"),
                ("state", "State"), ("papers", "Papers"), ("from", "Mark from"), ("to", "Mark to"), ("mark", "Mark used"), ("q", "Name"))


def defaults(query, options):
    """With nothing chosen the newest year shows; "all" in the address shows every year."""
    found = report.chosen(query)
    if "year" not in query and options["years"]:
        found["year"] = options["years"][0][0]
    return found


def in_words(found, options):
    """The chosen filters as people read them, for the About sheet."""
    names = {"year": dict(options["years"]), "round": {one.pk: str(one) for one in options["rounds"]},
             "checker": {one.pk: one.name for one in options["checkers"]}, "state": c.FORM_STATE_NAMES, "papers": {"back": "Some sent back"}, "mark": {"360": "360 mark"}}
    return [(label, names.get(name, {}).get(found[name], found[name])) for name, label in FILTER_NAMES if found[name] not in ("", None)]


@access.results_page
@require_GET
def results(request, viewer):
    forms = access.results(viewer)
    options = report.choices(forms)
    found = defaults(request.GET, options)
    rows = report.rows_for(viewer, report.narrow(forms, found), found)
    page = Paginator(rows, report.PAGE_SIZE).get_page(request.GET.get("page"))
    kept = urlencode([(name, "" if found[name] is None else found[name]) for name, _ in FILTER_NAMES])
    return render(request, "appraisal/results.html", {
        "viewer": viewer, "tab": "results", "options": options, "found": found, "page": page, "count": len(rows), "kept": kept,
        "teams": report.team_rows(rows), "seniors": report.checker_rows(rows) if viewer.management else [], "states": c.FORM_STATES, "enough_papers": c.ENOUGH_PAPERS,
        "together": report.all_together(rows, options["rounds"]), "reports": [row["form"] for row in rows if row["report"]] if viewer.management else [],
        "more_filters": any(found[name] not in (None, "") for name in ("group", "checker", "papers", "mark", "from", "to")),
        "any_filter": bool(set(in_words(found, options)) - set(in_words(defaults({}, options), options)))})


@access.export_page
@require_GET
def export(request, viewer):
    forms = access.results(viewer)
    options = report.choices(forms)
    found = defaults(request.GET, options)
    rows = report.rows_for(viewer, report.narrow(forms, found), found)
    filters = in_words(found, options)
    name, content = report.workbook(viewer, rows, filters)
    note(viewer.name, "results exported", people=len(rows), filters=[[label, str(value)] for label, value in filters if label != "Name"])
    return excel.download(name, content)


def row_for(viewer, key):
    form = access.results(viewer).filter(key=key).first()
    if form is None:
        raise Http404
    forms = report.loaded(type(form).objects.filter(pk=form.pk))
    return report.row_of(viewer, forms[0], report.figures_of(forms)[form.pk])


@access.results_page
@require_GET
def result(request, viewer, key):
    return result_page(request, viewer, row_for(viewer, key))


def result_page(request, viewer, row, problem="", status=200):
    if row["form"].round.together:
        return render(request, "appraisal/result.html", {
            "viewer": viewer, "tab": "results", "row": row, "form": row["form"], "years": other_years(viewer, row["form"]), "problem": problem,
            "report": person_report.data(row["form"])}, status=status)
    lines = report.feedback_lines(row)
    return render(request, "appraisal/result.html", {
        "viewer": viewer, "tab": "results", "row": row, "form": row["form"], "found": report.compared(viewer, row), "years": other_years(viewer, row["form"]),
        "feedback_lines": lines, "furthest": max((line for line in lines if line["apart"]), key=lambda line: line["apart"]["share"], default=None),
        "feedback_texts": report.feedback_texts(row)})


def other_years(viewer, form):
    forms = access.results(viewer).filter(person=form.person).exclude(pk=form.pk).exclude(state=c.OUT).order_by("-round__year")
    return [report.row_of(viewer, one, {}) for one in report.loaded(forms)]


@access.export_page
@require_GET
def export_one(request, viewer, key):
    row = row_for(viewer, key)
    name, content = report.one_workbook(viewer, row)
    note(viewer.name, "one result exported", round=row["form"].round, form=row["form"])
    return excel.download(name, content)


@access.export_page
@require_GET
def report_pdf(request, viewer, key):
    """One person's report, for the office and management, once the round is closed."""
    row = row_for(viewer, key)
    if not row["report"]:
        raise Http404
    try:
        response = pdf.download(row["form"])
    except pdf.NotMade:
        return result_page(request, viewer, row, problem="The report could not be made just now. Please try again in a few minutes.", status=503)
    note(viewer.name, "report downloaded", round=row["form"].round, form=row["form"])
    return response


@access.task_page
@require_GET
def my_report(request, viewer, key):
    """The viewer's own report, from the moment their result shows. Also open with the mailed link."""
    form = access.old_forms(viewer).filter(key=key, round__together=True, round__results_at__isnull=False).first()
    if form is None:
        raise Http404
    try:
        return pdf.download(form)
    except pdf.NotMade:
        said = person_report.WORDS.get(language_of(request, viewer), person_report.WORDS[c.ENGLISH])
        words = {name: said[name] for name in ("title", "not_made", "back")}
        return staff_page(request, "appraisal/report/not_made.html", {"form": form, "words": words}, viewer, status=503)
