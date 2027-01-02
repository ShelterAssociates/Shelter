"""Invoices emails: the data team's Monday list of checks holding bills (with Excel), the requests section of their
daily email, and Accounts' daily note when the data team answered their requests."""

import datetime
import io
import logging
from collections import Counter

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Font

from helpers.services.send_email import send_email
from invoices import compose, desk, extra, shifted_bills
from invoices.models import ChangeRequest, CheckRequest, ShiftedBill
from mastersheet.sheet.challans import PHASE_NAMES
from notification.models import EmailPurpose
from notification.services import contacts
from verification.models import Gap

logger = logging.getLogger(__name__)
WEEKLY, ACCOUNTS, SHIFTED = "invoices_weekly_data", "invoices_accounts_daily", "invoices_shifted_bills"
OPEN = ("open", "corrected")
PAPER_KINDS = {"A3": ("challan", "Challan to check"), "A4": ("challan_house", "House on a challan to check"),
               "A38": ("agreement", "Agreement to check"), "A5": ("cancelled", "Agreement cancelled"),
               "A31": ("monitoring", "Monitoring visit needed or to check")}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def is_on(key):
    return EmailPurpose.objects.filter(key=key, is_active=True).exists()


def absolute(name, *args, **query):
    url = settings.BASE_APP_URL.rstrip("/") + reverse(name, args=args)
    return url + ("?" + "&".join("{}={}".format(key, value) for key, value in query.items()) if query else "")


def deliver(to, cc, subject, template, context, test_to=None, attachments=None):
    if test_to:
        context = dict(context, test_note="TEST. It would go to {}{}".format(
            ", ".join(to) or "nobody yet", ", CC " + ", ".join(cc) if cc else ""))
        to, cc, subject = [test_to], [], "[TEST] " + subject
    elif not to:
        raise LookupError("Nobody to send \"{}\" to: add a To contact on its email purpose".format(subject))
    else:
        cc = [address for address in list(cc) + list(getattr(settings, "VERIFICATION_ALWAYS_CC", [])) if address not in to]
    context = dict(context, home=absolute("invoices:dashboard"))
    send_email(to, subject, template_name=template, context=context, cc=sorted(set(cc)),
               plain_message="{}\n\n{}".format(subject, context["home"]), attachments=attachments)


def cities():
    from verification.services import scope

    return sorted(((city_id, setting.city) for city_id, setting in scope.settings_by_city().items()), key=lambda pair: str(pair[1]))


def in_city(rows, city_id):
    return rows.filter(slum__electoral_ward__administrative_ward__city_id=city_id)


def request_row(change, now):
    return {"house": change.household_number, "slum": change.slum.name, "what": change.get_what_display(),
            "material": change.material.name if change.material_id else "", "current": change.current_value,
            "asked": change.asked_value, "note": change.note, "bill": change.invoice.bill_number if change.invoice_id else "",
            "by": change.asked_by.get_full_name() or change.asked_by.username, "days": (now - change.asked_on).days,
            "status": change.get_status_display(), "answer": change.answer_note}


def data_section(city_id, since, now=None):
    """The requests from Accounts for the data team's daily email: new since `since`, and how many are open."""
    now = now or timezone.now()
    rows = in_city(ChangeRequest.objects.filter(status__in=OPEN), city_id).select_related(
        "slum", "material", "invoice", "asked_by").order_by("asked_on")
    from invoices.requests import close_checks

    close_checks()
    checks = CheckRequest.objects.filter(closed_on=None, item__city_id=city_id).select_related("item", "item__slum")
    if not rows.exists() and not checks.exists():
        return None
    return {
        "open": rows.count(), "oldest": (now - rows[0].asked_on).days if rows.exists() else 0,
        "new": [request_row(change, now) for change in rows if change.asked_on >= since],
        "checks": [{"what": check.what, "slum": check.item.slum.name, "days": (now - check.asked_on).days,
                    "new": check.asked_on >= since} for check in checks],
        "link": absolute("verification:tasks", tab="accounts"),
    }


