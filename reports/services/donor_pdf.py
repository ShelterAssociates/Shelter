"""The donor card as a PDF: sent to the PDF service as one HTML document, fetched back by report id."""

import re

import requests
from django.conf import settings

REPORT_TYPE = "donor_report"


def file_name(card, suffix):
    sponsor = card["project"]["sponsor_name"] or "Shelter"
    name = "Donor_Monthly_Report_%s_%s_%s" % (sponsor, card["month"], suffix)
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def send_to_pdf_service(html, report_id, name):
    """True once the service has made and stored the PDF."""
    try:
        answer = requests.post(
            settings.PDF_SERVICE_URL,
            headers={"X-PDF-KEY": settings.PDF_SECRET_KEY},
            json={"html": html, "report_id": report_id, "file_name": name, "force_generate": True,
                  "report_type": REPORT_TYPE},
            timeout=120,
        )
    except requests.exceptions.RequestException:
        return False
    return answer.status_code == 200


def fetch_pdf(report_id):
    """The stored PDF's bytes, or None when the service has none or does not answer."""
    try:
        answer = requests.get(
            settings.PDF_FETCH_URL,
            headers={"X-PDF-KEY": settings.PDF_SECRET_KEY},
            params={"report_id": report_id, "report_type": REPORT_TYPE},
            timeout=30,
        )
    except requests.exceptions.RequestException:
        return None
    return answer.content if answer.status_code == 200 else None
