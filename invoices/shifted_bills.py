"""Bills follow a shift: when house 145's Phase 1 went to 150, the bill that has it names 150, for the same money.

work_out(slum)      what each shift asks of the bills, from the web app's copy only; nothing is written
follow(slum)        changes the bills without any doubt and keeps one ShiftedBill for every bill (the flag on the bill)
confirm / put_back  one click of Accounts: a paid bill, or a shift AVNI took back
after_sync()        the step of the nightly run, after the challans were changed

Only the house changes: quantity, rate, shares, totals and the paid state stay. A bill of the old screen changes there too."""

import datetime
import logging
from collections import defaultdict

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from invoices import bills, compose, extra, holding, money
from invoices.models import Invoice, InvoiceEvent, InvoiceHouse, ShiftedBill, house_key
from master.models import Slum
from mastersheet.models import InvoiceItems, household_list, stored_household_number
from mastersheet.sheet.challans import PHASE_NAMES
from notification.services import reporting

logger = logging.getLogger(__name__)
CHANGE = "change"       # without any doubt; the other states are those of ShiftedBill
MOST_ROUNDS = 5         # a phase that was shifted on again and again


def first_day():
    value = getattr(settings, "SHIFTED_BILLS_FROM", None)
    return datetime.date(*map(int, str(value).split("-"))) if value else None


def is_followed(shifted_on):
    """Whether bills follow a shift of this day."""
    first, day = first_day(), str(shifted_on or "")[:10]
    return bool(first and day and day >= first.isoformat())


# ---------- what a shift asks of the bills ----------

class Shift:
    """A phase of one house that went to other houses."""

    def __init__(self, phase, giver_uuid, giver_number, shifted_on):
        self.phase, self.giver_uuid, self.giver_number, self.shifted_on = phase, giver_uuid, giver_number, shifted_on
        self.receivers = {}     # {household uuid: number}

    @property
    def receiver_numbers(self):
        return sorted(self.receivers.values(), key=money.house_order)


def words(phase, giver, receiver, shifted_on):
    return "{} of house {} was shifted to house {} on {}".format(PHASE_NAMES.get(phase, phase), giver, receiver, extra.day_text(shifted_on))


def shifts_of(picture, slum_id, shifted):
    """[Shift] of a slum that are dated, from the first day on."""
    first, houses, found = first_day(), picture.slum(slum_id)["houses"], {}
    if first is None:
        return []
    for (key, phase), listed in shifted.receivers.items():
        for receiver, giver, shifted_on in listed:
            if not shifted_on or shifted_on < first:
                continue
            number = houses[giver]["number"] if giver in houses else key
            shift = found.setdefault((key, phase, shifted_on), Shift(phase, giver, number, shifted_on))
            shift.receivers[receiver] = houses[receiver]["number"] or "?"
    return list(found.values())


def work_out(slum, picture=None):
    """[{"shift", "invoice", "rows", "state", "reason", "challan"}] of every bill that has material shifted away since."""
    picture = picture or compose.Picture(slum.electoral_ward.administrative_ward.city, timezone.localdate())
    shifted = picture.shifted(picture.holding({slum.id}), slum.id)
    found = []
    for shift in shifts_of(picture, slum.id, shifted):
        by_bill = defaultdict(list)
        for row in rows_on_bills(slum, shift.giver_number, shift.phase):
            by_bill[row.line.invoice].append(row)
        for invoice, rows in by_bill.items():
            rows, doubt = the_shifted_ones(picture, shifted, slum.id, shift, rows)
            if rows:
                state, reason = judge(picture, shifted, slum, shift, invoice, rows, doubt)
                found.append({"shift": shift, "invoice": invoice, "rows": rows, "state": state, "reason": reason,
                              "challan": rows[0].line.challan_number})
    return found


def rows_on_bills(slum, number, phase):
    """The rows of a house's phase on real bills that count; extra material is never the shifted one."""
    rows = InvoiceHouse.objects.filter(slum=slum, household_key=house_key(number), phase=phase, is_active=True,
                                       line__invoice__is_practice=False).exclude(line__invoice__status="cancelled")
    return [row for row in rows.select_related("line__invoice__vendor", "line__material").order_by("id")
            if not (row.verified_at_save or {}).get("extra")]


