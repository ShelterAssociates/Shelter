"""The 9 AM summary email (job morning_digest): yesterday's KML changes and console / shell runs.

Three sections, each read by the people on its own email purpose:
  A  kml_change             - KML uploads, component deletes, metric changes (component.ComponentChange)
  B  avni_console_activity  - runs started from the AVNI console or the shell
  C  avni_bulk_update       - bulk updates and encounter moves into AVNI, each changes.csv attached

Each person gets one email holding only their sections; people who read the
same sections share one email. Nothing is sent to anyone whose sections are
all empty. The period starts where the last successful scheduled run started,
so a missed or failed morning rolls into the next one. A morning with scheduled emails
switched off (services/routine.py) counts as done: its changes are never mailed later.

    manage.py run_job morning_digest --trigger manual --params '{"test_to": "someone@shelter-associates.org"}'
"""

import logging
import os
from datetime import timedelta

from django.utils import timezone

from helpers.services.send_email import send_email
from notification.services import contacts, reporting, routine
from notification.services import email as job_email

logger = logging.getLogger(__name__)

JOB_KEY = "morning_digest"
TEMPLATE = "notification/morning_digest_email.html"
KML_PURPOSE = "kml_change"
SCHEDULED_TRIGGERS = ("cron", "chained")
MAX_ATTACH_TOTAL = 20 * 1024 * 1024
FINISHED = ("done", "failed", "cancelled")
SECTION_ORDER = ("kml", "runs", "writes")
SECTION_PURPOSES = {"kml": KML_PURPOSE, "runs": job_email.ACTIVITY_PURPOSE, "writes": job_email.BULK_PURPOSE}
SECTION_NAMES = {"kml": "KML change", "runs": "run", "writes": "AVNI update"}


def run(recorder, params=None):
    params = params or {}
    until = recorder.model.started_on
    since = period_start(recorder.model, until)
    recorder.set_window("{} -> {}".format(job_email._when(since), job_email._when(until)))
    with recorder.step(JOB_KEY, loggers=[__name__]) as step:
        if step.disabled or not routine.may_send("9 AM summary", params.get("test_to")):
            return
        sections = build_sections(since, until)
        groups = reader_groups(sections)
        reporting.note(**{name: len(items) for name, items in sections.items()})
        step.expect(len(groups))
        test_to = params.get("test_to")
        for addresses, keys in groups:
            with reporting.record(key=", ".join(addresses)):
                try:
                    send_group(addresses, keys, sections, since, until, test_to)
                except Exception as exc:  # noqa: BLE001 - one failed email must not stop the others
                    logger.exception("Morning summary to %s not sent", addresses)
                    reporting.fail(exc)


def period_start(current_run, until):
    """Start of the last successful scheduled run, or 24 hours back."""
    from notification.models import JobRun

    previous = (
        JobRun.objects.filter(job_key=JOB_KEY, status="success", trigger__in=SCHEDULED_TRIGGERS)
        .exclude(pk=current_run.pk)
        .order_by("-started_on")
        .first()
    )
    return previous.started_on if previous else until - timedelta(hours=24)


def build_sections(since, until):
    sections = {"kml": kml_items(since, until), **run_items(since, until)}
    sections["writes"] = sections["writes"] + desk_items(since, until)
    return sections


DESK_STATUS = {"done": "success", "partly_failed": "partial", "unchecked": "partial", "failed": "failed"}
DESK_STALE_MINUTES = 10


