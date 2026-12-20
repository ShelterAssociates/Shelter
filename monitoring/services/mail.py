"""The monitoring mails: one per city, to its team contacts, with the Excel of what is still to monitor. English only."""

import datetime
import logging
from collections import OrderedDict

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from helpers.services.send_email import send_email
from monitoring import cycles
from monitoring.models import CycleMail, Entry
from monitoring.services import book, build, plan, summary
from notification.models import EmailPurpose, EmailRecipient, JobRun
from notification.services import reporting
from verification.services.mail import without

logger = logging.getLogger(__name__)
TEMPLATE = "monitoring/email/cycle.html"
MAX_NUMBERS, MAX_SLUMS, MAX_CHANGED, MAX_CARRIED = 40, 8, 40, 15
SYNC_HOURS = 30


def purpose_key(city_name):
    return "monitoring-team-{}".format(slugify(city_name))


def is_on(city_name):
    return EmailPurpose.objects.filter(key=purpose_key(city_name), is_active=True).exists()


def contacts_of(city_name):
    """(to, cc) addresses on the city's email purpose, switched on or not."""
    found = {"to": [], "cc": []}
    rows = EmailRecipient.objects.filter(purpose__key=purpose_key(city_name), is_active=True, contact__is_active=True,
                                         kind__in=("to", "cc")).select_related("contact").order_by("contact__name")
    for row in rows:
        found[row.kind].append(row.contact.email)
    return found["to"], found["cc"]


def recipients(city_name):
    """(to, cc): the city team contacts on the purpose (the ones the duplicate mails use); its CC and the developer copy."""
    to_contacts, cc_contacts = contacts_of(city_name)
    to = without(to_contacts, [])
    cc = without(cc_contacts + list(getattr(settings, "VERIFICATION_ALWAYS_CC", [])), to)
    return to, cc


def link(city, cycle):
    base = settings.BASE_APP_URL.rstrip("/")
    if not base:
        return ""
    return "{}{}?cycle={}&city={}".format(base, reverse("monitoring:index"), cycle.start.isoformat(), city.id)


def sync_line(now):
    """Says how fresh the data is; warns when last night's sync did not finish."""
    last = JobRun.objects.filter(job_key="avni_daily_sync", status__in=("success", "partial")).order_by("-started_on").first()
    if last is None:
        return "No finished sync is on record, so the data may be older."
    when = timezone.localtime(last.started_on).strftime("%-d %b %H:%M")
    if now - last.started_on > datetime.timedelta(hours=SYNC_HOURS):
        return "Last sync: {}. The data may be older than yesterday.".format(when)
    return "Data as of the sync of {}. What is filled today shows in the next mail.".format(when)


def number_text(house):
    return {"text": house["number"], "carried": bool(house["carried"])}


def slum_lines(houses):
    """[{slum, numbers}] for one group, capped at MAX_SLUMS slums and MAX_NUMBERS numbers; and how many houses and
    slums were left out."""
    by_slum = OrderedDict()
    for house in houses:
        by_slum.setdefault(house["slum"], []).append(house)
    lines, shown = [], 0
    for slum, rows in by_slum.items():
        room = MAX_NUMBERS - shown
        if len(lines) >= MAX_SLUMS or room <= 0:
            break
        lines.append({"slum": slum, "numbers": [number_text(house) for house in rows[:room]]})
        shown += len(lines[-1]["numbers"])
    return lines, len(houses) - shown, len(by_slum) - len(lines)


def groups_of(houses):
    """One group per exact combination of phases still to do, in the usual order."""
    found = []
    for combo in summary.COMBOS:
        rows = [house for house in houses if house["combo"] == combo]
        if rows:
            lines, more, more_slums = slum_lines(rows)
            found.append({"name": summary.combo_name(combo), "label": summary.combo_label(combo), "total": len(rows),
                          "slums": lines, "more": more, "more_slums": more_slums})
    return found


def changed_rows(houses, moved=None):
    """Households whose date was changed; with `moved` ({(uuid, phase)}) only those changed since the last mail."""
    rows = []
    for house in houses:
        for row in house["phases"]:
            if row["changed"] and row["remaining"] and (moved is None or (house["uuid"], row["phase"]) in moved):
                rows.append({"slum": house["slum"], "number": house["number"],
                             "text": "{} was {}, now {}".format(summary.PHASE_WORDS[row["phase"]], row["was"], row["given_text"])})
    return rows


def breakdown(houses):
    counts = summary.counts([house for house in houses if house["combo"]])
    return ", ".join("{}({})".format(summary.combo_label(combo), number) for combo, number in counts.items())


def subject_of(city, cycle, kind, houses, today, last_day, no_to):
    label = cycles.label(cycle)
    if kind == "done":
        text = "{}: all monitoring done, {}".format(city, label)
    elif kind == "update":
        text = "{}: monitoring changes since {}, {}".format(city, cycles.short(last_day), label)
    else:
        text = "{}: monitoring to do, {} ({})".format(city, label, breakdown(houses))
        if kind == "second":
            text = "{}: monitoring to do, {}, updated {} ({})".format(city, label, cycles.short(today), breakdown(houses))
    return text + (" (no team leader address)" if no_to else "")