def the_shifted_ones(picture, shifted, slum_id, shift, rows):
    """(the rows that are the shifted delivery, whether it cannot be told for one of them)."""
    data, found, doubt = picture.slum(slum_id), [], False
    receiver = next(iter(shift.receivers))
    house = data["houses"][receiver]
    days = [day for day in (house["toilet"]["dates"].get(shift.phase), (house["came_from"].get(shift.phase) or {}).get("day")) if day]
    for row in rows:
        stored = holding.stored(row)
        state = shifted.same_delivery(stored, shift.giver_uuid, shift.shifted_on, receiver, shift.phase, row.material_id, None, days)
        if stored.challan_date is None and stored.source == "copied":       # an item may have another name on an old bill
            state = holding.HELD if shifted.only_delivery(stored, data["houses"].get(shift.giver_uuid), shift.phase, days) else holding.ASK
        if state:
            found.append(row)
            doubt = doubt or state == holding.ASK
    return found, doubt


def onward(shifted, uuid, number, phase, seen=()):
    """The receiving house and every house its material went on to."""
    found = {uuid}
    for other, giver, _ in shifted.receivers.get((house_key(number), phase), ()):
        if other not in seen and other != uuid:
            found |= onward(shifted, other, shifted.houses[other]["number"] or "?", phase, tuple(seen) + (uuid,))
    return found


def judge(picture, shifted, slum, shift, invoice, rows, doubt):
    """(what to do with the bill, why not by itself)."""
    numbers, name = shift.receiver_numbers, PHASE_NAMES.get(shift.phase, shift.phase)
    if len(numbers) > 1:
        return ShiftedBill.CHECK, "{} of house {} went to houses {}: the bill has one quantity for it. Save the bill again with its " \
                                  "challans as they are now".format(name, shift.giver_number, " and ".join(numbers))
    receiver, number = next(iter(shift.receivers.items()))
    if doubt or any((row.verified_at_save or {}).get(key) for row in rows for key in ("part", "period")):
        return ShiftedBill.CHECK, "It cannot be told whether the bill has the {} material that went to house {}, or another delivery of " \
                                  "house {}. Compare the dates in AVNI with the bill".format(name, number, shift.giver_number)
    other = InvoiceHouse.objects.filter(slum=slum, household_key=house_key(number), phase=shift.phase, is_active=True).exclude(
        shifted_from=shift.giver_number).select_related("line__invoice").order_by("id")
    other = next((row for row in other if not (row.verified_at_save or {}).get("extra")), None)
    if other is not None:
        return ShiftedBill.CHECK, "House {} is already on bill {} for its {}".format(number, other.line.invoice.bill_number, name)
    challans = {challan["uuid"]: challan for challan in picture.slum(slum.id)["challans"]}
    for row in rows:
        challan = challans.get(row.line.challan_uuid)
        if challan is not None and not onward(shifted, receiver, number, shift.phase) & set(challan["house_uuids"]):
            return ShiftedBill.CHALLAN, "The bill changes when the challan does: in AVNI challan {} still names house {}, not {} " \
                                        "(Sanitation desk, Shifted houses)".format(challan["number"], shift.giver_number, number)
    if invoice.source == "copied" and invoice.old_invoice_id and not old_items(invoice, slum, shift.phase, shift.giver_number):
        return ShiftedBill.CHECK, "House {} is not found for {} on the bill in the old screen".format(shift.giver_number, name)
    if invoice.status == "paid":
        return ShiftedBill.CONFIRM, "The bill is paid: Accounts change the house with one click, and it stays paid"
    return CHANGE, ""


# ---------- the bill itself ----------

def old_items(invoice, slum, phase, number):
    """The old screen's items that have this house for this phase."""
    from invoices.copying import OLD_PHASES, material_phase_of

    items = InvoiceItems.objects.filter(invoice_id=invoice.old_invoice_id, slum=slum).select_related("material_type").order_by("id")
    return [item for item in items if OLD_PHASES.get(item.phase or "", material_phase_of(item)) == phase
            and any(house_key(value) == house_key(number) for value in household_list(item.household_numbers))]


