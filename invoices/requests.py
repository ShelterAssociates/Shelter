"""Change requests (Accounts ask the data team to correct an AVNI value) and check requests (please check this paper)."""

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from invoices import bills, compose, holding, sources
from invoices.models import WHAT, ChangeRequest, ChangeRequestEvent, CheckRequest, InvoiceHouse, Material
from verification.models import CHALLAN_HOUSE, OPEN_STATUSES, WITHDRAWN, Item
from verification.services.facts import MONITORED_PHASES
from verification.permissions import city_ids

DATA = "Data"
MIN_NOTE, MIN_REJECT = 5, 10
OPEN = ("open", "corrected")
CHECKED_BY_SYNC = ("quantity", "sponsor", "vendor")


def plain_number(value):
    """A Decimal as typed: 230, not 230.000 or 2.3E+2."""
    return "{:f}".format(value.normalize()) if value is not None else ""


def slum_city(slum):
    return slum.electoral_ward.administrative_ward.city


def is_data(user, city):
    if user.is_superuser:
        return True
    allowed = city_ids(user)
    return user.groups.filter(name=DATA).exists() and (allowed is None or city.id in allowed)


def event(request, kind, user, comment=""):
    ChangeRequestEvent.objects.create(request=request, kind=kind, user=user, comment=comment)


def avni_value(request):
    """What AVNI says now for the value a request is about."""
    house = sources.houses(request.slum_id, uuids=[request.household_uuid]).get(request.household_uuid)
    if house is None:
        return ""
    saved = (request.house.verified_at_save or {}) if request.house_id else {}
    entry, part = (saved.get("period") or {}).get("entry"), saved.get("part")
    house = next((one for one in house.get("periods", ()) if one["record_uuid"] == entry), house)
    if part and request.what in ("quantity", "vendor"):
        return part_value(request, part, house["uuid"])
    paid = (saved.get("extra") or {}).get("key", "")
    if paid and request.what in ("quantity", "vendor"):
        delivery = next((one for one in house["extra"].get(request.house.phase, []) if one["key"] == paid), None)
        if delivery is None:
            return ""
        return plain_number(delivery["counts"].get(request.material_id)) if request.what == "quantity" else ", ".join(
            sorted(delivery["vendor_names"]))
    if request.what == "quantity" and request.material_id:
        return plain_number(house["counts"].get(request.material_id))
    if request.what == "sponsor":
        return house["avni_sponsor"]
    if request.what == "vendor":
        phase = request.house.phase if request.house_id else (request.material.phase if request.material_id else "")
        return ", ".join(sorted(house["vendor_names"].get(phase, set())))
    return ""


def part_value(request, numbers, uuid):
    """What the giving houses of a part say now: the bill has their count and vendor, not those of the house that got it."""
    picture, phase = compose.Picture(slum_city(request.slum), timezone.localdate()), request.house.phase
    every, house = picture.parts_of(request.slum_id, uuid, phase)[0], picture.slum(request.slum_id)["houses"].get(uuid)
    mine = [part for part in every if part.number in numbers]
    if not mine:
        return ""
    if request.what == "vendor":
        return ", ".join(sorted(set().union(*[part.vendor_names for part in mine])))
    counts = holding.counted(every, request.material_id, house["counts"].get(request.material_id))[0]
    return plain_number(sum(counts[part.number] for part in mine) or None)


def same(asked, now):
    try:
        return Decimal(str(asked).strip()) == Decimal(str(now).strip())
    except InvalidOperation:
        return str(asked).strip().lower() == str(now).strip().lower()


