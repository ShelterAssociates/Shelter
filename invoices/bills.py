"""The only writer of bills: build a draft on the server, save it, mark it paid, cancel it; every step logged."""

import datetime
import re
from decimal import Decimal

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from invoices import checks, compose, dashboard, elsewhere, holding, money, periods, switch
from invoices.models import (OFF, TRIAL, ChangeRequest, CheckRequest, DeletedTrialBill, Invoice, InvoiceEvent, InvoiceHouse,
                             InvoiceLine, Vendor, bill_key, house_key, plain)
from master.models import Slum
from mastersheet.models import Invoice as OldInvoice
from mastersheet.sheet import not_given
from sponsor.models import SponsorProjectDetails
from survey.models import Record
from utils.asked import plain_text
from verification.permissions import city_ids

AMOUNT = re.compile(r"^\d{1,12}(\.\d{1,2})?$")
MIN_REASON = 5
MIN_CANCEL_REASON = 10


class Unchanged(Exception):
    """A save that would write exactly what is stored: rolled back, nothing written."""


class Refused(Exception):
    def __init__(self, status, message, remarks=()):
        super().__init__(message)
        self.status, self.message, self.remarks = status, message, list(remarks)


def alert_developer(subject, body):
    """An email at once, for what only a bug can cause."""
    send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, settings.INVOICES_ALERT_TO, fail_silently=True)


def bill_city(invoice):
    """The city of the bill's houses (its lines' slums); the vendor's city for a bill without lines."""
    line = invoice.lines.select_related("slum__electoral_ward__administrative_ward__city").first() if invoice.pk else None
    return line.slum.electoral_ward.administrative_ward.city if line else invoice.vendor.city


def withdraw_requests(invoice, user, why):
    from invoices.models import ChangeRequestEvent

    for request in invoice.change_requests.filter(status__in=("open", "corrected")):
        request.status, request.answered_by, request.answered_on, request.answer_note = "withdrawn", user, timezone.now(), why
        request.save()
        ChangeRequestEvent.objects.create(request=request, kind="withdrawn", user=user, comment=why)


def can_bill(user, city):
    if user.is_superuser:
        return True
    if not user.groups.filter(name="Account").exists():
        return False
    allowed = city_ids(user)
    return allowed is None or city.id in allowed


def amount(value, name, required=True):
    text = str(value if value is not None else "").strip().replace(",", "")
    if not text:
        if required:
            raise Refused(400, "{} is needed".format(name))
        return None
    if not AMOUNT.match(text):
        raise Refused(400, "{} must be an amount in rupees with at most 2 decimals".format(name))
    return Decimal(text)