def change_old_bill(invoice, slum, phase, before, after):
    """The same house on the old screen's bill, so that both say one thing and the next copy finds no change."""
    from invoices.copying import fingerprint
    from mastersheet.models import Invoice as OldInvoice

    if invoice.source != "copied" or not invoice.old_invoice_id:
        return
    OldInvoice.objects.select_for_update().get(pk=invoice.old_invoice_id)
    for item in old_items(invoice, slum, phase, before):
        numbers = [stored_household_number(after) if house_key(value) == house_key(before) else value
                   for value in household_list(item.household_numbers)]
        InvoiceItems.objects.filter(pk=item.pk).update(household_numbers=numbers)
    invoice.old_fingerprint = fingerprint(OldInvoice.objects.get(pk=invoice.old_invoice_id))


def sponsor_of(picture, slum, house):
    projects = picture.sponsor_projects(house["sponsor"], slum)
    return {"sponsor": house["sponsor"], "sponsor_project": projects[0] if len(projects) == 1 else None,
            "avni_sponsor_name": (house["avni_sponsor"] or "")[:200]}


def change_house(picture, invoice, rows, slum, phase, before, house, came_from, user, comment):
    """Puts `house` in the place of house `before` on these rows of a bill. The money is not touched."""
    number, copied = house["number"], invoice.source == "copied"
    summary = bills.summary(invoice)
    for row in rows:
        old_uuid = row.household_uuid
        row.household_number, row.shifted_from = number, ", ".join(came_from[:1])[:20]
        row.verified_at_save = dict({key: value for key, value in (row.verified_at_save or {}).items() if key != "came_from"},
                                    **({"came_from": came_from} if came_from else {}))
        if not copied:      # a copied bill never had them
            row.household_uuid = house["uuid"]
            for name, value in sponsor_of(picture, slum, house).items():
                setattr(row, name, value)
            invoice.typed_quantities = {
                ":".join([house["uuid"]] + key.split(":")[1:]) if old_uuid and key.split(":")[0] == old_uuid else key: value
                for key, value in (invoice.typed_quantities or {}).items()}
        row.save()
    change_old_bill(invoice, slum, phase, before, number)
    invoice.version += 1
    invoice.save()
    InvoiceEvent.objects.create(invoice=invoice, kind="shifted", user=user, before=summary, after=bills.summary(invoice), comment=comment)


def change(picture, slum, one, user):
    """The bill of one finding now names the house that has the material."""
    shift = one["shift"]
    invoice = bills.row_of(one["invoice"])
    if invoice.status not in ("draft", "entered", "paid"):
        raise bills.Refused(409, "This bill is {} now".format(invoice.get_status_display().lower()))
    receiver, number = next(iter(shift.receivers.items()))
    data = picture.slum(slum.id)
    came_from = holding.ancestors(data["houses"], data["given_by"], receiver, shift.phase) or [shift.giver_number]
    rows = list(InvoiceHouse.objects.select_for_update().filter(pk__in=[row.pk for row in one["rows"]], household_key=house_key(shift.giver_number)))
    if len(rows) != len(one["rows"]):
        raise bills.Refused(409, "This bill changed meanwhile. Reload it")
    change_house(picture, invoice, rows, slum, shift.phase, shift.giver_number, data["houses"][receiver], came_from, user,
                 "{}. This bill names house {} now; the amounts are the same".format(words(shift.phase, shift.giver_number, number, shift.shifted_on), number))


# ---------- keeping it ----------

def keep(slum, one, state, reason="", user=None):
    shift = one["shift"]
    record = ShiftedBill.objects.filter(invoice=one["invoice"], slum=slum, phase=shift.phase, giver_number=shift.giver_number,
                                        receiver_number=", ".join(shift.receiver_numbers)[:100]).first()
    record = record or ShiftedBill(invoice=one["invoice"], slum=slum, phase=shift.phase, giver_number=shift.giver_number,
                                   receiver_number=", ".join(shift.receiver_numbers)[:100])
    if record.pk and record.state == state and record.reason == reason and record.shifted_on == shift.shifted_on and state != ShiftedBill.CHANGED:
        return None
    if record.state in (ShiftedBill.PUT_BACK, ShiftedBill.CLOSED, ShiftedBill.TAKEN_BACK):
        record.told, record.found_on = "", timezone.now()       # the same shift once more is news
    record.giver_uuid, record.receiver_uuid = shift.giver_uuid or "", next(iter(shift.receivers)) if len(shift.receivers) == 1 else ""
    record.shifted_on, record.challan_number, record.state, record.reason = shift.shifted_on, one["challan"], state, reason
    if state == ShiftedBill.CHANGED:
        record.changed_on, record.changed_by = timezone.now(), user
    record.save()
    return record


