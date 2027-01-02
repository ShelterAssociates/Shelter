"""The data verification emails: the checkers' lists and the city teams' corrections (Monday to Friday), the overview (Mondays)."""

import io
import logging
import re
from collections import Counter, OrderedDict
from datetime import timedelta

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from openpyxl import Workbook

from helpers.services.send_email import send_email
from mastersheet.sheet.challans import PHASE_NAMES
from notification.models import EmailPurpose
from notification.services import contacts, reporting
from verification.models import (
    AGREEMENT, CHALLAN, CHALLAN_HOUSE, EXCEPTION_NAMES, KIND_NAMES, KINDS, OPEN_STATUSES, REJECTED, SENT_AGAIN, VERIFIED,
    WITHDRAWN,
    CheckPoint,
    Clearance, Event, Gap, Item,
)
from verification.services import figures, form_history, readiness, scope, steps
from verification.services.gaps import IN_DAILY, SHOWN_KINDS, in_daily, notes_of, still_missing
from verification.services.present import person, shown_day, shown_moment

DAILY, STATUS = "verification_daily", "verification_status"
SHOWN = 15
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
GAP_WORDS = {
    "no_challan": ("Material given, no challan", "साहित्य दिले आहे, पण चलन अपलोड केलेले नाही"),
    "in_daily": ("Challan came in Daily Reporting, a note from the data team",
                 "चलन डेली रिपोर्टिंगमध्ये आले आहे, डेटा टीमची सूचना पाहा"),
    "challan_no_delivery": ("Challan uploaded, but the toilet form does not mark the phase as given",
                            "चलन आहे, पण टॉयलेट फॉर्ममध्ये फेज दिल्याची नोंद नाही"),
    "date_mismatch": ("Date on the challan and on the toilet form differ", "चलन आणि टॉयलेट फॉर्ममधील तारीख वेगळी आहे"),
    "no_photo": ("Photo missing", "फोटो नाही"),
    "no_factsheet": ("Toilet completed, no family factsheet", "शौचालय पूर्ण झाले आहे, पण फॅमिली फॅक्टशीट नाही"),
    "no_monitoring": ("Material given, no monitoring visit yet", "साहित्य दिले आहे, पण मॉनिटरिंग भेट झालेली नाही"),
}


# What the team does for each kind of missing paper, in the Excel and the email.
GAP_TODO = {
    "no_challan": ("Upload the challan for this phase in the Material Delivery Register and add this household to it",
                   "या फेजचे चलन मटेरियल डिलिव्हरी रजिस्टरमध्ये अपलोड करा आणि त्यात हे घर जोडा"),
    "in_daily": ("The challan photo is already in Daily Reporting. Add this household to that challan in the Material Delivery Register",
                 "चलनाचा फोटो डेली रिपोर्टिंगमध्ये आहे. मटेरियल डिलिव्हरी रजिस्टरमधील त्या चलनात हे घर जोडा"),
    "challan_no_delivery": ("Mark this phase as given in the toilet form, or take the household off the challan if it "
                            "was not given", "टॉयलेट फॉर्ममध्ये हा फेज दिला अशी नोंद करा, किंवा दिला नसेल तर हे घर चलनातून काढा"),
    "date_mismatch": ("Make the delivery date the same on the challan and in the toilet form",
                      "चलन आणि टॉयलेट फॉर्ममधील तारीख एकसारखी करा"),
    "no_photo": ("Upload the missing photo in the same entry", "त्याच नोंदीत राहिलेला फोटो अपलोड करा"),
    "no_factsheet": ("Fill the family factsheet with its photos", "फोटोसह फॅमिली फॅक्टशीट भरा"),
    "no_monitoring": ("Do the toilet monitoring visit for this phase and fill the monitoring form; if you update the "
                      "earlier form instead, tick this phase and add its new photo",
                      "या फेजसाठी मॉनिटरिंग भेट करून मॉनिटरिंग फॉर्म भरा; आधीचाच फॉर्म अपडेट करत असाल तर "
                      "त्यात हा फेज टिक करा आणि नवीन फोटो जोडा"),
}


SAVED_AGAIN = (". You saved it on {}, but what is checked did not change",
               ". तुम्ही {} रोजी ही नोंद सेव्ह केली, पण तपासली जाणारी माहिती किंवा फोटो बदललेले नाहीत")