@transaction.atomic
def ask_change(user, invoice, values):
    if not bills.can_bill(user, bills.bill_city(invoice)):
        raise bills.Refused(403, "You do not bill for this city")
    if invoice.status in ("paid", "cancelled"):
        raise bills.Refused(409, "This bill is {}; nothing can be asked on it".format(invoice.get_status_display().lower()))
    what = str(values.get("what") or "")
    if what not in dict(WHAT):
        raise bills.Refused(400, "Say what is wrong")
    material_id = str(values.get("material") or "")
    material = Material.objects.filter(pk=int(material_id)).first() if material_id.isdigit() else None
    houses = InvoiceHouse.objects.filter(line__invoice=invoice, household_uuid=str(values.get("house") or ""))
    houses = list((houses.filter(material=material) if material else houses).select_related("slum"))
    wanted = str(values.get("extra") or "")
    house = next((row for row in houses if bills.extra_key(row) == wanted), None)
    if house is None:
        raise bills.Refused(400, "That house is not on this bill")
    if what == "quantity" and material is not None and material.id not in set(
            sources.count_materials(slum_city(house.slum).id).values()):
        raise bills.Refused(400, "{} comes from the kit, not from AVNI: change it on the bill with Edit quantities".format(material.name))
    asked, note = str(values.get("asked_value") or "").strip()[:200], str(values.get("note") or "").strip()[:1000]
    if not asked and len(note) < MIN_NOTE:
        raise bills.Refused(400, "Write the right value or a note ({} characters or more)".format(MIN_NOTE))
    current = {"quantity": plain_number(house.quantity), "sponsor": house.avni_sponsor_name,
               "vendor": ", ".join(house.avni_vendors or [])}.get(what, "")
    for same in ChangeRequest.objects.filter(invoice=invoice, household_uuid=house.household_uuid, what=what, material=material,
                                             status__in=OPEN).select_related("house"):
        if (bills.extra_key(same.house) if same.house_id else "") == wanted:
            return same
    request = ChangeRequest.objects.create(
        slum=house.slum, household_number=house.household_number, household_uuid=house.household_uuid, invoice=invoice,
        house=house, what=what, material=material, current_value=current if what != "quantity" or material else "",
        asked_value=asked, note=note, asked_by=user)
    event(request, "asked", user, note)
    return request


@transaction.atomic
def answer(user, request, action, note):
    request = ChangeRequest.objects.select_for_update(of=("self",)).select_related("slum__electoral_ward__administrative_ward__city").get(
        pk=request.pk)
    if not is_data(user, slum_city(request.slum)):
        raise bills.Refused(403, "Only the data team of this city answers requests")
    note = str(note or "").strip()[:1000]
    if action == "note":
        if not note:
            raise bills.Refused(400, "Write the note")
        event(request, "note", user, note)
        return request
    if request.status not in OPEN:
        raise bills.Refused(409, "This request was already answered")
    if action == "corrected":
        request.status = "corrected"
    elif action == "reject":
        if len(note) < MIN_REJECT:
            raise bills.Refused(400, "Write why ({} characters or more)".format(MIN_REJECT))
        request.status = "rejected"
    else:
        raise bills.Refused(400, "Unknown answer")
    request.answered_by, request.answered_on, request.answer_note = user, timezone.now(), note
    request.save()
    event(request, "corrected" if action == "corrected" else "rejected", user, note)
    return request


@transaction.atomic
def withdraw(user, request, reason):
    request = ChangeRequest.objects.select_for_update(of=("self",)).select_related(
        "slum__electoral_ward__administrative_ward__city").get(pk=request.pk)
    if not bills.can_bill(user, slum_city(request.slum)):
        raise bills.Refused(403, "You do not bill for this city")
    if request.status not in OPEN:
        raise bills.Refused(409, "This request was already answered")
    request.status, request.answer_note = "withdrawn", str(reason or "").strip()[:1000]
    request.answered_by, request.answered_on = user, timezone.now()
    request.save()
    event(request, "withdrawn", user, request.answer_note)
    return request


@transaction.atomic
def accept_avni(user, request):
    request = ChangeRequest.objects.select_for_update(of=("self",)).select_related(
        "slum__electoral_ward__administrative_ward__city").get(pk=request.pk)
    if not bills.can_bill(user, slum_city(request.slum)):
        raise bills.Refused(403, "You do not bill for this city")
    if request.status != "rejected":
        raise bills.Refused(409, "Only a rejected request can be accepted as it is")
    request.status = "done"
    request.save()
    event(request, "accepted", user, "AVNI accepted as it is")
    return request