def follow(slum):
    """Every shift of a slum carried to the bills: [ShiftedBill] that are new or changed."""
    found = {}
    with transaction.atomic():
        Slum.objects.select_for_update().filter(pk=slum.pk).values_list("pk", flat=True).first()        # one run at a time
        for _ in range(MOST_ROUNDS):
            picture = compose.Picture(slum.electoral_ward.administrative_ward.city, timezone.localdate())
            listed = work_out(slum, picture)
            ready = [one for one in listed if one["state"] == CHANGE]
            for one in ready:
                change(picture, slum, one, None)
                record = keep(slum, one, ShiftedBill.CHANGED)
                found[record.pk] = record
            if not ready:
                break
        standing = set()
        for one in listed:
            record = keep(slum, one, one["state"], one["reason"])
            if record:
                found[record.pk] = record
            standing.add((one["invoice"].pk, one["shift"].phase, one["shift"].giver_number, ", ".join(one["shift"].receiver_numbers)[:100]))
        for record in no_longer(slum, picture, standing):
            found[record.pk] = record
    return list(found.values())


def no_longer(slum, picture, standing):
    """Records whose reason is gone: nothing waits any more, or AVNI took back a shift whose bill was changed."""
    shifted = picture.shifted(picture.holding({slum.id}), slum.id)
    changed = []
    for record in ShiftedBill.objects.filter(slum=slum, state__in=ShiftedBill.SHOWN):
        if (record.invoice_id, record.phase, record.giver_number, record.receiver_number) in standing:
            continue
        said = any(uuid == record.receiver_uuid for uuid, giver, day in shifted.receivers.get((house_key(record.giver_number), record.phase), ()))
        if record.state in (ShiftedBill.CHANGED, ShiftedBill.TAKEN_BACK):
            on_bill = rows_from(record).exists()
            state = ShiftedBill.CLOSED if not on_bill else ShiftedBill.CHANGED if said else ShiftedBill.TAKEN_BACK
        else:
            state = ShiftedBill.CLOSED
        if state == record.state:
            continue
        record.state, record.reason = state, "" if state != ShiftedBill.TAKEN_BACK else (
            "AVNI no longer says that {} of house {} went to house {}, and this bill names house {}. If the shift was a mistake, put house {} "
            "back".format(record.get_phase_display(), record.giver_number, record.receiver_number, record.receiver_number, record.giver_number))
        record.save()
        changed.append(record)
    return changed


def rows_from(record):
    return InvoiceHouse.objects.filter(line__invoice_id=record.invoice_id, slum_id=record.slum_id, phase=record.phase,
                                       household_key=house_key(record.receiver_number), shifted_from=record.giver_number)


def own_record(record, user, state):
    record = ShiftedBill.objects.select_for_update().select_related("slum").get(pk=record.pk)
    bills.own_bill(record.invoice, user)
    if record.state != state:
        raise bills.Refused(409, "This was done meanwhile: {}".format(record.get_state_display().lower()))
    return record


def confirm(record, user):
    """Accounts agree that a paid bill names the new house."""
    with transaction.atomic():
        record = own_record(record, user, ShiftedBill.CONFIRM)
        picture = compose.Picture(record.slum.electoral_ward.administrative_ward.city, timezone.localdate())
        one = next((one for one in work_out(record.slum, picture) if one["invoice"].pk == record.invoice_id and one["shift"].phase == record.phase
                    and one["shift"].giver_number == record.giver_number and one["state"] == ShiftedBill.CONFIRM), None)
        if one is None:
            raise bills.Refused(409, "AVNI says something else about this shift now. It is looked at again after the next sync")
        change(picture, record.slum, one, user)
        return keep(record.slum, one, ShiftedBill.CHANGED, user=user)