def team_purpose(city_name):
    return "verification-team-{}".format(slugify(city_name))


def is_on(purpose_key):
    return EmailPurpose.objects.filter(key=purpose_key, is_active=True).exists()


def link(name, *args, **query):
    url = settings.BASE_APP_URL.rstrip("/") + reverse("verification:" + name, args=args)
    return url + ("?" + "&".join("{}={}".format(key, value) for key, value in query.items()) if query else "")


def without(addresses, taken):
    return [address for address in OrderedDict.fromkeys(addresses) if address and address not in taken]


def deliver(to, cc, subject, template, context, test_to=None, attachments=None, bcc=()):
    """Send one email, or with `test_to` the same email to that address only, saying who it was for."""
    if not to and not test_to:
        raise LookupError("Nobody to send \"{}\" to: name a responsible person on the level, or a To contact on the "
                          "email purpose".format(subject))
    if test_to:
        context = dict(context, test_note="TEST. It would go to {}{}".format(
            ", ".join(to) or "nobody yet", ", CC " + ", ".join(cc) if cc else ""))
        to, cc, bcc, subject = [test_to], [], [], "[TEST] " + subject
    else:
        cc = without(list(cc) + list(getattr(settings, "VERIFICATION_ALWAYS_CC", [])), to)
    context = dict(context, home=link("workbench"))
    send_email(to, subject, template_name=template, context=context, cc=list(cc), bcc=list(bcc),
               plain_message="{}\n\n{}".format(subject, context["home"]), attachments=attachments)


def city_names():
    return {city_id: str(setting.city) for city_id, setting in scope.settings_by_city().items()}


def addresses_of(step, city_id):
    return [user.email for user in steps.responsible(step, city_id) if user.email]


def to_and_cc(purpose_key, people):
    """(to, cc): the responsible people in To and the purpose's contacts in CC; nobody named -> the purpose's To.
    Empty To means nobody can be mailed (reported on the run)."""
    to, cc, _ = contacts.recipients_for(purpose_key)
    if people:
        return people, without(to + cc, people)
    return without(to, []), without(cc, to)


def city_steps(city_id, cache):
    return [step for kind, _ in KINDS for step in steps.chain(kind, city_id, cache)]


# -- daily: new to check ------------------------------------------------------

def due_items(duties, cache):
    """{(step, city id): [items waiting there]} for one reader."""
    found, sent_back = OrderedDict(), steps.sent_back_challans()
    for step, city_id in duties:
        rows = Item.objects.filter(kind=step.kind, city_id=city_id, status__in=OPEN_STATUSES).select_related(
            "slum").order_by("slum__name", "label")
        waiting = [item for item in rows if steps.due_step(item, cache) == step and not steps.held(item, sent_back)]
        if waiting:
            found[(step, city_id)] = waiting
    return found


def why(item, step, first=1):
    if item.status == "sent_again":
        return "re-check: uploaded again after it was sent back"
    if item.status == "changed":
        return "changed in AVNI after it was checked"
    return "passed by the level before" if step.order > first else "new"


def daily_lines(items, step, first=1):
    """One line per item; the households of one challan share a line. `first`: the order of the chain's first level."""
    lines, houses = [], OrderedDict()
    for item in items:
        if item.kind == CHALLAN_HOUSE:
            houses.setdefault(item.record_uuid, []).append(item)
            continue
        lines.append({
            "what": item.label, "slum": item.slum.name, "phase": PHASE_NAMES.get(item.phase, ""), "why": why(item, step, first),
            "detail": "{} households".format(item.info.get("households")) if item.kind == CHALLAN
            else "{} photos".format(len(item.facts.get("photos", []))),
            "by": item.uploaded_by, "url": link("workbench", tab=item.kind, item=item.pk, status="all", open=1),
        })
    for uuid, group in houses.items():
        head = group[0]
        challan = Item.objects.filter(kind=CHALLAN, record_uuid=uuid).first()
        lines.append({
            "what": "Households on challan {}".format(head.info.get("challan") or "(no number)"),
            "slum": head.slum.name, "phase": PHASE_NAMES.get(head.phase, ""), "why": why(head, step, first),
            "detail": "House " + ", ".join(item.household_number or "?" for item in group), "by": head.uploaded_by,
            "url": link("workbench", tab=CHALLAN, item=challan.pk, status="all", open=1) if challan else link("workbench"),
        })
    return lines