def plain_text(context, subject):
    lines = [subject, ""]
    if context["nothing"]:
        lines.append("All monitoring is done for {}.".format(context["label"]))
    for group in context["groups"]:
        lines.append("{}({})".format(group["label"], group["total"]))
        for line in group["slums"]:
            lines.append("  {}: {}".format(line["slum"], ", ".join(n["text"] + ("*" if n["carried"] else "") for n in line["numbers"])))
        if group["more"]:
            lines.append("  and {} more: all in the Excel".format(group["more"]))
    if context["changed"]:
        lines.append("Date changed: " + "; ".join("{} {}: {}".format(row["slum"], row["number"], row["text"]) for row in context["changed"]))
    if context["carried"]:
        lines.append("* From earlier cycles: {} houses".format(context["carried"]))
    lines += ["", context["asof"], context["home"]]
    return "\n".join(lines)


def deliver(to, cc, subject, context, test_to=None, attachments=None):
    """Send one mail, or with `test_to` the same mail to that address only, saying who it was for."""
    if not to and not cc and not test_to:
        raise LookupError("Nobody to send \"{}\" to".format(subject))
    if test_to:
        context = dict(context, test_note="TEST. It would go to {}{}".format(
            ", ".join(to) or "nobody yet", ", CC " + ", ".join(cc) if cc else ""))
        to, cc, subject = [test_to], [], "[TEST] " + subject
    elif not to:
        to, cc = cc, []
    send_email(to, subject, template_name=TEMPLATE, context=context, cc=list(cc), plain_message=plain_text(context, subject),
               attachments=attachments)


def houses_for(city, cycle, today):
    """The city's households still to monitor in the cycle (phases dated in the future are left out)."""
    entries = [entry for entry in summary.entries_for(cycle, build.floor_day(), {city.id}) if entry.given <= today]
    return summary.households(entries, cycle, today)


def moved_since(city, last):
    found = Entry.objects.filter(city=city, changed_on__gt=last.sent_on).values_list("household_uuid", "phase")
    return set(found)


def context_of(city, cycle, kind, houses, now, last):
    todo = [house for house in houses if house["combo"]]
    carried = [house for house in todo if house["carried"]]
    shown = todo
    if kind == "update":
        before = set(last.listed)
        shown = [house for house in todo if any("{}:{}".format(house["uuid"], row["phase"]) not in before
                                                for row in house["phases"] if row["remaining"])]
    return {
        "city": str(city), "label": cycles.label(cycle), "kind": kind, "nothing": not todo, "total": len(todo),
        "groups": groups_of(shown), "changed": changed_rows(todo, moved_since(city, last) if kind == "update" else None)[:MAX_CHANGED],
        "carried": len(carried), "carried_numbers": ", ".join(house["number"] for house in carried[:MAX_CARRIED]),
        "asof": sync_line(now), "home": link(city, cycle), "since": cycles.short(last.run_day) if last else "",
        "now_done": len(set(last.listed) - set(plan.listed_keys(todo))) if kind == "update" else 0,
    }


def has_entries(city, cycle):
    return Entry.objects.filter(city=city, is_current=True, cycle_start__lte=cycle.start).exists()


def send_city(city, cycle, kind, today, test_to=None):
    """Send the mail of `kind` for a city and cycle. Returns the number of houses listed, 0 when nothing went."""
    now = timezone.now()
    houses = houses_for(city, cycle, today)
    todo = [house for house in houses if house["combo"]]
    sent = CycleMail.objects.filter(city=city, cycle_start=cycle.start)
    last = sent.order_by("-sent_on").first()
    if not todo and not test_to and (last is not None or not has_entries(city, cycle)):
        return 0
    shape = "done" if not todo else kind
    to, cc = recipients(str(city))
    context = dict(context_of(city, cycle, shape, houses, now, last), no_to=not to)
    subject = subject_of(str(city), cycle, shape, houses, today, last.run_day if last else today,
                         not to)
    attachments = [book.workbook(str(city), cycle, houses, today)] if todo else None
    if test_to:
        deliver(to, cc, subject, context, test_to, attachments)
        return len(todo)
    with transaction.atomic():
        row = CycleMail.objects.create(city=city, cycle_start=cycle.start, kind=kind, run_day=today,
                                       recipients=", ".join(to + cc), houses=len(todo),
                                       fingerprint=plan.fingerprint(houses), listed=plan.listed_keys(houses))
        deliver(to, cc, subject, context, None, attachments)
    if not to:
        reporting.note_slum("cities_without_monitoring_to", str(city))
    return row.houses


def run_city(city, today):
    """The decision for one city today: which mail, if any, and send it."""
    if not is_on(str(city)):
        return 0
    off = build.holidays()
    cycle = cycles.review_cycle(today, build.floor_day())
    mails = CycleMail.objects.filter(city=city, cycle_start=cycle.start)
    houses = houses_for(city, cycle, today)
    last = mails.order_by("-sent_on").first()
    changed = last is None or plan.fingerprint(houses) != last.fingerprint
    kind = plan.due(today, cycle, off, set(mails.values_list("kind", flat=True)), changed)
    if kind is None:
        return 0
    return send_city(city, cycle, kind, today)