def put_back(record, user):
    """The shift was a mistake: the bill names the first house again."""
    with transaction.atomic():
        record = own_record(record, user, ShiftedBill.TAKEN_BACK)
        picture = compose.Picture(record.slum.electoral_ward.administrative_ward.city, timezone.localdate())
        house = picture.slum(record.slum_id)["houses"].get(record.giver_uuid)
        invoice, rows = bills.row_of(record.invoice), list(rows_from(record).select_for_update())
        if house is None or not rows or invoice.status == "cancelled":
            raise bills.Refused(409, "House {} cannot be put back on this bill".format(record.giver_number))
        change_house(picture, invoice, rows, record.slum, record.phase, record.receiver_number, house, [], user,
                     "House {} put back in the place of house {}: the shift was taken back in AVNI".format(record.giver_number, record.receiver_number))
        record.state, record.reason, record.changed_on, record.changed_by = ShiftedBill.PUT_BACK, "", timezone.now(), user
        record.save()
        return record


def came_from_of(old_id):
    """{(slum id, house key, phase): first house} of an old-screen bill that was changed for a shift, for its next copy."""
    return {(record.slum_id, house_key(record.receiver_number), record.phase): record.giver_number for record in ShiftedBill.objects.filter(
        invoice__old_id=old_id, state__in=(ShiftedBill.CHANGED, ShiftedBill.TAKEN_BACK))}


# ---------- after a sync ----------

def slums_to_read():
    """Slums with a bill and a shift, or with a bill that was changed for one."""
    from sanitation_desk.services import shifted_challans

    billed = InvoiceHouse.objects.filter(is_active=True).order_by().values("slum_id")
    return Slum.objects.filter(pk__in=billed).filter(pk__in=shifted_challans.slums_to_read().values("pk")) | Slum.objects.filter(
        pk__in=ShiftedBill.objects.filter(state__in=ShiftedBill.SHOWN).order_by().values("slum_id"))


def after_sync(from_date=None):
    """The step after the nightly sync. A slum that fails is reported, and the others go on."""
    if first_day() is None:
        return 0
    counts = defaultdict(int)
    for slum in slums_to_read().distinct().order_by("name", "pk"):
        with reporting.record(slum=slum.name):
            try:
                for record in follow(slum):
                    counts[record.state] += 1
            except Exception as problem:  # noqa: BLE001 - reported on the run; the next slum goes on
                logger.exception("Shifted houses on bills of slum %s not worked out", slum.pk)
                reporting.fail(problem)
    reporting.note(**counts)
    return sum(counts.values())


# ---------- the flag ----------

def shown(invoice):
    """[ShiftedBill] the bill's page says, with the words and the button of each."""
    found = []
    for record in invoice.shifted.filter(state__in=ShiftedBill.SHOWN).select_related("changed_by", "slum").order_by("id"):
        record.words = words(record.phase, record.giver_number, record.receiver_number, record.shifted_on)
        record.button = {ShiftedBill.CONFIRM: ("confirm", "Change {} to {}".format(record.giver_number, record.receiver_number)),
                         ShiftedBill.TAKEN_BACK: ("put-back", "Put house {} back".format(record.giver_number))}.get(record.state)
        found.append(record)
    return found


def flags(bills_shown):
    """Gives each bill of a list its `shift_flag`: {"text", "tone"} or None; what waits comes before what was changed."""
    found = {}
    for record in ShiftedBill.objects.filter(invoice__in=[bill.pk for bill in bills_shown], state__in=ShiftedBill.SHOWN):
        found.setdefault(record.invoice_id, []).append(record)
    for bill in bills_shown:
        records = found.get(bill.pk, ())
        waiting = [record for record in records if record.state != ShiftedBill.CHANGED]
        first = (waiting or list(records) or [None])[0]
        bill.shift_flag = first and {
            "text": "Material shifted: look" if waiting else "House changed", "tone": "unpaid" if waiting else "shifted",
            "title": "\n".join("{}. {}".format(words(one.phase, one.giver_number, one.receiver_number, one.shifted_on), one.get_state_display())
                               for one in records)}


def untold():
    """What the next email says: bills whose state is not the one the last email said."""
    rows = ShiftedBill.objects.filter(state__in=ShiftedBill.SHOWN).exclude(told=F("state")).exclude(invoice__status="cancelled")
    return rows.select_related("invoice__vendor", "slum__electoral_ward__administrative_ward__city__name").order_by("slum__name", "invoice_id", "id")


def waiting_in(city):
    """How many bills of a city wait for a person because of a shift."""
    return ShiftedBill.objects.filter(state__in=ShiftedBill.WAITING, slum__electoral_ward__administrative_ward__city=city).values("invoice").distinct().count()