def challan_summary(city_id, cache):
    """The city's challans by where they stand, each with a link to that list on the check screen."""
    chain = steps.chain(CHALLAN, city_id, cache)
    later = ["next_level"] if len(chain) == 2 else ["at-{}".format(step.id) for step in chain[1:]]
    counts = OrderedDict((key, 0) for key in ["unchecked"] + later + ["rejected", "verified"])
    for item in Item.objects.filter(kind=CHALLAN, city_id=city_id).exclude(status=WITHDRAWN):
        if item.status == VERIFIED:
            counts["verified"] += 1
        elif item.status == REJECTED:
            counts["rejected"] += 1
        elif item.is_open:
            step = steps.due_step(item, cache)
            counts[later[chain.index(step) - 1] if step in chain[1:] else "unchecked"] += 1
    names = {"unchecked": "Not checked yet", "rejected": "Sent back to the field team", "verified": "Verified"}
    names.update({key: "Checked by {}, waiting for {}".format(steps.called(before), steps.called(step))
                  for key, before, step in zip(later, chain, chain[1:])})
    return [{"name": names[key], "count": count, "url": link("workbench", tab=CHALLAN, status=key, city=city_id)}
            for key, count in counts.items()]


def daily_mails(since, test_to=None):
    """[(to, cc, context)]: one email of every city for each group of responsible people, only when something came to their
    levels since the last one. The data team (the first level) gets one overview of every city team instead of the lists. A
    later level hears only about papers the levels before it have passed. A level with nobody named goes to the purpose's
    To and CC."""
    if not is_on(DAILY) and not test_to:
        return []
    cache, now, readers = steps.chains(), timezone.now(), OrderedDict()

    def part(people, city_id, city_name):
        cities = readers.setdefault(people, OrderedDict())
        return cities.setdefault(city_id, {"city": city_name, "sections": [], "waiting": 0, "late": 0, "new": 0,
                                           "mine": link("workbench", tab=CHALLAN, status="todo", city=city_id)})

    for city_id, city_name in sorted(city_names().items(), key=lambda pair: pair[1]):
        for (step, _), items in due_items([(step, city_id) for step in city_steps(city_id, cache)], cache).items():
            row = part(tuple(without(addresses_of(step, city_id), [])), city_id, city_name)
            row["waiting"] += len(items)
            row["late"] += sum(1 for item in items if (now - item.due_since).days > step.due_days)
            fresh = [item for item in items if item.due_since >= since]
            if fresh:
                lines = daily_lines(fresh, step, steps.chain(step.kind, city_id, cache)[0].order)
                row["sections"].append({"title": "{} ({})".format(KIND_NAMES[step.kind], step.name), "count": len(fresh),
                                        "lines": lines[:SHOWN], "more": max(len(lines) - SHOWN, 0)})
                row["new"] += len(fresh)
        section, chain = accounts_section(city_id, since), steps.chain(CHALLAN, city_id, cache)
        if section:
            people = tuple(without(addresses_of(chain[0], city_id), [])) if chain else ()
            part(people, city_id, city_name)["accounts"] = section
        if chain:
            row = part(tuple(without(addresses_of(chain[0], city_id), [])), city_id, city_name)
            row["team"] = team_overview(city_id, city_name, chain, row, cache)
    return [daily_mail(people, list(cities.items()), cache) for people, cities in readers.items()
            if test_to or any(is_new(row) or row.get("team") and row["team"]["new"] for row in cities.values())]


def team_overview(city_id, city_name, chain, row, cache):
    """One line of the data team's email: what it checks in a city, and what is left with the city team and with Accounts.
    New: goes to the team today. None when nothing is left."""
    rejected, missing = rejected_rows(city_id), [line for group in gap_groups(city_id) for line in group["rows"]]
    accounts = sum(1 for item in Item.objects.filter(kind=CHALLAN, city_id=city_id, status__in=OPEN_STATUSES)
                   if steps.due_step(item, cache) in chain[1:])
    if not (rejected or missing or accounts or row["waiting"]):
        return None
    return {"city": city_name, "check": row["waiting"], "check_new": row["new"], "correct": len(rejected), "missing": len(missing),
            "accounts": accounts, "oldest": max([line["days"] for line in rejected + missing] or [0]),
            "new": sum(1 for line in rejected + missing if line["new"]) if is_on(team_purpose(city_name)) else 0,
            "check_url": row["mine"], "missing_url": link("missing", city=city_id),
            "correct_url": link("workbench", tab=CHALLAN, status="rejected", city=city_id)}


