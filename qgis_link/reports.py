"""Problem reports: a member tells the data team that something about a house is wrong."""

from django.conf import settings
from django.db import transaction

from qgis_link import access, activity, keys, usage
from qgis_link.answers import Refused
from qgis_link.models import ProblemReport
from qgis_link.numbers import match_key

KINDS = dict(ProblemReport.KINDS)
STATUSES = dict(ProblemReport.STATUSES)
LISTED = 500


def send(sign_in, slum, house_number, kind, column_key, note, now):
    if kind not in KINDS:
        raise Refused(400, "bad_request")
    with transaction.atomic():
        keys.lock_person(sign_in.user)
        today = usage.at(usage.local_day(now))
        if ProblemReport.objects.filter(sent_by=sign_in.user, sent_on__gte=today).count() >= settings.QGIS_REPORTS_A_DAY:
            raise Refused(429, "enough_reports")
        report = ProblemReport.objects.create(slum=slum, house_number=match_key(house_number), kind=kind,
                                              column_key=column_key, note=note, sent_by=sign_in.user, sent_on=now)
        activity.note("report", sign_in.user, laptop=sign_in.laptop, slum=slum,
                      detail={"report": report.pk, "status": report.status})
    return report


def listed(user):
    """The person's own newest reports, in the cities they still have."""
    rows = ProblemReport.objects.filter(sent_by=user, **{"slum__" + usage.SLUM_CITY + "__in": usage.city_ids_of(user)})
    fields = ("id", "slum_id", "slum__name", "house_number", "kind", "column_key", "note", "status", "answer", "sent_on",
              "answered_on")
    found = []
    for row in rows.order_by("-sent_on", "-pk").values(*fields)[:LISTED]:
        row["slum_name"] = row.pop("slum__name")
        row["sent_on"], row["answered_on"] = usage.iso(row["sent_on"]), usage.iso(row["answered_on"])
        found.append(row)
    return found


def answer(report, by, status, text, now):
    """The data team's answer. ValueError carries a sentence for the page."""
    if not access.can_review(by):
        raise Refused(403, "not_allowed")
    access.slum_for(by, report.slum_id)
    text = (text or "").strip()
    if status not in STATUSES:
        raise ValueError("Choose Open, Fixed or Not a problem.")
    if len(text) > 1000:
        raise ValueError("The answer is longer than 1000 characters.")
    with transaction.atomic():
        locked = ProblemReport.objects.select_for_update().get(pk=report.pk)
        closed = status != "open"
        locked.status, locked.answer = status, text
        locked.answered_by, locked.answered_on = (by, now) if closed or text else (None, None)
        locked.save(update_fields=["status", "answer", "answered_by", "answered_on"])
        activity.note("report", locked.sent_by, slum=locked.slum,
                      detail={"report": locked.pk, "status": status, "by": by.pk})
    return locked
