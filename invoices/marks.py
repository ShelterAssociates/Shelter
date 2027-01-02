"""Paper bill collected, payment date and notes: what the pages show of them, and marking many bills at once.
bills.py writes them, one event for each change."""

from django.utils import timezone

from invoices import bills
from invoices.access import as_id
from invoices.models import Invoice, InvoiceEvent

MAX_BILLS = 200
COLLECTED, NOT_COLLECTED, PAYMENT, NO_PAYMENT, NOTE, UNPAID = "collected", "uncollect", "payment", "no_payment", "note", "unpaid"
MANY = {COLLECTED: "Paper bill collected", NOT_COLLECTED: "Paper bill not collected", PAYMENT: "Payment date set"}


MARKED = ("entered", "paid")
PAYMENT_WORDS = {"entered": "Not paid", "paid": "Paid"}


def payment_badge(bill):
    """Green Paid or yellow Not paid; nothing for a draft or a cancelled bill."""
    if bill.status not in MARKED:
        return None
    if bill.status == "entered":
        return {"tone": "unpaid", "text": PAYMENT_WORDS["entered"]}
    return {"tone": "paid", "text": " ".join([PAYMENT_WORDS["paid"]] + ([bill.payment_date.strftime("%d-%m-%Y")] if bill.payment_date else []))}


def paper_badge(bill):
    """Red until the paper bill is collected, also on a paid bill."""
    if bill.status not in MARKED:
        return None
    if not bill.collected_on:
        return {"tone": "missing", "text": "Paper bill not collected"}
    return {"tone": "quiet", "text": "Paper bill collected " + timezone.localtime(bill.collected_on).strftime("%d-%m-%Y")}


def badges(bill):
    return [badge for badge in (payment_badge(bill), paper_badge(bill)) if badge]


def person(user):
    return (user.get_full_name() or user.username) if user else "System"


def moment(at):
    return timezone.localtime(at).strftime("%d-%b-%Y %H:%M") if at else ""


def day_shown(iso):
    """2026-12-05 of an event as 05-12-2026."""
    return "-".join(reversed(iso.split("-"))) if iso else "none"


def event_text(event):
    """The words of an event after its name: its comment, and the payment date it gave or changed."""
    found = []
    if event.kind == "payment":
        found.append("{} → {}".format(day_shown(event.before.get("payment_date")), day_shown(event.after.get("payment_date"))))
    elif event.kind == "paid" and event.after.get("payment_date"):
        found.append("payment date " + day_shown(event.after["payment_date"]))
    elif event.kind in ("unpaid", "cancelled") and event.before.get("payment_date"):
        found.append("payment date {} removed".format(day_shown(event.before["payment_date"])))
    return ". ".join(found + ([event.comment] if event.comment else []))


def notes_of(invoice_ids):
    """{invoice id: [note events]}, the newest first."""
    found = {}
    for event in InvoiceEvent.objects.filter(kind="note", invoice_id__in=invoice_ids).select_related("user").order_by("-id"):
        found.setdefault(event.invoice_id, []).append(event)
    return found


def notes_text(events):
    """A bill's notes in one cell of a file, the newest first."""
    return "\n".join("{}, {}: {}".format(moment(event.at), person(event.user), event.comment) for event in events)


def panel(invoice):
    """What the bill's page shows and allows."""
    return {
        "collected": bool(invoice.collected_on), "collected_on": moment(invoice.collected_on),
        "collected_by": person(invoice.collected_by) if invoice.collected_on else "",
        "can_collect": invoice.status in MARKED, "badges": badges(invoice),
        "payment_date": invoice.payment_date.isoformat() if invoice.payment_date else "",
        "payment_stop": bills.payment_stop(invoice), "bill_date": invoice.bill_date.isoformat(),
        "paid_on": moment(invoice.paid_on), "paid_by": person(invoice.paid_by) if invoice.paid_by_id else "",
        "can_unpay": invoice.status == "paid" and not bills.changed_there(invoice),
        "notes": [{"text": event.comment, "by": person(event.user), "at": moment(event.at)}
                  for event in notes_of([invoice.pk]).get(invoice.pk, [])],
    }


def act(invoice, user, data):
    """One mark asked for on the bill's page."""
    action, why = data.get("action"), data.get("reason")
    if action in (COLLECTED, NOT_COLLECTED):
        bills.set_collected(invoice, user, action == COLLECTED)
    elif action == PAYMENT:
        bills.set_payment_date(invoice, user, bills.payment_day(data.get("day")), why)
    elif action == NO_PAYMENT:
        bills.set_payment_date(invoice, user, None, why)
    elif action == NOTE:
        bills.add_note(invoice, user, data.get("text"))
    elif action == UNPAID:
        if bills.changed_there(invoice):
            raise bills.Refused(409, "This bill was copied from the old screen; change it there")
        bills.take_out_of_paid(invoice, user, str(why or ""))
    else:
        raise bills.Refused(400, "The page sent something unreadable; reload it")


def mark_many(user, ids, action, day=None):
    """(changed, already so, {reason: [bill numbers]}): every bill is checked and saved on its own."""
    if action not in MANY:
        raise bills.Refused(400, "Choose what to do with the ticked bills")
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise bills.Refused(400, "Tick the bills first")
    if len(ids) > MAX_BILLS:
        raise bills.Refused(400, "At most {} bills at a time".format(MAX_BILLS))
    day = bills.payment_day(day) if action == PAYMENT else None
    found = Invoice.objects.select_related("vendor").in_bulk([pk for pk in map(as_id, ids) if pk])
    changed, same, refused = 0, 0, {}
    for pk in ids:
        invoice = found.get(as_id(pk))
        if invoice is None or not bills.can_bill(user, bills.bill_city(invoice)):
            refused.setdefault("not a bill of your cities", []).append("a ticked bill")
            continue
        try:
            if action == PAYMENT:
                done = bills.set_payment_date(invoice, user, day, replace=False)[1]
            else:
                done = bills.set_collected(invoice, user, action == COLLECTED)[1]
            changed, same = changed + int(done), same + int(not done)
        except bills.Refused as problem:
            refused.setdefault(problem.message, []).append("{} ({})".format(invoice.bill_number, invoice.vendor.name))
    return changed, same, refused