def is_new(row):
    asked = row.get("accounts")
    return bool(row["sections"] or asked and (asked["new"] or any(check["new"] for check in asked["checks"])))


def daily_mail(people, cities, cache):
    """(to, cc, context): the cities with something new in full, the others in one line."""
    to, cc = (list(people), []) if people else to_and_cc(DAILY, [])
    rows = [row for _, row in cities]
    return to, cc, {
        "cities": [dict(row, summary=challan_summary(city_id, cache)) for city_id, row in cities if is_new(row)],
        "others": [row for row in rows if row["waiting"] and not is_new(row) and not row.get("team")],
        "waiting": sum(row["waiting"] for row in rows), "late": sum(row["late"] for row in rows),
        "new": sum(row["new"] for row in rows), "asked": sum(row["accounts"]["open"] for row in rows if row.get("accounts")),
        "mine": link("workbench", tab=CHALLAN, status="todo"), "teams": [row["team"] for row in rows if row.get("team")],
    }


def accounts_section(city_id, since):
    """Requests from Accounts for the data team (invoices); none before the invoices tables exist."""
    from django.db import transaction

    from invoices.mail import data_section

    try:
        with transaction.atomic():
            return data_section(city_id, since)
    except Exception:  # noqa: BLE001 - the checkers' list still goes out without this section
        logging.getLogger(__name__).exception("Requests from Accounts not added to the daily email")
        return None


def send_daily(to, cc, context, test_to=None):
    teams = sum(row["new"] for row in context["teams"])
    subject = "Data verification: {} waiting for you{}{}{}".format(
        context["waiting"], ", {} new".format(context["new"]) if context["new"] else "",
        ", {} request{} from Accounts".format(context["asked"], "" if context["asked"] == 1 else "s") if context["asked"] else "",
        ", {} new for the city teams".format(teams) if teams else "")
    deliver(to, cc, subject, "verification/email/daily.html", context, test_to)


# -- daily: the city team -----------------------------------------------------

def rejected_rows(city_id):
    """Every paper of the city now sent back, oldest first, with why and how long it has waited."""
    points = {point.code: (point.text, point.text_mr) for point in CheckPoint.objects.all()}
    rows, now = [], timezone.now()
    for item in Item.objects.filter(city_id=city_id, status=REJECTED).select_related("slum").order_by("slum__name", "label"):
        event = item.events.filter(kind="rejected").last()
        wrong = [points[code] for code in (event.points if event else {}) if code in points]
        house = item.household_number
        if item.kind == CHALLAN:       # a challan names its households: the team finds the paper by them
            house = ", ".join(sorted(set(Item.objects.filter(kind=CHALLAN_HOUSE, record_uuid=item.record_uuid).exclude(
                status=WITHDRAWN).values_list("household_number", flat=True)) - {""}))
        rows.append({
            "item": item, "what": item.label, "slum": item.slum.name, "house": house,
            "phase": PHASE_NAMES.get(item.phase, ""), "wrong": [text for text, _ in wrong],
            "wrong_mr": [text_mr or text for text, text_mr in wrong], "comment": event.comment if event else "",
            "on": shown_moment(item.rejected_on)[:10], "times": item.reminder_count, "new": item.reminded_on is None,
            "days": (now - item.rejected_on).days if item.rejected_on else 0,
            "saved_again": shown_moment(form_history.saved_again(item))[:10],
        })
    rows.sort(key=lambda row: -row["days"])
    return rows