def desk_items(since, until):
    """Changes saved from the Sanitation desk, shaped like the console's AVNI updates. Dry runs left out."""
    from django.conf import settings
    from django.urls import reverse

    from sanitation_desk.models import ChangeSet

    base = (getattr(settings, "BASE_APP_URL", "") or "").rstrip("/")
    from datetime import timedelta

    from django.db.models import Q

    # finished in the window, or stopped part way (still "running" long after it was confirmed): outcome unknown
    stalled = Q(status="running", finished_on__isnull=True, confirmed_on__lt=until - timedelta(minutes=DESK_STALE_MINUTES),
                confirmed_on__gte=since - timedelta(days=1))
    rows = (
        ChangeSet.objects.filter(Q(status__in=list(DESK_STATUS), finished_on__gte=since, finished_on__lt=until) | stalled,
                                 dry_run=False)
        .select_related("user", "slum").order_by("confirmed_on")
    )
    items = []
    for row in rows:
        status = DESK_STATUS.get(row.status, "partial")
        who = (row.user.get_full_name() or row.user.username) if row.user else "unknown"
        items.append({
            "request": None,
            "title": "Sanitation desk: {}{}".format(row.get_source_display(), ", " + row.slum.name if row.slum else ""),
            "who": who,
            "params_text": "{}: {}".format(row.get_reason_category_display(), row.reason),
            "status": status,
            "colour": job_email.STATUS_COLOURS.get(status, "#6b7280"),
            "finished": job_email._when(row.finished_on or row.confirmed_on),
            "counts": "{} record{}: {}".format(row.record_count, "" if row.record_count == 1 else "s",
                                               row.summary if row.status != "running" else
                                               "the save stopped part way; outcome unknown. Open it and check against AVNI."),
            "error": "",
            "emailed_at_once": False,
            "url": base + reverse("sanitation_desk:change_detail", args=[row.pk]),
            "link_text": "Open change",
            "attachment": None,
            "changes_total": 0,
        })
    return items


def kml_items(since, until):
    from component.models import ComponentChange

    rows = ComponentChange.objects.filter(created_on__gte=since, created_on__lt=until).select_related("changed_by")
    return [kml_item(row) for row in rows.order_by("created_on") if not (row.details or {}).get("partial")]


def kml_item(row):
    details = row.details or {}
    place = row.place or {}
    if row.kind == row.UPLOAD:
        what = "Uploaded {}".format(row.component_name or "KML")
        if details.get("replaced"):
            what += " (replaced existing)"
        boundary = details.get("boundary")
        if boundary:
            what += ". {}".format(boundary.get("note"))
        metric = details.get("metric")
        if metric:
            what += "; metric for {}: {} {}".format(metric.get("component"), metric.get("value"), metric.get("unit"))
    elif row.kind == row.DELETE:
        what = "Deleted {} ({} feature{})".format(
            row.component_name, details.get("deleted_count", "?"), "" if details.get("deleted_count") == 1 else "s"
        )
    else:
        new = "{} {}".format(details.get("value"), details.get("unit_label") or details.get("unit"))
        old = "{} {}".format(details.get("old_value"), details.get("old_unit_label") or details.get("old_unit")) \
            if details.get("old_value") is not None else "not set"
        what = "Metric for {}: {} -> {}".format(row.component_name, old, new)
    return {
        "kind": row.get_kind_display(),
        "when": job_email._when(row.created_on),
        "who": row.changed_by.get_username() if row.changed_by else "-",
        "place": " / ".join(place[k] for k in ("city", "administrative_ward", "electoral_ward", "slum") if place.get(k)),
        "what": what,
        "reason": row.reason,
    }


def run_items(since, until):
    """Finished console / shell requests: syncs in 'runs', AVNI writes in 'writes'. Dry runs left out."""
    from notification.models import JobRequest

    rows = (
        JobRequest.objects.filter(status__in=FINISHED, finished_on__gte=since, finished_on__lt=until)
        .exclude(job_key__in=job_email.SILENT_JOB_KEYS + (JOB_KEY,))
        .select_related("requested_by", "job_run")
        .order_by("finished_on")
    )
    runs, writes, attached = [], [], 0
    for request in rows:
        if job_email.is_dry_run(request):
            continue
        item = run_item(request)
        if request.job_key in job_email.AVNI_WRITE_JOB_KEYS:
            attached += attach_changes(item, request, MAX_ATTACH_TOTAL - attached)
            writes.append(item)
        else:
            runs.append(item)
    return {"runs": runs, "writes": writes}


