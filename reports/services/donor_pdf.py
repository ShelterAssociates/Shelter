"""The donor card as a PDF: sent to the PDF service as one HTML document, fetched back by report id."""

import logging
import re

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

REPORT_TYPE = "donor_report"
# What became of a card sent to the service
OK, UNREACHABLE, REFUSED, NOT_THERE = "ok", "unreachable", "refused", "not_there"
MESSAGES = {
    UNREACHABLE: "The PDF service could not be reached.",
    REFUSED: "The PDF service answered, but did not make the PDF.",
    NOT_THERE: "The PDF service said it made the PDF, but gave no PDF when asked for it.",
}


def file_name(card, suffix):
    sponsor = card["project"]["sponsor_name"] or "Shelter"
    name = "Donor_Monthly_Report_%s_%s_%s" % (sponsor, card["month"], suffix)
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def send_to_pdf_service(html, report_id, name):
    """OK once the service has made and stored the PDF, else UNREACHABLE or REFUSED; the reason goes to app.log."""
    try:
        answer = requests.post(
            settings.PDF_SERVICE_URL,
            headers={"X-PDF-KEY": settings.PDF_SECRET_KEY},
            json={"html": html, "report_id": report_id, "file_name": name, "force_generate": True,
                  "report_type": REPORT_TYPE},
            timeout=120,
        )
    except requests.exceptions.RequestException as error:
        logger.error("Donor card PDF %s not made: the PDF service could not be reached (%s)", report_id,
                     type(error).__name__)
        return UNREACHABLE
    if answer.status_code != 200:
        logger.error("Donor card PDF %s not made: the PDF service answered %s: %s", report_id, answer.status_code,
                     answer.content[:300].decode("utf-8", "replace"))
        return REFUSED
    logger.info("Donor card PDF %s made", report_id)
    return OK


def fetch_pdf(report_id):
    """The stored PDF's bytes, or None when the service has none or does not answer."""
    try:
        answer = requests.get(
            settings.PDF_FETCH_URL,
            headers={"X-PDF-KEY": settings.PDF_SECRET_KEY},
            params={"report_id": report_id, "report_type": REPORT_TYPE},
            timeout=30,
        )
    except requests.exceptions.RequestException as error:
        logger.error("Donor card PDF %s not fetched: the PDF service could not be reached (%s)", report_id,
                     type(error).__name__)
        return None
    if answer.status_code != 200:
        return None
    if b"%PDF" not in answer.content[:1024]:
        logger.error("Donor card PDF %s not fetched: the PDF service sent something that is not a PDF: %s", report_id,
                     answer.content[:100].decode("utf-8", "replace"))
        return None
    return answer.content


def make_pdf(html, report_id, name):
    """Sends a card and looks whether its PDF is really there: OK, or a key of MESSAGES."""
    answer = send_to_pdf_service(html, report_id, name)
    return NOT_THERE if answer == OK and fetch_pdf(report_id) is None else answer
