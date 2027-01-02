"""Reports, change requests, get latest and usage lines."""

import re

from django.conf.urls import url
from django.utils import timezone
from rest_framework.exceptions import ParseError, UnsupportedMediaType
from rest_framework.parsers import JSONParser
from rest_framework.response import Response

from qgis_link import access, changes, latest, reports, usage
from qgis_link.answers import Refused
from qgis_link.api import KeyView
from qgis_link.models import LatestRequest

CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SLUM_ID = re.compile(r"^[0-9]{1,10}$")


def bad_request():
    return Refused(400, "bad_request")


def body_of(request, kind):
    """The JSON body when it is a `kind` (dict or list), or Refused 400."""
    try:
        data = request.data
    except (ParseError, UnsupportedMediaType, UnicodeError, RecursionError):
        raise bad_request()
    if not isinstance(data, kind):
        raise bad_request()
    return data


def text(data, key, limit, required=True):
    """A text of the body without control characters; too long, missing or not a text is a bad request."""
    value = data.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise bad_request()
    value = CONTROL.sub("", value).strip()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise bad_request()
    if len(value) > limit or (required and not value):
        raise bad_request()
    return value


def slum_in(request, value):
    slum_id = usage.whole(value)
    if slum_id is None:
        raise bad_request()
    return access.slum_for(request.user, slum_id)


def asked_slum(request):
    """The slum behind ?slum=12."""
    wanted = request.query_params.get("slum", "")
    return slum_in(request, int(wanted) if SLUM_ID.match(wanted) else None)


class JsonView(KeyView):
    parser_classes = [JSONParser]


class Reports(JsonView):
    def get(self, request):
        return Response(reports.listed(request.user))

    def post(self, request):
        data = body_of(request, dict)
        house_number, kind = text(data, "house_number", 60, required=False), text(data, "kind", 20)
        column_key, note = text(data, "column_key", 200, required=False), text(data, "note", 1000, required=False)
        slum = slum_in(request, data.get("slum_id"))
        report = reports.send(request.auth, slum, house_number, kind, column_key, note, timezone.now())
        return Response({"id": report.pk, "status": report.status}, status=201)


class Changes(JsonView):
    def get(self, request):
        slum = asked_slum(request) if "slum" in request.query_params else None
        return Response(changes.listed(request.user, access.profile_for(request.user), timezone.now(), slum))

    def post(self, request):
        data = body_of(request, dict)
        house_no, column_key = text(data, "house_no", 60), text(data, "column_key", 200)
        old, new = text(data, "old_value", 5000, required=False), text(data, "new_value", changes.MAX_VALUE, required=False)
        reason = text(data, "reason", 500)
        slum = slum_in(request, data.get("slum_id"))
        change = changes.ask(request.auth, slum, house_no, column_key, old, new, reason, timezone.now())
        return Response({"id": change.pk, "state": change.state}, status=201)


class ChangeMarks(JsonView):
    """Which houses of a slum have an open change request. Every member of the city may know that, and nothing more."""

    def get(self, request):
        slum = asked_slum(request)
        if not access.may_see_households(request.user):
            raise Refused(403, "not_allowed")
        marked = changes.marks(slum)
        return Response({"slum_id": slum.pk, "marked": marked, "marks": changes.mark_code(marked)})


class WithdrawChange(JsonView):
    def post(self, request, pk):
        changes.withdraw(request.auth, int(pk), timezone.now())
        return Response(status=204)


class Latest(JsonView):
    def post(self, request):
        slum_ids = body_of(request, dict).get("slum_ids")
        if not isinstance(slum_ids, list) or not slum_ids or len(slum_ids) > 500:
            raise bad_request()
        slum_ids = [usage.whole(value) for value in slum_ids]
        if None in slum_ids:
            raise bad_request()
        latest.check_slums(request.user, slum_ids)
        return Response({"id": latest.ask(request.auth, slum_ids, timezone.now()).pk}, status=202)


class LatestProgress(JsonView):
    def get(self, request, pk):
        found = LatestRequest.objects.select_related("job_request__job_run").filter(
            pk=int(pk), sign_in__user=request.user).first()
        if found is None:
            raise Refused(404, "not_found")
        return Response(latest.progress(found))


class Usage(JsonView):
    def post(self, request):
        items = body_of(request, list)
        if len(items) > usage.MAX_LINES:
            raise bad_request()
        usage.save_lines(request.auth, items, timezone.now())
        return Response(status=204)


urlpatterns = [
    url(r"^reports/$", Reports.as_view(), name="reports"),
    url(r"^changes/$", Changes.as_view(), name="changes"),
    url(r"^changes/marks/$", ChangeMarks.as_view(), name="change_marks"),
    url(r"^changes/(?P<pk>[0-9]{1,9})/withdraw/$", WithdrawChange.as_view(), name="change_withdraw"),
    url(r"^latest/$", Latest.as_view(), name="latest"),
    url(r"^latest/(?P<pk>[0-9]{1,9})/$", LatestProgress.as_view(), name="latest_progress"),
    url(r"^usage/$", Usage.as_view(), name="usage"),
]