def pending(city, day, now):
    """What holds bills in a city: [(kind, row)] for the Excel, and the counts for the email."""
    rows, papers, houses, oldest = [], Counter(), set(), None
    for card in desk.cards(city, day):
        for group in card["groups"]:
            if group["state"] == "ready":
                continue
            challan = group["challan"] or {}
            waited = (day - challan["day"]).days if challan.get("day") else None
            oldest = max(oldest or 0, waited or 0)
            seen = set()
            for problem in compose.reasons(group):
                house = problem.where.get("number", "")
                kind = PAPER_KINDS.get(problem.code)
                if kind is None or (kind[0], house) in seen:
                    continue
                seen.add((kind[0], house))
                papers[kind[0]] += 1
                held = [house] if house else [entry["number"] for entry in group["houses"].values()]
                houses.update((group["slum_id"], number) for number in held)
                rows.append([kind[1], str(city), group["slum"].name if group["slum"] else "", house, challan.get("number", ""),
                             PHASE_NAMES.get(group["phase"], group["phase"]), card["vendor"].name, problem.text, waited])
    return rows, papers, houses, oldest


def city_week(city, day, now):
    since = now - datetime.timedelta(days=7)
    rows, papers, houses, oldest = pending(city, day, now)
    requests = in_city(ChangeRequest.objects.all(), city.id).select_related("slum", "material", "invoice", "asked_by")
    still = requests.filter(status__in=OPEN).order_by("asked_on")
    for change in still:
        rows.append(["Change request", str(city), change.slum.name, change.household_number,
                     change.invoice.bill_number if change.invoice_id else "", "", change.get_what_display(),
                     "{} → {} {}".format(change.current_value, change.asked_value, change.note).strip(), (now - change.asked_on).days])
    checks = CheckRequest.objects.filter(closed_on=None, item__city_id=city.id).select_related("item", "item__slum", "vendor")
    for check in checks:
        rows.append(["Priority check", str(city), check.item.slum.name, check.item.household_number, "", "",
                     check.vendor.name if check.vendor_id else "", check.what, (now - check.asked_on).days])
    no_challan = Gap.objects.filter(city_id=city.id, kind="no_challan", closed_on=None).count()
    answered = requests.filter(answered_on__gte=since)
    return rows, {
        "city": str(city), "papers": {kind: papers.get(kind, 0) for kind in ("challan", "challan_house", "agreement", "monitoring")},
        "houses": len(houses), "oldest": oldest,
        "requests": {"open": still.count(), "oldest": (now - still[0].asked_on).days if still.exists() else 0,
                     "done": answered.filter(status="done").count(), "rejected": answered.filter(status="rejected").count()},
        "checks": checks.count(), "no_challan": no_challan,
    }