def run_item(request):
    run = request.job_run
    status = run.status if run else request.status
    return {
        "request": request,
        "title": job_email.job_title(request.job_key),
        "who": job_email.requester_name(request),
        "params_text": job_email.describe_params(request.job_key, request.params or {}),
        "status": status,
        "colour": job_email.STATUS_COLOURS.get(status, "#6b7280"),
        "finished": job_email._when(request.finished_on),
        "counts": "{} ok, {} failed, {} seen".format(run.records_ok, run.records_failed, run.records_total) if run else "",
        "error": job_email.last_line(request.error) if request.status == "failed" else "",
        "emailed_at_once": job_email.reports_now(request),
        "url": job_email.run_url(request),
        "attachment": None,
        "changes_total": 0,
    }


def attach_changes(item, request, room):
    """Put the request's changes.csv on the item if it fits in what is left of the cap. Returns bytes used."""
    path = job_email.changes_file_for(request)
    if not path or not os.path.exists(path):
        return 0
    item["changes_total"] = len(job_email.change_rows(path))
    size = os.path.getsize(path)
    if size > room:
        item["too_large"] = True
        return 0
    with open(path, "rb") as handle:
        item["attachment"] = ("{}-request{}.csv".format(request.job_key, request.pk), handle.read(), "text/csv")
    return size


def reader_groups(sections):
    """[(addresses, section keys)]: one entry per set of people who read exactly the same non-empty sections."""
    readers = {}
    for key in SECTION_ORDER:
        if not sections.get(key):
            continue
        to, cc, bcc = contacts.recipients_for(SECTION_PURPOSES[key])
        if not to + cc + bcc:
            with reporting.record(key=SECTION_PURPOSES[key]):
                reporting.fail(RuntimeError("No recipients on email purpose {}".format(SECTION_PURPOSES[key])))
        for address in to + cc + bcc:
            readers.setdefault(address.lower(), (address, set()))[1].add(key)
    groups = {}
    for address, keys in readers.values():
        groups.setdefault(tuple(k for k in SECTION_ORDER if k in keys), []).append(address)
    return [(sorted(addresses), keys) for keys, addresses in sorted(groups.items())]


def send_group(addresses, keys, sections, since, until, test_to=None):
    day = timezone.localtime(until).strftime("%d %b %Y")
    counts = ", ".join(
        "{} {}{}".format(len(sections[k]), SECTION_NAMES[k], "" if len(sections[k]) == 1 else "s") for k in keys
    )
    subject = "{}Shelter daily summary, {}: {}".format("[TEST] " if test_to else "", day, counts)
    context = {
        "day": day,
        "since": job_email._when(since),
        "until": job_email._when(until),
        "kml": sections["kml"] if "kml" in keys else None,
        "runs": sections["runs"] if "runs" in keys else None,
        "writes": sections["writes"] if "writes" in keys else None,
    }
    attachments = [item["attachment"] for item in context["writes"] or [] if item["attachment"]]
    to = [test_to] if test_to else addresses
    return send_email(to, subject, TEMPLATE, context, plain_text(context), attachments=attachments)


def plain_text(context):
    lines = ["Shelter daily summary, {}".format(context["day"]), "Period: {} -> {}".format(context["since"], context["until"]), ""]
    if context["kml"]:
        lines.append("KML changes ({})".format(len(context["kml"])))
        for item in context["kml"]:
            lines.append("  {when}  {who}  {place}: {what}".format(**item) + ("  Reason: " + item["reason"] if item["reason"] else ""))
        lines.append("")
    for key, heading in (("runs", "Runs from the console and shell"), ("writes", "Data written into AVNI")):
        if not context[key]:
            continue
        lines.append("{} ({})".format(heading, len(context[key])))
        for item in context[key]:
            line = "  {finished}  {title} by {who}: {status}".format(**item)
            if item["counts"]:
                line += ", " + item["counts"]
            if item["changes_total"]:
                line += ", {} change line(s)".format(item["changes_total"])
            lines.append(line)
            if item["error"]:
                lines.append("    Error: " + item["error"])
            lines.append("    " + item["url"])
        lines.append("")
    return "\n".join(lines)