def gap_groups(city_id):
    """[{en, mr, rows}] of the open gaps, the missing challans first. A challan whose photo is in Daily Reporting is
    left out, unless the data team wrote a note to the team about it."""
    groups = OrderedDict((kind, []) for kind, _ in SHOWN_KINDS)
    now = timezone.now()
    grace = timezone.localdate() - timedelta(days=settings.VERIFICATION_MONITORING_DAYS)
    open_gaps = list(Gap.objects.filter(city_id=city_id, closed_on__isnull=True).select_related("slum").order_by(
        "slum__name", "household_number", "phase"))
    came_in_daily, notes = in_daily(open_gaps), notes_of(open_gaps)
    for gap in open_gaps:
        note = notes[gap.pk][-1] if notes[gap.pk] else None
        if gap.pk in came_in_daily and note is None:
            continue
        if gap.kind == "no_monitoring" and note is None and (gap.detail.get("given") or "9999") > grace.isoformat():
            continue  # a visit is not expected the day the material is given
        day = gap.detail.get("given") or gap.detail.get("challan_day") or gap.detail.get("completed")
        groups[IN_DAILY if gap.pk in came_in_daily else gap.kind].append({
            "gap": gap, "slum": gap.slum.name, "house": gap.household_number, "phase": PHASE_NAMES.get(gap.phase, ""),
            "challan": gap.detail.get("challan") or "", "label": gap.detail.get("label") or "", "on": shown_day(day),
            "days": (now - gap.first_seen).days, "note": note.text if note else "",
            "new": gap.reminded_on is None or bool(note and note.created_on > gap.reminded_on),
        })
    return [{"kind": kind, "en": GAP_WORDS[kind][0], "mr": GAP_WORDS[kind][1], "rows": rows}
            for kind, rows in groups.items() if rows]


def safe(values):
    """Text that starts like a formula is kept as text."""
    return ["'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@") else value for value in values]


TODO_COLUMNS = (
    ("Slum", 30), ("City", 14), ("Household number", 18), ("What to update", 60), ("काय करायचे", 60),
    ("Paper", 30), ("Phase", 14), ("Why it is listed", 36), ("Checker's comment", 36), ("Date", 12),
    ("Days waiting", 12), ("New or from before", 16), ("In emails so far", 14),
)


def todo_rows(city_name, rejected, gaps):
    """Every paper still to do in the city, sent back and missing, new and from before: one row each."""
    rows = []
    for row in rejected:
        reasons = "; ".join(row["wrong"]) or row["comment"]
        again, again_mr = [text.format(row["saved_again"]) if row.get("saved_again") else "" for text in SAVED_AGAIN]
        rows.append([row["slum"], city_name, row["house"],
                     "Open this entry in the AVNI app and correct it: {}{}".format(reasons, again),
                     "AVNI ॲपमध्ये ही नोंद उघडून दुरुस्त करा: {}".format("; ".join(row["wrong_mr"]) or row["comment"]) + again_mr,
                     row["what"], row["phase"], "Sent back after checking", row["comment"], row["on"], row["days"],
                     "New" if row["new"] else "From before", row["times"]])
    for group in gaps:
        todo, todo_mr = GAP_TODO.get(group["kind"], (group["en"], group["mr"]))
        for row in group["rows"]:
            notes = [form_history.note(row["gap"].detail, shown_day, language) for language in (0, 1)]
            rows.append([row["slum"], city_name, row["house"], ". ".join(filter(None, (todo, notes[0]))),
                         ". ".join(filter(None, (todo_mr, notes[1]))),
                         "Challan {}".format(row["challan"]) if row["challan"] else row["label"], row["phase"],
                         group["en"], row["note"], row["on"], row["days"], "New" if row["new"] else "From before",
                         row["gap"].reminder_count])
    rows.sort(key=lambda values: (values[0], house_order(values[2])))
    return rows


def house_order(text):
    """Natural order of house numbers (12 before 101, 415A after 415), a challan's list by its first house."""
    first = str(text or "").split(",")[0].strip()
    digits = re.match(r"\d+", first)
    return (int(digits.group()) if digits else float("inf"), first)


def workbook(city_name, rejected, gaps):
    """The team's to-do list as an Excel file: every paper still to do, with slum, city, household number and what
    to update first."""
    book = Workbook()
    sheet = book.active
    sheet.title = "To do"
    sheet.append([title for title, _ in TODO_COLUMNS])
    for values in todo_rows(city_name, rejected, gaps):
        sheet.append(safe(values))
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, (_, width) in enumerate(TODO_COLUMNS):
        sheet.column_dimensions[chr(ord("A") + index)].width = width
    content = io.BytesIO()
    book.save(content)
    name = "to-do-{}-{}.xlsx".format(slugify(city_name), timezone.localdate().isoformat())
    return name, content.getvalue(), XLSX