def bill_day(value):
    try:
        return datetime.datetime.strptime(str(value or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise Refused(400, "Bill date must be a date")


def allocations(slum_ids):
    """{slum id: {house number: [(project, sponsor id)]}} from SponsorProjectDetails."""
    found = {}
    for details in SponsorProjectDetails.objects.filter(slum_id__in=list(slum_ids)).select_related("sponsor_project"):
        for number in details.household_code or []:
            found.setdefault(details.slum_id, {}).setdefault(house_key(number), []).append(
                (details.sponsor_project, details.sponsor_id))
    return found


def picture_for(pictures, city, day, user):
    """One Picture per city of the bill, made only for a city the user bills for."""
    if city.id not in pictures:
        if not can_bill(user, city):
            raise Refused(403, "You do not bill for this city")
        pictures[city.id] = compose.Picture(city, day)
    return pictures[city.id]


def held_remarks(groups, card, vendor, picture, invoice, practice):
    """A1: houses left out because another bill already holds them for a material. A35 as a remark when AVNI changed an
    extra delivery after it was billed."""
    found, slum_ids = [], {group["slum_id"] for group in groups}
    for group in groups:
        for entry in group["houses"].values():
            if not checks.billable(entry, group["phase"], vendor):
                continue
            for material in card:
                hold = picture.hold_of(group, entry, material, vendor, invoice, practice, slum_ids) if material.phase == group["phase"] else None
                if hold is None or hold.state != holding.HELD:
                    continue
                found.append(checks.remark("A1", hold.text, checks.REMARK, house=entry["uuid"], material=material.id))
                if hold.changed:
                    found.append(checks.remark("A35", hold.changed, checks.REMARK, house=entry["uuid"], number=entry["number"]))
    return found


def build(data, user, invoice=None, today=None, require_number=True, real=False):
    """The draft bill for what the page sent: only the paper's fields and the chosen groups are taken from it."""
    today = today or datetime.date.today()
    if invoice is not None and invoice.pk and not can_bill(user, bill_city(invoice)):
        raise Refused(403, "You do not bill for this city")
    from invoices.access import as_id

    vendor_id = as_id(data.get("vendor"))
    vendor = Vendor.objects.filter(pk=vendor_id).first() if vendor_id else None
    if vendor is None:
        raise Refused(400, "Pick a vendor")
    if not vendor.is_active and (invoice is None or not invoice.pk):
        raise Refused(409, "{} is switched off. Switch it on in Vendors and rates to bill it.".format(vendor.name))
    for name in ("reasons", "sponsor_projects"):
        if not isinstance(data.get(name) or {}, dict):
            raise Refused(400, "The page sent something unreadable; reload it")
    number = " ".join(plain(data.get("bill_number") or "").split())
    if (require_number and not number) or len(number) > 100:
        raise Refused(400, "Type the bill number (at most 100 characters)")
    day = bill_day(data.get("bill_date"))
    transport, loading = amount(data.get("transport") or "0", "Transport"), amount(data.get("loading") or "0", "Loading")
    total = amount(data.get("bill_total"), "Total on the bill", required=False)
    chosen = data.get("groups") or []
    if not isinstance(chosen, list) or not chosen or len(chosen) > 100:
        raise Refused(400, "Pick at least one challan")
    cities, groups, pictures, picked, moved, stored = set(), [], {}, set(), [], houses_on_challans(invoice)
    for item in chosen:
        if not isinstance(item, dict):
            raise Refused(400, "Unknown group")
        if item.get("challan") and str(item["challan"]) in picked:
            continue
        if item.get("challan"):
            picked.add(str(item["challan"]))
            slum_id = Record.objects.filter(external_id=str(item["challan"]), kind="subject",
                                                    is_voided=False).values_list("slum_id", flat=True).first()
            slum = Slum.objects.filter(pk=slum_id).select_related("electoral_ward__administrative_ward__city").first()
            if slum is None:
                raise Refused(400, "Challan not found in the synced copy")
            city = slum.electoral_ward.administrative_ward.city
            picture = picture_for(pictures, city, day, user)
            some = item.get("houses")
            if some is not None:
                if picture.one_sponsor:
                    raise Refused(400, "In {} a challan is billed whole (one sponsor per challan)".format(city))
                if not isinstance(some, list) or not some:
                    raise Refused(400, "Pick the houses of the challan")
                some = {str(uuid) for uuid in some}
            challan, on_slum = picture.find_challan(str(item["challan"]))
            if challan is None:
                raise Refused(400, "Challan not found in the synced copy")
            left = {uuid: rows for uuid, rows in stored.get(challan["uuid"], {}).items() if uuid not in challan["house_uuids"]}
            if left:
                some, change = houses_now(picture, challan, on_slum, some, stored[challan["uuid"]], left, vendor, invoice.status)
                moved.append(change)
            group = picture.challan_group(challan, on_slum, some, vendor)
            if some is not None and len(group["houses"]) != len(some):      # sent by hand: never on the bill
                raise Refused(400, "A house picked is not on challan {}".format(group["challan"]["number"]))
        else:
            slum_id = as_id(item.get("slum"))
            slum = Slum.objects.filter(pk=slum_id).select_related(
                "electoral_ward__administrative_ward__city").first() if slum_id else None
            houses = item.get("houses")
            if slum is None or item.get("phase") not in ("p1", "p2", "st", "p3") or not isinstance(houses, list) or not houses:
                raise Refused(400, "Pick a slum, a phase and houses")
            city = slum.electoral_ward.administrative_ward.city
            picture = picture_for(pictures, city, day, user)
            group = compose.toilet_group(city, vendor, slum, item["phase"], day, [str(uuid) for uuid in houses], picture)
        cities.add(city)
        groups.append(group)
    if len(cities) != 1:
        raise Refused(400, "A bill covers one city")
    city = cities.pop()
    if vendor.city_id != city.id:
        raise Refused(400, "{} is a vendor of {}; pick a vendor of {}".format(vendor.name, vendor.city, city))
    if invoice is not None and invoice.pk and invoice.vendor_id != vendor.id and invoice.lines.exists():
        raise Refused(400, "The vendor of a saved bill does not change; cancel it and start a new one")
    picture = pictures[city.id]
    card = picture.card(vendor, compose.kept_materials(invoice))
    typed, kept = typed_quantities(data, picture, groups)
    mode = switch.mode_for(city)
    practice = False if real else (invoice.is_practice if invoice is not None and invoice.pk else mode == TRIAL)
    reasons = {str(code): str(text).strip() for code, text in (data.get("reasons") or {}).items()}
    elsewhere.begin(picture, reasons, groups)
    questions, answers = elsewhere.remarks(picture, vendor, invoice, practice)
    reasons = dict({code: text for code, text in reasons.items() if not elsewhere.is_answer(code)}, **answers)
    lines = compose.lines(vendor, groups, day, invoice, picture, typed, practice)
    picks = data.get("sponsor_projects") or {}
    for line in lines:
        for house in line["houses"]:
            wanted = str(picks.get(house["uuid"], ""))
            choice = [project for project in house["sponsor_projects"] if str(project.id) == wanted]
            if choice:
                house["sponsor_project"] = choice[0]
    figures = money.bill([line["figures"] for line in lines], transport, loading, total)
    slum_ids = {group["slum_id"] for group in groups}
    draft = {
        "vendor": vendor, "city": city, "bill_number": number, "bill_key": bill_key(number), "bill_date": day,
        "bill_total": total, "transport": transport, "loading": loading, "groups": groups, "lines": lines, "card": card,
        "figures": figures, "invoice": invoice, "today": today, "practice": practice, "mode": mode,
        "held": held_remarks(groups, card, vendor, picture, invoice, practice),
        "allocations": allocations({group["slum_id"] for group in groups}),
        "completed_not_given": not_given.with_bills(not_given.for_slums(slum_ids, dashboard.not_given_since(today))),
        "reasons": reasons,
        "typed": kept, "moved": moved,
    }
    draft["not_checked"] = checks.not_checked(draft, houses_on(invoice))
    draft["remarks"] = monitoring_remarks([r for r in questions if r.kind != checks.REMARK] + checks.remarks(
        draft) + [r for r in questions if r.kind == checks.REMARK] + typed_remarks(typed, groups, lines) + (
        old_screen_remarks(lines, picture.billed(slum_ids, invoice, only_copied=True)) if practice else []),
        draft["not_checked"], invoice, real)
    draft["remarks"] += [checks.remark("A36", change["text"], challan=change["challan"], houses=change["numbers"]) for change in moved]
    if not number:
        draft["remarks"].insert(0, checks.remark("A20", "Type the bill number written on the vendor's bill"))
    return draft


def houses_on_challans(invoice):
    """{challan uuid: {household uuid: [stored house row]}} of a saved bill."""
    found = {}
    if invoice is not None and invoice.pk:
        for row in InvoiceHouse.objects.filter(line__invoice=invoice).exclude(line__challan_uuid="").select_related("line"):
            found.setdefault(row.line.challan_uuid, {}).setdefault(row.household_uuid, []).append(row)
    return found


THEN = {"paid": ". The bill is paid: an administrator has to take it out of paid before it can be changed", "cancelled": ""}


def houses_now(picture, challan, slum_id, some, had, left, vendor, status):
    """(the houses of the challan the bill has now, what changed) when AVNI took houses of a saved bill off the challan.

    some: the houses the page sent, None for the whole challan; had: {uuid: rows} of the challan on the saved bill, left: those of
    them that are gone. The houses that
    came in their place are the ones their material went to or came from; when AVNI does not say, the houses new on the challan
    with the bill's sponsor. The page shows it (A36) before the bill can be saved."""
    houses, gone = picture.slum(slum_id)["houses"], sorted({rows[0].household_number for rows in left.values()}, key=money.house_order)
    new = [uuid for uuid in challan["house_uuids"] if uuid in houses and uuid not in had]
    keys = {house_key(number) for number in gone}
    sources_of = {key for rows in left.values() for row in rows for key in holding.came_from(holding.stored(row))}
    linked = [uuid for uuid in new if house_key(houses[uuid]["number"] or "?") in sources_of or keys.intersection(
        house_key(number) for number in holding.ancestors(houses, picture.slum(slum_id)["given_by"], uuid, challan["phase"]))]
    sponsors = {row.avni_sponsor_name for rows in left.values() for row in rows}
    came = linked or [uuid for uuid in new if houses[uuid]["avni_sponsor"][:200] in sponsors]
    group = picture.challan_group(challan, slum_id, came, vendor)
    came = [uuid for uuid in came if checks.billable(group["houses"][uuid], challan["phase"], vendor)]
    now = None if some is None else {uuid for uuid in some if uuid in challan["house_uuids"]}.union(came)
    numbers = sorted({houses[uuid]["number"] for uuid in came}, key=money.house_order)
    text = "AVNI changed challan {} since this bill was saved: {} {} no longer on it, {}{}".format(
        challan["number"], checks.houses_text(gone), "is" if len(gone) == 1 else "are",
        "{} {} on it now and on this bill instead".format(checks.houses_text(numbers), "is" if len(numbers) == 1 else "are") if numbers
        else "and no other house takes the place", THEN.get(status, ". Look at the houses and the total, then save"))
    return now, {
        "key": "{}:{}".format(challan["uuid"], ",".join(gone + ["now"] + numbers)), "challan": challan["uuid"], "text": text,
        "houses": None if now is None else sorted(now), "numbers": gone + numbers}


MAX_TYPED = 3000


def houses_on(invoice):
    """{(challan uuid or "", phase, household uuid)} of a saved bill."""
    return set(InvoiceHouse.objects.filter(line__invoice=invoice).values_list(
        "line__challan_uuid", "phase", "household_uuid")) if invoice is not None and invoice.pk else set()


def monitoring_remarks(remarks, added, invoice, real):
    """A31 and A38 (monitoring, agreement) of a house the entered bill has already are remarks, so that it can still be
    corrected. added: the same of the houses it does not have yet, which still stop it."""
    if invoice is None or not invoice.pk or invoice.status == "draft" or real:
        return remarks
    stays = {(r.code, r.text) for r in added}
    return [r._replace(kind=checks.REMARK, text=r.text + " (the bill was entered before; the data team still needs to check it)")
            if r.code in checks.FOR_BILLED and (r.code, r.text) not in stays else r for r in remarks]


def typed_quantities(data, picture, groups):
    """({(house key, material id): (quantity, reason)}, the same as stored on the bill) for the kit quantities the page
    changed; only for houses of the chosen groups and materials AVNI does not count."""
    from invoices.access import as_id
    from invoices.rates import QUANTITY_STEP, number

    raw = data.get("quantities") or {}
    if not isinstance(raw, dict) or len(raw) > MAX_TYPED:
        raise Refused(400, "The page sent something unreadable; reload it")
    houses = {entry["key"] for group in groups for entry in group["houses"].values()}
    found, kept = {}, {}
    for key, value in raw.items():
        parts = str(key).split(":")
        material_id = as_id(parts[1]) if len(parts) == 2 else None
        if material_id is None or not isinstance(value, dict):
            raise Refused(400, "The page sent something unreadable; reload it")
        if parts[0] not in houses:
            continue
        if material_id in picture.counted:
            raise Refused(400, "AVNI counts this material: ask the data team to correct the count instead")
        quantity = number(value.get("quantity"), "Quantity", digits=6)
        if quantity != quantity.quantize(QUANTITY_STEP):
            raise Refused(400, "A quantity has at most 3 decimals")
        reason = " ".join(plain(value.get("reason") or "").split())
        if len(reason) < MIN_REASON or len(reason) > 200:
            raise Refused(400, "Give the reason for every changed quantity")
        found[(parts[0], material_id)] = (quantity, reason)
        kept["{}:{}".format(parts[0], material_id)] = {"quantity": money.plain(quantity), "reason": reason}
    return found, kept


def old_screen_remarks(lines, copied):
    """A27 on a trial bill: houses also on a bill of the old screen (compare the two; the trial bill cannot be made real)."""
    found = {}
    for line in lines:
        for house in line["houses"]:
            key = (line["slum_id"], house_key(house["number"]), line["material"].id, line["phase"])
            if key in copied and not house["extra"]:
                found.setdefault(copied[key][0], []).append(house["number"])
    return [checks.remark("A27", "Houses {} are also on old-screen bill {}".format(
        ", ".join(sorted(set(numbers), key=money.house_order)), number)) for number, numbers in sorted(found.items())]


def typed_remarks(typed, groups, lines):
    """A26 for every kit quantity changed on the bill, and for every house left out of an item with 0."""
    from invoices.models import Material

    numbers = {entry["key"]: entry["number"] for group in groups for entry in group["houses"].values()}
    names = {material.id: material.name for material in Material.objects.filter(pk__in={key[1] for key in typed})}
    shown, found = set(), []
    for line in lines:
        for house in line["houses"]:
            if house["qty_source"] == "typed":
                shown.add((house["key"], line["material"].id))
                kit = "kit {}".format(money.plain(house["kit_quantity"])) if house["kit_quantity"] is not None else "no kit"
                found.append(checks.remark("A26", "House {}: {} changed from {} to {} ({})".format(
                    house["number"], line["material"].name, kit, money.plain(house["quantity"]), house["change_reason"]),
                    house=house["uuid"], number=house["number"], material=line["material"].id))
    for (uuid, material_id), (quantity, reason) in sorted(typed.items()):
        if quantity == 0 and (uuid, material_id) not in shown and material_id in names:
            found.append(checks.remark("A26", "House {}: {} left out of this bill ({})".format(
                numbers.get(uuid, "?"), names[material_id], reason), house=uuid, number=numbers.get(uuid, ""), material=material_id))
    return found


def money_text(value):
    return None if value is None else str(money.round2(value))


def summary(invoice):
    """What an event keeps of a bill: status, totals and the houses of each line."""
    if invoice is None or not invoice.pk:
        return {}
    return {
        "status": invoice.status, "bill_number": invoice.bill_number, "bill_date": str(invoice.bill_date),
        "bill_total": money_text(invoice.bill_total), "system_total": money_text(invoice.system_total),
        "round_off": money_text(invoice.round_off), "transport": money_text(invoice.transport),
        "loading": money_text(invoice.loading), "reasons": invoice.reasons,
        "practice": invoice.is_practice, **payment_state(invoice, only_set=True),
        "lines": [{"material": line.material.name, "slum": line.slum_id, "phase": line.phase, "rate": str(line.rate),
                   "gst_percent": str(line.gst_percent), "line_total": str(line.line_total),
                   "houses": [[house.household_number, str(house.quantity)] + ([house.change_reason] if house.change_reason else [])
                              for house in line.houses.all()]}
                  for line in invoice.lines.select_related("material").prefetch_related("houses")],
    }


def missing_reasons(draft):
    return [remark for remark in draft["remarks"]
            if remark.kind == checks.REASON and len(draft["reasons"].get(remark.code, "")) < MIN_REASON]


def row_of(invoice):
    """The stored bill, its row locked until the transaction ends."""
    fresh = Invoice.objects.select_for_update().filter(pk=invoice.pk).first()
    if fresh is None:
        raise Refused(404, "This bill was deleted meanwhile")
    return fresh


def locked(invoice):
    fresh = row_of(invoice)
    if fresh.status in ("paid", "cancelled"):
        raise Refused(409, "This bill is {} and locked".format(fresh.get_status_display().lower()))
    return fresh


SMALL_ROUND_OFF = Decimal("1")


def house_key_of(line, number):
    return "{}@{}".format(number, line["slum_id"])


def house_shares(line):
    """{house number: share of the line total} by quantity; a house twice on an old bill's line counts with both quantities."""
    counted = [house for house in line["houses"] if house["quantity"] is not None]
    if not counted or not sum(house["quantity"] for house in counted):
        return {house["number"]: money.ZERO for house in counted}
    quantities = {}
    for house in counted:
        quantities[house["number"]] = quantities.get(house["number"], 0) + house["quantity"]
    return money.split(line["figures"].line_total, quantities)


def row_shares(line, shares):
    """The share of each house row, so the rows add up to the line: a house on two rows has its share split over them."""
    numbers = [house["number"] for house in line["houses"]]
    parts = {number: list(money.split(shares.get(number, money.ZERO), {part: 1 for part in range(numbers.count(number))}).values())
             for number in set(numbers)}
    return [parts[number].pop(0) for number in numbers]


def charges_shares(draft, line_shares):
    """{house: share of transport, loading and round-off}. Transport, loading and a round-off up to ₹1 go equally over
    the houses; a bigger difference accepted with a reason goes by each house's value, so no house goes below zero."""
    value = {}
    for line, shares in zip(draft["lines"], line_shares):
        for number, share in shares.items():
            key = house_key_of(line, number)
            value[key] = value.get(key, money.ZERO) + share
        for house in line["houses"]:
            value.setdefault(house_key_of(line, house["number"]), money.ZERO)
    if not value:
        return {}
    figures = draft["figures"]
    round_off = figures.round_off or money.ZERO
    small = round_off if abs(round_off) <= SMALL_ROUND_OFF else money.ZERO
    equal = money.split(figures.transport + figures.loading + small, {key: 1 for key in value})
    large = round_off - small
    if not large:
        return equal
    weights = value if sum(value.values()) > 0 else {key: 1 for key in value}
    by_value = money.split(large, weights)
    return {key: equal[key] + by_value[key] for key in value}


def saved_facts(house):
    """What a house row keeps of the day it was billed; the extra delivery and the giving houses only when there are any."""
    kept = {"problems": [p.code for p in house["problems"]], "eligible": house["eligible"]}
    if house.get("extra"):
        day = house["extra"]["day"]
        kept["extra"] = {"key": house["extra"]["key"], "day": day.isoformat() if day else ""}
    if house.get("came_from"):
        kept["came_from"] = house["came_from"]
    if house.get("days"):
        kept["days"] = [day.isoformat() for day in house["days"]]
    if house.get("part"):
        kept["part"] = house["part"]
    if house.get("period"):
        kept["period"] = house["period"]
    return kept


def delivery_key(extra, part, period=None):
    own = extra.get("key", "") if extra else "from-{}".format("-".join(part)) if part else ""
    return "@".join(one for one in (own, periods.key(period)) if one)


def extra_key(house):
    """The delivery a stored house row paid: an extra one, the part of some giving houses, what came in one of several
    agreements; "" for the normal material."""
    saved = house.verified_at_save or {}
    return delivery_key(saved.get("extra"), saved.get("part"), saved.get("period"))


def row_key(house):
    return house.slum_id, house.household_key, house.material_id, house.phase, extra_key(house)


def deliveries_paid(invoice):
    """Which challan and delivery each house row of the bill is for, and whose material it was: a bill can change in this alone."""
    if invoice is None or not invoice.pk:
        return []
    return sorted((house.line.challan_uuid,) + row_key(house) + (house.shifted_from, (house.verified_at_save or {}).get("came_from") or [])
                  for house in InvoiceHouse.objects.filter(line__invoice=invoice).select_related("line"))


def write_lines(invoice, draft, active):
    """Replace the bill's lines and houses; shares split exactly. Returns the money problems (A25)."""
    linked = [(request.id, row_key(request.house)) for request in ChangeRequest.objects.filter(
        invoice=invoice, house__isnull=False).select_related("house")]
    ChangeRequest.objects.filter(invoice=invoice, house__isnull=False).update(house=None)
    InvoiceHouse.objects.filter(line__invoice=invoice).delete()
    InvoiceLine.objects.filter(invoice=invoice).delete()
    line_shares = [house_shares(line) for line in draft["lines"]]
    charges = charges_shares(draft, line_shares)
    given = set()
    for line in draft["lines"]:
        figures = line["figures"]
        challan = line["challan"] or {}
        stored = InvoiceLine.objects.create(
            invoice=invoice, material=line["material"], slum_id=line["slum_id"], phase=line["phase"], source=line["source"],
            challan_uuid=challan.get("uuid", ""), challan_number=challan.get("number", "")[:100],
            challan_date=challan.get("day"), rate=line["rate"], rate_source=line["rate_source"],
            gst_percent=line["gst_percent"], quantity=figures.quantity, taxable=figures.taxable, cgst=figures.cgst,
            sgst=figures.sgst, gst=figures.gst, line_total=figures.line_total)
        rows = []
        for house, share in zip(line["houses"], row_shares(line, line_shares[draft["lines"].index(line)])):
            key = house_key_of(line, house["number"])
            rows.append(InvoiceHouse(
                line=stored, slum_id=line["slum_id"], household_number=house["number"], household_uuid=house["uuid"],
                material=line["material"], phase=line["phase"], quantity=house["quantity"] or 0,
                qty_source=house["qty_source"] or "typed", kit_type=house["kit_type"], avni_vendors=house["avni_vendors"],
                shifted_from=house["shifted_from"][:20], sponsor=house["sponsor"], sponsor_project=house["sponsor_project"],
                avni_sponsor_name=house["avni_sponsor"][:200],
                verified_at_save=saved_facts(house),
                share=share,
                charges_share=charges.get(key, money.ZERO) if key not in given else money.ZERO, is_active=active,
                repeat_reason=house.get("repeat_reason", ""), kit_quantity=house.get("kit_quantity"),
                change_reason=house.get("change_reason", "")))
            given.add(key)
        InvoiceHouse.objects.bulk_create(rows)
    if linked:
        houses = {row_key(house): house.id for house in InvoiceHouse.objects.filter(line__invoice=invoice)}
        for request_id, key in linked:
            if key in houses:
                ChangeRequest.objects.filter(pk=request_id).update(house_id=houses[key])
    return checks.money_problems(draft["figures"], [line["figures"] for line in draft["lines"]], line_shares, charges,
                                 has_houses=bool(given))


def save(data, user, invoice=None, finish=False, today=None, real=False):
    """Save the bill as a draft (finish False) or enter it (finish True, no stop and every reason given).
    Trial or real is decided at the first save; real=True turns a trial bill into a real, entered one."""
    from invoices.access import as_id

    try:
        with transaction.atomic():
            if invoice is not None:
                invoice = locked(invoice)
                if str(data.get("version")) != str(invoice.version):
                    raise Refused(409, "{} changed this bill at {}. Reload it.".format(
                        invoice.modified_by.get_full_name() or invoice.modified_by.username,
                        timezone.localtime(invoice.modified_on).strftime("%H:%M")))
            if invoice is not None and invoice.source == "copied":
                raise Refused(409, "This bill was copied from the old screen; change it there")
            if real and (invoice is None or not invoice.is_practice):
                raise Refused(409, "This bill is already a real bill")
            if invoice is not None and invoice.status == "entered" or real:
                finish = True
            # one bill of a vendor at a time: an extra delivery is not held by a rule of the database
            Vendor.objects.select_for_update().filter(pk=as_id(data.get("vendor"))).first()
            draft = build(data, user, invoice, today, real=real)
            if draft["mode"] == OFF:
                raise Refused(409, "Bills of {} are entered in the old screen for now: the new page is off.".format(draft["city"]))
            if real and not switch.can_make_real(draft["mode"]):
                raise Refused(409, "Bills of {} are still entered for real in the old screen; this bill stays a trial "
                                   "bill until the switch says Both live or New only.".format(draft["city"]))
            stops = [remark for remark in draft["remarks"] if remark.kind == checks.STOP and remark.code != "A18"]
            unseen = [change for change in draft["moved"] if change["key"] not in (data.get("moved") or [])] if not real else []
            if unseen:      # a saved bill never changes its houses before the page has shown it
                raise Refused(409, unseen[0]["text"], [remark for remark in draft["remarks"] if remark.code == "A36"])
            if finish:
                blockers = [r for r in draft["remarks"] if r.kind == checks.STOP] + missing_reasons(draft)
                if real:
                    blockers += dropped_houses(invoice, draft)
                if blockers:
                    raise Refused(409, real_refusal(blockers) if real else "The bill cannot be entered yet", blockers)
            elif not draft["lines"] and stops:
                raise Refused(409, "Nothing to save yet", stops)
            elif draft["not_checked"]:
                raise Refused(409, "{}. It goes on a bill only after every check is done: take it off".format(
                    draft["not_checked"][0].text), draft["not_checked"])
            before, paid = summary(invoice), deliveries_paid(invoice)
            now = timezone.now()
            new = invoice is None
            invoice = invoice or Invoice(created_by=user, created_on=now)
            figures = draft["figures"]
            invoice.vendor, invoice.bill_number, invoice.bill_date = draft["vendor"], draft["bill_number"], draft["bill_date"]
            invoice.bill_total, invoice.transport, invoice.loading = draft["bill_total"], draft["transport"], draft["loading"]
            invoice.subtotal, invoice.gst_total, invoice.system_total = figures.subtotal, figures.gst_total, figures.system_total
            invoice.round_off = figures.round_off
            invoice.typed_quantities = draft["typed"]
            invoice.is_practice = draft["practice"]
            invoice.status = "entered" if finish else "draft"
            invoice.reasons = {remark.code: draft["reasons"][remark.code] for remark in draft["remarks"]
                               if remark.kind in (checks.REASON, checks.QUESTION) and remark.code in draft["reasons"]}
            invoice.modified_by, invoice.modified_on = user, now
            invoice.version = (invoice.version or 0) + (0 if new else 1)
            invoice.save()
            problems = write_lines(invoice, draft, active=not draft["practice"])
            if problems:
                alert_developer("Invoices: money rule broken on bill {}".format(invoice.bill_number),
                                "{}\n{}".format(problems[0].text, summary(invoice)))
                raise Refused(409, problems[0].text, problems)
            if not new and summary(invoice) == before and deliveries_paid(invoice) == paid:
                raise Unchanged()
            kind = "made_real" if real else "practice" if draft["practice"] else ("created" if new else "changed")
            InvoiceEvent.objects.create(invoice=invoice, kind=kind, user=user, at=now, before=before, after=summary(invoice))
            return invoice, draft["remarks"]
    except Unchanged:
        invoice.refresh_from_db()
        return invoice, draft["remarks"]
    except IntegrityError:
        raise Refused(409, "A house or the bill number was just taken by another bill. Reload and look again.")


def copied_locked(invoice):
    """A bill copied from the old screen is changed there, until the old screen is read-only for its city."""
    return invoice.source == "copied" and not switch.old_screen_closed(invoice.vendor.city_id)


OLD_GONE = "The old bill was deleted in the old screen. This bill still counts until it is cancelled; it can be cancelled here"


def old_gone(invoice):
    """A copied bill whose old bill does not exist any more, so nobody can change or cancel it there."""
    return invoice.source == "copied" and invoice.old_id is not None and not OldInvoice.objects.filter(pk=invoice.old_id).exists()


def changed_there(invoice):
    """A copied bill that only the old screen can cancel or take out of paid."""
    return copied_locked(invoice) and not old_gone(invoice)


def payment_state(invoice, only_set=False):
    """The payment date as an event keeps it; {} instead of a blank one when only_set."""
    if only_set and invoice.payment_date is None:
        return {}
    return {"payment_date": invoice.payment_date.isoformat() if invoice.payment_date else ""}


def difference(invoice):
    """What the vendor's total differs from the system's by, when it is more than the rupee of A19; else None."""
    if invoice.bill_total is None:
        return None
    gap = invoice.bill_total - invoice.system_total
    return gap if abs(gap) > SMALL_ROUND_OFF else None


def payment_stop(invoice):
    """Why the bill cannot have a payment date; "" when it can."""
    if invoice.is_practice:
        return "A trial bill is never paid"
    if invoice.status == "draft":
        return "Enter the bill first"
    if invoice.status == "cancelled":
        return "This bill is cancelled"
    if invoice.status == "entered" and copied_locked(invoice):
        return OLD_GONE if old_gone(invoice) else ("This bill was copied from the old screen and is not paid there. Mark it paid in the old screen; "
                "the date can be given here the next morning")
    if invoice.bill_total is None:
        return "The vendor bill total is missing"
    gap = difference(invoice)
    if gap is not None:
        return "The vendor bill total differs from the system total by {}. A payment date can be given only when they agree".format(
            money.rupees(abs(gap)))
    if invoice.change_requests.filter(status__in=("open", "corrected")).exists():
        return "Change requests on this bill are still open with the data team"
    return ""


def check_payment_day(invoice, day, today=None):
    stop = payment_stop(invoice)
    if stop:
        raise Refused(409, stop)
    if day < invoice.bill_date:
        raise Refused(400, "The payment date is before the bill date {}".format(invoice.bill_date.strftime("%d-%m-%Y")))
    if day > (today or datetime.date.today()):
        raise Refused(400, "The payment date is in the future")


def payment_day(value):
    text = str(value or "").strip()
    if not text:
        raise Refused(400, "Pick the payment date")
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise Refused(400, "Payment date must be a date")


def own_bill(invoice, user):
    if not can_bill(user, bill_city(invoice)):
        raise Refused(403, "You do not bill for this city")


def set_payment_date(invoice, user, day, comment="", today=None, replace=True):
    """Gives, corrects or (day None) removes the day the vendor was paid: (bill, whether it changed).
    An entered bill is marked paid with it. replace False refuses a bill that already has another date."""
    with transaction.atomic():
        invoice = row_of(invoice)
        own_bill(invoice, user)
        if day is not None:
            check_payment_day(invoice, day, today)
        elif invoice.status != "paid":
            raise Refused(409, "Only a paid bill has a payment date")
        if invoice.payment_date == day:
            return invoice, False
        if invoice.status == "entered":
            return mark_paid(invoice, user, day, today), True
        if invoice.payment_date is not None and not replace:
            raise Refused(409, "It already has the payment date {}; correct it on the bill".format(
                invoice.payment_date.strftime("%d-%m-%Y")))
        before = payment_state(invoice)
        invoice.payment_date = day
        invoice.save(update_fields=["payment_date"])
        InvoiceEvent.objects.create(invoice=invoice, kind="payment", user=user, before=before, after=payment_state(invoice),
                                    comment=plain_text(comment)[:MAX_NOTE])
        return invoice, True


def set_collected(invoice, user, collected):
    """Marks the vendor's paper bill as collected, or not: (bill, whether it changed). Not a change of the bill itself."""
    with transaction.atomic():
        invoice = row_of(invoice)
        own_bill(invoice, user)
        if invoice.status not in ("entered", "paid"):
            raise Refused(409, "This bill is cancelled" if invoice.status == "cancelled" else "Enter the bill first")
        if bool(invoice.collected_on) == bool(collected):
            return invoice, False
        invoice.collected_on, invoice.collected_by = (timezone.now(), user) if collected else (None, None)
        invoice.save(update_fields=["collected_on", "collected_by"])
        InvoiceEvent.objects.create(invoice=invoice, kind="collected" if collected else "uncollect", user=user)
        return invoice, True


MAX_NOTE = 1000
def add_note(invoice, user, text):
    """A note on a bill in any status; never changed afterwards."""
    text = plain_text(text)
    if not text or len(text) > MAX_NOTE:
        raise Refused(400, "Write a note of at most {} characters".format(MAX_NOTE))
    with transaction.atomic():
        invoice = row_of(invoice)
        own_bill(invoice, user)
        return InvoiceEvent.objects.create(invoice=invoice, kind="note", user=user, comment=text)


def mark_paid(invoice, user, day=None, today=None):
    """An entered bill is paid and locked; day is the payment date when it is known."""
    with transaction.atomic():
        invoice = locked(invoice)
        if copied_locked(invoice):
            raise Refused(409, OLD_GONE if old_gone(invoice) else "This bill was copied from the old screen; mark it paid there")
        if invoice.status != "entered" or invoice.is_practice:
            raise Refused(409, "Only an entered bill can be marked paid")
        if not can_bill(user, bill_city(invoice)):
            raise Refused(403, "You do not bill for this city")
        if invoice.change_requests.filter(status__in=("open", "corrected")).exists():
            raise Refused(409, "Change requests on this bill are still open with the data team")
        if day is not None:
            check_payment_day(invoice, day, today)
        before = summary(invoice)
        invoice.status, invoice.paid_on, invoice.paid_by = "paid", timezone.now(), user
        invoice.payment_date = day
        invoice.modified_on = timezone.now()
        invoice.version += 1
        invoice.save()
        InvoiceEvent.objects.create(invoice=invoice, kind="paid", user=user, before=before, after=summary(invoice))
        return invoice


def take_out_of_paid(invoice, user, reason):
    if not user.is_superuser:
        raise Refused(403, "Only an administrator takes a bill out of paid")
    reason = plain_text(reason)
    if len(reason) < MIN_CANCEL_REASON:
        raise Refused(400, "Write why (at least {} characters)".format(MIN_CANCEL_REASON))
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.status != "paid":
            raise Refused(409, "This bill is not paid")
        before = summary(invoice)
        invoice.status, invoice.paid_on, invoice.paid_by = "entered", None, None
        invoice.payment_date = None
        invoice.modified_on = timezone.now()
        invoice.version += 1
        invoice.save()
        InvoiceEvent.objects.create(invoice=invoice, kind="unpaid", user=user, before=before, after=summary(invoice),
                                    comment=reason)
        return invoice


def cancel(invoice, user, reason):
    reason = plain_text(reason)
    if len(reason) < MIN_CANCEL_REASON:
        raise Refused(400, "Write why (at least {} characters)".format(MIN_CANCEL_REASON))
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.status == "cancelled":
            raise Refused(409, "This bill is already cancelled")
        if changed_there(invoice):
            raise Refused(409, "This bill was copied from the old screen; cancel it there")
        if invoice.status == "paid" and not user.is_superuser:
            raise Refused(403, "Only an administrator cancels a paid bill")
        if not can_bill(user, bill_city(invoice)):
            raise Refused(403, "You do not bill for this city")
        before = summary(invoice)
        withdraw_requests(invoice, user, "The bill was cancelled")
        if invoice.status != "paid":
            InvoiceHouse.objects.filter(line__invoice=invoice).update(is_active=False)
        invoice.status, invoice.cancelled_on, invoice.cancelled_by = "cancelled", timezone.now(), user
        invoice.cancel_reason = reason
        invoice.payment_date = None
        invoice.modified_on = timezone.now()
        invoice.version += 1
        invoice.save()
        InvoiceEvent.objects.create(invoice=invoice, kind="cancelled", user=user, before=before, after=summary(invoice),
                                    comment=reason)
        return invoice


def discard_draft(invoice, user):
    """A draft never counted: its lines go, the bill row stays as cancelled."""
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.status != "draft":
            raise Refused(409, "Only a draft can be discarded")
        before = summary(invoice)
        withdraw_requests(invoice, user, "The draft was discarded")
        invoice.change_requests.filter(house__isnull=False).update(house=None)
        InvoiceHouse.objects.filter(line__invoice=invoice).delete()
        InvoiceLine.objects.filter(invoice=invoice).delete()
        invoice.status, invoice.cancelled_on, invoice.cancelled_by = "cancelled", timezone.now(), user
        invoice.cancel_reason = "Draft discarded"
        invoice.modified_on = timezone.now()
        invoice.version += 1
        invoice.save()
        InvoiceEvent.objects.create(invoice=invoice, kind="cancelled", user=user, before=before, after={},
                                    comment="Draft discarded")
        return invoice


def dropped_houses(invoice, draft):
    """A1 remarks for every house on the trial bill that the rebuilt real bill leaves out, with the reason when known."""
    stored = {row_key(house): house
              for house in InvoiceHouse.objects.filter(line__invoice=invoice).select_related("material")}
    rebuilt = {(line["slum_id"], house_key(house["number"]), line["material"].id, line["phase"],
                delivery_key(house["extra"], house["part"], house["period"]))
               for line in draft["lines"] for house in line["houses"]}
    why = {(remark.where.get("house"), remark.where.get("material")): remark.text for remark in draft["remarks"]
           if remark.code == "A1"}
    found = []
    for key, house in sorted(stored.items(), key=lambda pair: (money.house_order(pair[1].household_number), pair[1].material.name)):
        if key not in rebuilt:
            reason = why.get((house.household_uuid, house.material_id)) or "AVNI, the vendor's rates or the material changed since"
            found.append(checks.remark("A1", "House {}: {} would be left out ({})".format(
                house.household_number, house.material.name, reason), checks.STOP, house=house.household_uuid,
                number=house.household_number, material=house.material_id))
    return found


def real_refusal(blockers):
    if any(remark.code == "A20" for remark in blockers):
        return "This bill is already entered for real (for example in the old screen and copied in). Delete this trial bill instead."
    return "This trial bill cannot be made real yet"


def stored_groups(invoice):
    """The groups and sponsor project picks of a saved bill, as the page sends them."""
    groups, toilet, picked = [], {}, {}
    lines = list(invoice.lines.prefetch_related("houses"))
    whole = compose.one_sponsor(invoice.vendor.city)
    for line in lines:
        if line.source == "challan" and line.challan_uuid:
            if line.challan_uuid not in picked:
                picked[line.challan_uuid] = set()
                groups.append({"challan": line.challan_uuid})
            picked[line.challan_uuid].update(house.household_uuid for house in line.houses.all())
        elif line.source == "toilet":
            toilet.setdefault((line.slum_id, line.phase), set()).update(house.household_uuid for house in line.houses.all())
    if not whole:
        for group in groups:
            group["houses"] = sorted(picked[group["challan"]])
    groups += [{"slum": slum, "phase": phase, "houses": sorted(uuids)} for (slum, phase), uuids in toilet.items()]
    picks = {house.household_uuid: house.sponsor_project_id for line in lines for house in line.houses.all()
             if house.sponsor_project_id}
    return groups, picks


def make_real(invoice, user, today=None):
    """A trial bill becomes a real, entered bill when every check of a real bill passes; else nothing changes."""
    groups, picks = stored_groups(invoice)
    data = {"vendor": invoice.vendor_id, "bill_number": invoice.bill_number, "bill_date": invoice.bill_date.isoformat(),
            "bill_total": money_text(invoice.bill_total) or "", "transport": money_text(invoice.transport) or "0",
            "loading": money_text(invoice.loading) or "0", "groups": groups, "reasons": invoice.reasons or {},
            "sponsor_projects": {key: str(value) for key, value in picks.items()}, "version": invoice.version,
            "quantities": invoice.typed_quantities or {}}
    return save(data, user, invoice, finish=True, today=today, real=True)


def delete_trial(invoice, user, now=None):
    """Deletes a trial bill with its lines, houses and history; one line is kept in DeletedTrialBill."""
    with transaction.atomic():
        found = Invoice.objects.select_for_update(of=("self",)).select_related("vendor").filter(pk=invoice.pk).first()
        if found is None:
            raise Refused(404, "This bill was deleted meanwhile")
        invoice = found
        if not invoice.is_practice:
            raise Refused(409, "Only a trial bill can be deleted; cancel a real bill instead")
        city = bill_city(invoice)
        if not can_bill(user, city):
            raise Refused(403, "You do not bill for this city")
        houses = InvoiceHouse.objects.filter(line__invoice=invoice)
        DeletedTrialBill.objects.create(
            city=city, vendor_name=invoice.vendor.name, bill_number=invoice.bill_number, bill_date=invoice.bill_date,
            bill_total=invoice.bill_total, houses=houses.values("slum_id", "household_key").distinct().count(),
            summary=summary(invoice), user=user, at=now or timezone.now())
        ChangeRequest.objects.filter(invoice=invoice).update(invoice=None, house=None)
        CheckRequest.objects.filter(invoice=invoice).update(invoice=None)
        houses.delete()
        InvoiceLine.objects.filter(invoice=invoice).delete()
        models.QuerySet(InvoiceEvent).filter(invoice=invoice).delete()
        Invoice.objects.filter(pk=invoice.pk).delete()


def delete_all_trial(city, user):
    """Every trial bill of the city (superusers only); the number deleted."""
    from invoices.dashboard import in_city

    if not user.is_superuser:
        raise Refused(403, "Only an administrator deletes all trial bills at once")
    found = list(in_city(Invoice.objects.filter(is_practice=True), city))
    for invoice in found:
        delete_trial(invoice, user)
    return len(found)
