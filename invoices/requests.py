"""Change requests (Accounts ask the data team to correct an AVNI value) and check requests (please check this paper)."""

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from invoices import bills, compose, holding, sources
from invoices.access import ACCOUNTS
from invoices.models import WHAT, ChangeRequest, ChangeRequestEvent, CheckRequest, InvoiceHouse, Material
from mastersheet.sheet.challans import PHASE_NAMES
from utils.asked import plain_text
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, REJECTED, WITHDRAWN, Event, Item
from verification.services import steps
from verification.services.facts import MONITORED_PHASES
from verification.permissions import city_ids

DATA = "Data"
MIN_NOTE, MIN_REJECT = 5, 10
OPEN = ("open", "corrected")
CHECKED_BY_SYNC = ("quantity", "sponsor", "vendor")
NOTE, MOST_NOTE, NOTE_MARK = "note", 1000, "\nNote: "
VISIT = "visit"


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
    asked, note = plain_text(values.get("asked_value"))[:200], plain_text(values.get("note"))[:1000]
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
def ask_check(user, item_id, invoice, kind=CheckRequest.PAPER, note=""):
    """The open request on a paper, a new one when there is none yet. kind NOTE only adds the note to the paper (None)."""
    item = Item.objects.select_for_update().filter(pk=item_id).first()
    if item is None:
        raise bills.Refused(404, "This paper is no longer there")
    if not bills.can_bill(user, item.city) or (invoice is not None and not bills.can_bill(user, bills.bill_city(invoice))):
        raise bills.Refused(403, "You do not bill for this city")
    if kind not in (CheckRequest.PAPER, CheckRequest.MONITORING, NOTE):
        raise bills.Refused(400, "Unknown kind of request")
    if kind == CheckRequest.MONITORING and (item.kind != CHALLAN_HOUSE or item.phase not in MONITORED_PHASES):
        raise bills.Refused(400, "A monitoring visit is asked for a house line of a Phase 1, Phase 2 or door challan")
    if kind == CheckRequest.PAPER and not waits_for_data(item):
        raise bills.Refused(409, "This paper does not wait for the data team now. Reload the page to see how it stands")
    if kind == NOTE:
        add_note(user, item, note)
        return None
    current = CheckRequest.objects.filter(item=item, kind=kind, closed_on=None).first()
    if current:
        if note.strip():
            add_note(user, item, note)
        return current
    visit = visit_of(item) if kind == CheckRequest.MONITORING else None
    said = "Accounts asked the data team to {}.".format(asked_words(kind if visit is None else VISIT, item.kind, item.phase))
    event = add_note(user, item, said, note)
    if visit is not None:
        add_note(user, visit, said, note)
    return CheckRequest.objects.create(item=item, kind=kind, invoice=invoice, vendor=invoice.vendor if invoice else None,
                                       asked_by=user, asked_on=event.created_on)


@transaction.atomic
def ask_checks(user, papers, invoice, note=""):
    """The open requests on several papers, [(item id, kind)]; those the data team is done with meanwhile are left out."""
    found, late = [], None
    for item_id, kind in papers:
        try:
            found.append(ask_check(user, item_id, invoice, kind, note))
        except bills.Refused as problem:
            if problem.status != 409:
                raise
            late = problem
    if not found and late is not None:
        raise late
    return found


def asked_words(kind, paper, phase):
    """What the data team is asked to do. kind: CheckRequest.kind, or VISIT when there is a visit to check."""
    if kind in (CheckRequest.MONITORING, VISIT):
        return "{} the {} monitoring visit".format("check" if kind == VISIT else "link", PHASE_NAMES.get(phase, "missing"))
    return "verify the {}".format({CHALLAN: "challan", CHALLAN_HOUSE: "house on the challan", AGREEMENT: "agreement"}.get(paper, "paper"))


def visit_of(line):
    """The visit of a challan house's phase that is not verified yet, or None."""
    from verification.services import monitoring, scope

    setting = scope.setting_for(line.city_id)
    found = monitoring.by_household(line.slum_id, setting.verify_from, {line.household_uuid}) if setting else {}
    return (found.get(line.household_uuid, {}).get(line.phase) or {}).get("visit")


def waits_for_data(item, chains=None):
    """The paper waits at a level before Accounts, whatever that level is called, or it was sent back and comes there again."""
    step = steps.due_step(item, chains) if item.is_open else None
    if item.status == REJECTED:
        step = next(iter(steps.chain(item.kind, item.city_id, chains)), None)
    return step is not None and step.group.name != ACCOUNTS


def accounts_levels(chains):
    """The names of the levels Accounts hold, as sources.waits_for writes them."""
    return {steps.called(step) for levels in chains.values() for step in levels if step.group.name == ACCOUNTS}


def add_note(user, item, text, typed=""):
    """The note stands in the paper's history in Data verification, for every team that checks it."""
    from verification.services import decide

    if len(typed or text) > MOST_NOTE:
        raise bills.Refused(400, "A note has at most {} characters".format(MOST_NOTE))
    try:
        return decide.note(user, item.pk, text + (NOTE_MARK + typed.strip() if typed.strip() else ""))
    except decide.Refused as problem:
        raise bills.Refused(problem.status, str(problem))


def close_checks():
    """A paper request closes once its paper is past every level before Accounts (one sent back stays open) or the agreement is cancelled;
    a monitoring request once a visit covers the phase."""
    chains = steps.chains()
    done = [row.pk for row in CheckRequest.objects.filter(closed_on=None, kind=CheckRequest.PAPER).select_related("item")
            if not waits_for_data(row.item, chains) or row.item.facts.get("is_cancelled")]
    return CheckRequest.objects.filter(pk__in=done).update(closed_on=timezone.now()) + close_monitoring_checks()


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
            if entry is None or entry["state"] in monitoring.covered_states(setting):
                done.append(row.pk)
    return CheckRequest.objects.filter(pk__in=done).update(closed_on=timezone.now())


def open_checks_for(user):
    close_checks()
    rows = CheckRequest.objects.filter(closed_on=None).select_related("item", "item__slum", "asked_by", "invoice")
    allowed = city_ids(user)
    return with_notes(list(rows if allowed is None else rows.filter(item__city_id__in=allowed)))


def with_notes(rows):
    """The requests with the note typed when asking, and the day their paper was sent back to the field team."""
    notes = {(item, user, at): text.partition(NOTE_MARK)[2] for item, user, at, text in Event.objects.filter(
        kind="note", item__in=[row.item_id for row in rows]).values_list("item_id", "user_id", "created_on", "comment")}
    for row in rows:
        row.note = notes.get((row.item_id, row.asked_by_id, row.asked_on), "")
        row.sent_back = row.item.rejected_on if row.item.status == REJECTED else None
    return rows