def send_team(city_id, city_name, test_to=None):
    """One city's email, sent only when something came in since the last one (a paper sent back, or something
    found missing); it then lists that and what is still to correct from before. Nothing new, no email: the older
    items were in the earlier one. Returns the number of things listed, 0 when nothing was sent."""
    purpose = team_purpose(city_name)
    if not EmailPurpose.objects.filter(key=purpose).exists():
        reporting.note_slum("cities_without_team_email", city_name)
        if not test_to:
            return 0
    if not is_on(purpose) and not test_to:
        return 0
    rejected, gaps = rejected_rows(city_id), gap_groups(city_id)
    total = len(rejected) + sum(len(group["rows"]) for group in gaps)
    fresh = [row for row in rejected if row["new"]]
    pending = [row for row in rejected if not row["new"]]
    new_missing = sum(1 for group in gaps for row in group["rows"] if row["new"])
    if not total or not (fresh or new_missing):
        return 0
    again = Item.objects.filter(city_id=city_id, status=SENT_AGAIN).count()
    to, cc, bcc = contacts.recipients_for(purpose)
    if not to and not test_to:
        raise LookupError("No To contact on the email purpose {}".format(purpose))
    context = {
        "city": city_name, "fresh": fresh[:SHOWN], "fresh_total": len(fresh), "pending": pending[:SHOWN],
        "pending_total": len(pending), "total": total, "shown_rows": SHOWN, "again": again, "most": most_often(rejected),
        "gaps": [dict(group, total=len(group["rows"]), rows=group["rows"][:SHOWN]) for group in gaps],
    }
    new = len(fresh) + new_missing
    subject = "{}: {} papers to upload or correct in AVNI ({} new, {} still from before)".format(
        city_name, total, new, total - new)
    deliver(to, without(cc, to), subject, "verification/email/team_daily.html", context, test_to,
            [workbook(city_name, rejected, gaps)], bcc)
    if not test_to:
        stamp(rejected, gaps)
    return total


def most_often(rejected):
    """Who filled most of the papers still to correct, and where most of them are: said gently in the email, and only
    when there are a few (one mistake is nobody's pattern)."""
    if len(rejected) < 3:
        return None
    people = Counter(row["item"].uploaded_by for row in rejected if row["item"].uploaded_by)
    places = Counter(row["slum"] for row in rejected)
    person, person_count = people.most_common(1)[0] if people else ("", 0)
    place, place_count = places.most_common(1)[0]
    return {"person": person if person_count >= 2 else "", "person_count": person_count,
            "place": place if place_count >= 2 else "", "place_count": place_count, "total": len(rejected)}


def stamp(rejected, gaps, now=None):
    """Count the reminder; an item reminded often enough without a correction is escalated."""
    now = now or timezone.now()
    for row in rejected:
        item = row["item"]
        item.reminded_on, item.reminder_count = now, item.reminder_count + 1
        item.escalated = item.reminder_count >= settings.VERIFICATION_ESCALATE_AFTER
        item.save(update_fields=["reminded_on", "reminder_count", "escalated"])
        Event.objects.create(item=item, kind="reminded", created_on=now, fingerprint=item.fingerprint,
                             step_order=item.step_order, comment="Reminder {} to the team".format(item.reminder_count))
    for group in gaps:
        for row in group["rows"]:
            gap = row["gap"]
            gap.reminded_on, gap.reminder_count = now, gap.reminder_count + 1
            gap.save(update_fields=["reminded_on", "reminder_count"])


# -- weekly: the checkers and management --------------------------------------

def held_back(city_id):
    """Completed-looking households that cannot go to a donor yet: [{slum, house, missing}]."""
    rows = []
    slums = Item.objects.filter(city_id=city_id).values_list("slum_id", "slum__name").distinct()
    for slum_id, slum_name in sorted(set(slums), key=lambda pair: pair[1]):
        for entry in readiness.households(slum_id).values():
            if not entry["ready"]:
                rows.append({"slum": slum_name, "house": entry["number"], "missing": "; ".join(readiness.missing_of(entry))})
    return rows