def workbook(rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "Pending"
    sheet.append(["What", "City", "Slum", "House", "Challan or bill", "Phase", "Vendor", "Details", "Days waiting"])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append([value if not isinstance(value, str) or not value.startswith(("=", "+", "-", "@")) else "'" + value
                      for value in row])
    sheet.freeze_panes = "A2"
    for column, width in zip("ABCDEFGHI", (24, 14, 24, 10, 16, 14, 28, 60, 12)):
        sheet.column_dimensions[column].width = width
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()


def weekly_mails(day, test_to=None, now=None):
    """[(to, cc, context, attachments)]: one Monday email to the data team, every city with something holding bills."""
    if not is_on(WEEKLY) and not test_to:
        return []
    now = now or timezone.now()
    found, rows = [], []
    for city_id, city in cities():
        try:
            city_rows, row = city_week(city, day, now)
        except Exception:  # noqa: BLE001 - one city must not stop the others' list
            logger.exception("Invoices weekly list for %s not built", city)
            continue
        if city_rows or row["no_challan"]:
            found.append(row)
            rows += city_rows
    if not found:
        return []
    to, cc, _ = contacts.recipients_for(WEEKLY)
    context = {"cities": found, "day": day.strftime("%d-%b-%Y"), "link": absolute("verification:tasks", tab="accounts"),
               "total": sum(row["houses"] for row in found)}
    name = "invoices-pending-{}.xlsx".format(day.isoformat())
    return [(to, cc, context, [(name, workbook(rows), XLSX)])]


def send_weekly(to, cc, context, attachments, test_to=None):
    deliver(to, cc, "Bills waiting for checks: {} house{} ({})".format(
        context["total"], "" if context["total"] == 1 else "s", context["day"]),
        "invoices/email/weekly_data.html", context, test_to, attachments)


def accountants(city_id):
    """Email addresses of the active Account users who cover this city."""
    from django.contrib.auth.models import User
    from verification.permissions import city_ids

    found = []
    for user in User.objects.filter(is_active=True, groups__name="Account").exclude(email="").distinct().order_by("id"):
        allowed = city_ids(user)
        if allowed is None or city_id in allowed:
            found.append(user.email)
    return found


def accounts_mails(since, day, test_to=None, now=None):
    """[(to, cc, context)]: once a day, the requests the data team answered, to the accountants of their cities (and the
    purpose's To): one email for the cities with the same readers. A city with nobody to tell is skipped."""
    if not is_on(ACCOUNTS) and not test_to:
        return []
    now = now or timezone.now()
    to_extra, cc, _ = contacts.recipients_for(ACCOUNTS)
    found = {}
    for city_id, city in cities():
        answered = in_city(ChangeRequest.objects.filter(answered_on__gte=since, status__in=("done", "rejected", "corrected")),
                           city_id).select_related("slum", "material", "invoice", "asked_by").order_by("answered_on")
        if not answered.exists():
            continue
        to = sorted(set(accountants(city_id)) | set(to_extra))
        if not to and not test_to:
            continue
        rows = [request_row(change, now) for change in answered]
        context = found.setdefault(tuple(to), {"cities": [], "answered": [], "link": absolute("invoices:requests")})
        context["cities"].append({"city": str(city), "answered": rows})
        context["answered"].extend(rows)
    return [(list(to), cc, context) for to, context in found.items()]


def send_accounts(to, cc, context, test_to=None):
    count = len(context["answered"])
    deliver(to, cc, "Invoices: the data team answered {} request{}".format(count, "" if count == 1 else "s"),
            "invoices/email/accounts_daily.html", context, test_to)


def shifted_mails(test_to=None):
    """[(to, cc, context)]: one email about every bill whose material was shifted and that nobody was told of yet."""
    if not is_on(SHIFTED) and not test_to:
        return []
    records = list(shifted_bills.untold())
    if not records:
        return []
    rows = [{"city": str(record.slum.electoral_ward.administrative_ward.city), "slum": record.slum.name, "challan": record.challan_number,
             "bill": record.invoice.bill_number, "vendor": str(record.invoice.vendor), "status": record.invoice.get_status_display(),
             "phase": record.get_phase_display(), "giver": record.giver_number, "receiver": record.receiver_number,
             "day": extra.day_text(record.shifted_on), "reason": record.reason, "changed": record.state == ShiftedBill.CHANGED,
             "link": absolute("invoices:invoice", record.invoice_id)} for record in records]
    to, cc, _ = contacts.recipients_for(SHIFTED)
    return [(to, cc, {"changed": [row for row in rows if row["changed"]], "waiting": [row for row in rows if not row["changed"]],
                      "records": records})]


def send_shifted(to, cc, context, test_to=None):
    """A record counts as told only once its email went."""
    count = len({row["link"] for row in context["changed"]})
    waiting = len({row["link"] for row in context["waiting"]})
    said = ["{} invoice{} changed to the new house".format(count, "" if count == 1 else "s")] if count else []
    said += ["{} invoice{} to look at".format(waiting, "" if waiting == 1 else "s")] if waiting else []
    deliver(to, cc, "Material shifted: " + ", ".join(said),
            "invoices/email/shifted_bills.html", context, test_to)
    if not test_to:
        for record in context["records"]:
            ShiftedBill.objects.filter(pk=record.pk).update(told=record.state)