def close_after_sync():
    """After a sync: corrected requests close when AVNI now shows the asked value, else go back to the data team."""
    closed = 0
    for request in ChangeRequest.objects.filter(status="corrected").select_related("house", "material"):
        with transaction.atomic():
            if request.what in CHECKED_BY_SYNC and request.asked_value:
                now = avni_value(request)
                if not same(request.asked_value, now):
                    request.status = "open"
                    request.save()
                    event(request, "still_wrong", None, "AVNI still shows {}".format(now or "nothing"))
                    continue
            request.status = "done"
            request.save()
            event(request, "done", None, "Closed after the sync")
            closed += 1
    close_checks()
    return closed


def open_for(user):
    """Open change requests of the user's cities, oldest first."""
    rows = ChangeRequest.objects.filter(status__in=OPEN).select_related(
        "slum", "invoice", "invoice__vendor", "material", "asked_by").order_by("asked_on", "id")
    allowed = city_ids(user)
    return list(rows if allowed is None else rows.filter(slum__electoral_ward__administrative_ward__city_id__in=allowed))


@transaction.atomic
def ask_check(user, item_id, invoice, kind=CheckRequest.PAPER):
    item = Item.objects.filter(pk=item_id).select_related("city").first()
    if item is None:
        raise bills.Refused(404, "This paper is no longer there")
    if not bills.can_bill(user, item.city) or (invoice is not None and not bills.can_bill(user, bills.bill_city(invoice))):
        raise bills.Refused(403, "You do not bill for this city")
    if kind not in (CheckRequest.PAPER, CheckRequest.MONITORING):
        raise bills.Refused(400, "Unknown kind of request")
    if kind == CheckRequest.MONITORING and (item.kind != CHALLAN_HOUSE or item.phase not in MONITORED_PHASES):
        raise bills.Refused(400, "A monitoring visit is asked for a house line of a Phase 1, Phase 2 or door challan")
    current = CheckRequest.objects.filter(item=item, kind=kind, closed_on=None).first()
    if current:
        return current
    return CheckRequest.objects.create(item=item, kind=kind, invoice=invoice, vendor=invoice.vendor if invoice else None,
                                       asked_by=user)


def close_checks():
    """A paper request closes once its paper is no longer waiting; a monitoring request once a visit covers the phase."""
    closed = CheckRequest.objects.filter(closed_on=None, kind=CheckRequest.PAPER).exclude(
        item__status__in=OPEN_STATUSES).update(closed_on=timezone.now())
    return closed + close_monitoring_checks()


def close_monitoring_checks():
    from verification.services import monitoring, scope

    open_rows = list(CheckRequest.objects.filter(closed_on=None, kind=CheckRequest.MONITORING).select_related("item"))
    done, by_slum = [], {}
    for row in open_rows:
        if row.item.status == WITHDRAWN:
            done.append(row.pk)
        else:
            by_slum.setdefault(row.item.slum_id, []).append(row)
    for slum_id, rows in by_slum.items():
        setting = scope.setting_for(rows[0].item.city_id)
        if setting is None:
            done += [row.pk for row in rows]
            continue
        found = monitoring.by_household(slum_id, setting.verify_from, {row.item.household_uuid for row in rows})
        for row in rows:
            entry = found.get(row.item.household_uuid, {}).get(row.item.phase)
            if entry is None or entry["state"] in monitoring.COVERED:
                done.append(row.pk)
    return CheckRequest.objects.filter(pk__in=done).update(closed_on=timezone.now())


def open_checks_for(user):
    close_checks()
    rows = CheckRequest.objects.filter(closed_on=None).select_related("item", "item__slum", "asked_by", "invoice")
    allowed = city_ids(user)
    return list(rows if allowed is None else rows.filter(item__city_id__in=allowed))
