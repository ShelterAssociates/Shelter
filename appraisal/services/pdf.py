"""One person's report as a PDF, made by the PDF service (reports/services/donor_pdf.py uses the same one).

The service keeps every PDF on its disk. These are confidential, so each gets a random id that tells nothing, is fetched at
once, and is then written over with an empty page. Nothing is kept here either: every download makes the report afresh.
The id is noted until the empty page is there, so a download that broke off is cleaned up by a later one.
"""

import base64
import logging
import os
import re
import secrets
from datetime import timedelta
from functools import lru_cache
from urllib.parse import quote

import requests
from django.conf import settings
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone

from appraisal.models import PdfToEmpty
from appraisal.services import person_report

logger = logging.getLogger(__name__)
REPORT_TYPE, FILE_NAME = "appraisal", "report"
LEFT_AFTER = timedelta(minutes=5)  # by then no download is still at work
EMPTY = "<!DOCTYPE html><html><body></body></html>"
FILES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "appraisal")


class NotMade(Exception):
    """The PDF service did not give a PDF."""


@lru_cache(maxsize=None)
def inside(name, kind):
    """A file of ours inside the document itself, because the service cannot read our static files."""
    with open(os.path.join(FILES, name), "rb") as handle:
        return "data:{};base64,{}".format(kind, base64.b64encode(handle.read()).decode("ascii"))


def html_of(form):
    report = person_report.data(form)
    words = person_report.words(report)
    return render_to_string("appraisal/report/report.html", {
        "r": report, "t": words, "sides": [(words["higher"], report["higher"]), (words["lower"], report["lower"])],
        "logo": inside("report-logo.png", "image/png"), "behind": inside("report-confidential.svg", "image/svg+xml"),
        "fonts": [(family, weight, inside("fonts/{}-{}.ttf".format(name, cut), "font/ttf")) for family, name in (("Report Latin", "Roboto"), ("Report Devanagari", "NotoSansDevanagari"))
                  for weight, cut in (("normal", "Regular"), ("bold", "SemiBold"))]})


def put(html, report_id, timeout):
    """Has the service make and store a PDF, over the one that is there. True when it did, None when it gave no answer."""
    try:
        answer = requests.post(settings.PDF_SERVICE_URL, headers={"X-PDF-KEY": settings.PDF_SECRET_KEY}, timeout=timeout,
                               json={"html": html, "report_id": report_id, "file_name": FILE_NAME, "report_type": REPORT_TYPE, "force_generate": True})
    except requests.exceptions.RequestException as error:
        logger.error("Appraisal report: the PDF service could not be reached (%s)", type(error).__name__)
        return None
    if answer.status_code != 200:
        logger.error("Appraisal report: the PDF service answered %s", answer.status_code)
    return answer.status_code == 200


def fetched(report_id):
    try:
        answer = requests.get(settings.PDF_FETCH_URL, headers={"X-PDF-KEY": settings.PDF_SECRET_KEY}, timeout=30,
                              params={"report_id": report_id, "report_type": REPORT_TYPE, "file_name": FILE_NAME})
    except requests.exceptions.RequestException as error:
        logger.error("Appraisal report: the PDF could not be fetched (%s)", type(error).__name__)
        return None
    return answer.content if answer.status_code == 200 and answer.content[:1024].lstrip().startswith(b"%PDF") else None


def empty_old_ones():
    """Writes over what broken downloads left behind."""
    for noted in PdfToEmpty.objects.filter(made_at__lt=timezone.now() - LEFT_AFTER).order_by("made_at")[:5]:
        if not put(EMPTY, noted.report_id, 10):
            logger.error("Appraisal: %s reports may still be on the disk of the PDF service", PdfToEmpty.objects.count())
            break
        noted.delete()


def made(html):
    """The bytes of the PDF, or NotMade. Whatever happens, no readable copy stays with the service."""
    empty_old_ones()
    noted = PdfToEmpty.objects.create(report_id=secrets.token_hex(24))
    answered = None
    try:
        answered = put(html, noted.report_id, 90)
        content = fetched(noted.report_id) if answered else None
    finally:
        emptied = put(EMPTY, noted.report_id, 30) or put(EMPTY, noted.report_id, 30)
        # Without an answer the service may still be writing the report, after the empty page.
        if emptied and answered is not None:
            noted.delete()
        else:
            logger.error("Appraisal report %s may still be on the disk of the PDF service; a later download tries again", noted.report_id)
    if content is None:
        raise NotMade
    return content


def file_name(form):
    """ "Appraisal report 2026-27 - Asha Example.pdf", without signs a file name cannot hold."""
    name = " ".join(re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', " ", form.name).split()).strip(". ")
    return "Appraisal report {} - {}.pdf".format(form.round.year_label, name or "person")


def download(form):
    content = made(html_of(form))
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = "attachment; filename=\"Appraisal report {}.pdf\"; filename*=UTF-8''{}".format(form.round.year_label, quote(file_name(form), safe=""))
    response["Cache-Control"] = "no-store, private"
    response["X-Content-Type-Options"] = "nosniff"
    return response