def city_status(city_id, since):
    week = Event.objects.filter(item__city_id=city_id, created_on__gte=since)
    exceptions = [{
        "what": event.item.label, "slum": event.item.slum.name, "by": person(event.user),
        "category": EXCEPTION_NAMES.get(event.category, ""), "reason": event.comment,
    } for event in week.filter(kind="verified_exception").select_related("item__slum", "user")]
    exceptions += [{
        "what": "House {}, {} {}".format(gap.household_number, GAP_WORDS[gap.kind][0].lower(), PHASE_NAMES.get(gap.phase, "")).strip(),
        "slum": gap.slum.name, "by": person(gap.excepted_by), "category": EXCEPTION_NAMES.get(gap.exception_category, ""),
        "reason": gap.exception_reason,
    } for gap in Gap.objects.filter(city_id=city_id, closed_as="excepted", closed_on__gte=since).select_related("slum", "excepted_by")]
    items = {item.pk: item for item in Item.objects.filter(city_id=city_id)}
    cleared = Clearance.objects.filter(ready=True, slum__electoral_ward__administrative_ward__city_id=city_id)
    held = held_back(city_id)
    return {
        "verified": week.filter(kind__in=steps.PASSES).count(),
        "rejected": week.filter(kind="rejected").count(), "exceptions": exceptions,
        "escalated": [{"what": item.label, "slum": item.slum.name, "times": item.reminder_count}
                      for item in Item.objects.filter(city_id=city_id, escalated=True, status=REJECTED).select_related("slum")],
        "waiting_team": Item.objects.filter(city_id=city_id, status=REJECTED).count(),
        "gaps": still_missing(Gap.objects.filter(city_id=city_id, closed_on__isnull=True)).count(),
        "held": held[:SHOWN], "held_total": len(held),
        "changed": sorted("House {}".format(number) for _, number in figures.changed_after_allocation(cleared, items)),
    }


OVERVIEW_KINDS = (CHALLAN, AGREEMENT)


def week_by_kind(city_id, since, cache):
    """Per kind: what arrived, was checked at the first level, fully verified, sent back this week, and what waits now."""
    rows = []
    for kind in OVERVIEW_KINDS:
        items = Item.objects.filter(city_id=city_id, kind=kind).exclude(status=WITHDRAWN)
        events = Event.objects.filter(item__in=items, created_on__gte=since)
        chain = steps.chain(kind, city_id, cache)
        first = chain[0].order if chain else 1
        done = items.filter(status=VERIFIED, decided_on__gte=since)
        rows.append({
            "what": KIND_NAMES[kind] + "s", "arrived": events.filter(kind="arrived").count(),
            "checked": events.filter(kind__in=steps.PASSES, step_order=first).count(),
            "verified": done.count(), "exception": done.filter(exception=True).count(),
            "rejected": events.filter(kind="rejected").count(),
            "waiting": items.filter(status__in=OPEN_STATUSES).count(), "with_team": items.filter(status=REJECTED).count(),
            "total": items.count(), "all_verified": items.filter(status=VERIFIED).count(),
        })
    return rows


def status_mails(test_to=None):
    """[(to, cc, context)]: one weekly overview of every city, to the purpose's contacts."""
    if not is_on(STATUS) and not test_to:
        return []
    cache, now = steps.chains(), timezone.now()
    since = now - timedelta(days=7)
    cities = []
    for city_id, city_name in sorted(city_names().items(), key=lambda pair: pair[1]):
        levels = []
        for (step, _), items in due_items([(step, city_id) for step in city_steps(city_id, cache)], cache).items():
            days = [(now - item.due_since).days for item in items]
            levels.append({"what": KIND_NAMES[step.kind], "level": step.name, "waiting": len(items),
                           "late": sum(1 for day in days if day > step.due_days), "oldest": max(days)})
        kinds = week_by_kind(city_id, since, cache)
        row = city_status(city_id, since)
        row["sent_back"] = figures.sent_back(Item.objects.filter(city_id=city_id).select_related("slum"), since)
        if levels or any(kind["total"] for kind in kinds):
            cities.append((city_name, dict(row, levels=levels, kinds=kinds)))
    if not cities:
        return []
    to, cc = to_and_cc(STATUS, [])
    return [(to, cc, {"cities": cities, "since": shown_day(since.date().isoformat()), "until": shown_day(now.date().isoformat()),
                      "waiting": sum(level["waiting"] for _, row in cities for level in row["levels"]),
                      "link": link("overview")})]


def send_status(to, cc, context, test_to=None):
    deliver(to, cc, "Data verification: weekly overview, {} waiting".format(context["waiting"]),
            "verification/email/status_weekly.html", context, test_to)
