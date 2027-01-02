"""A bill's lines worked out on the server from the challans chosen: houses, quantities, rates and sponsors from AVNI."""

import datetime
from collections import OrderedDict, defaultdict, namedtuple

from invoices import checks, elsewhere, extra, holding, periods, sources
from invoices.models import CASES, CHALLAN_FROM, CitySetting, InvoiceLine, KitItem, VendorRate, house_key
from invoices.money import house_order, line as money_line
from master.models import Slum
from mastersheet.extra_material import SHIFTED
from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.visits import DELIVERY_REGISTER, TRACKING
from survey.models import Record
from verification.services import facts, monitoring, readiness, steps
from verification.services.scope import setting_for


def challan_from(city):
    setting = CitySetting.objects.filter(city=city).first()
    return setting.challan_from if setting else CHALLAN_FROM


def one_sponsor(city):
    """Whether a challan of the city holds houses of one sponsor only (billed whole)."""
    setting = CitySetting.objects.filter(city=city).first()
    return setting.challan_one_sponsor if setting else False


def sponsor_name(entry):
    return ((entry.get("facts") or {}).get("avni_sponsor") or "").strip()


def kept_materials(invoice):
    """Materials already on a saved bill: they stay billable on it after being switched off or stopped."""
    if invoice is None or not invoice.pk:
        return frozenset()
    return frozenset(InvoiceLine.objects.filter(invoice=invoice).values_list("material_id", flat=True))


def rate_card(vendor, day, keep=()):
    """{material: VendorRate} on the day, one query. A switched-off material or a stopped rate leaves the card, except
    for the materials in keep (those already on the bill being changed, so an entered bill keeps its lines)."""
    card, stopped = {}, set()
    for row in VendorRate.objects.filter(vendor=vendor, valid_from__lte=day).select_related("material").order_by("valid_from", "id"):
        if row.stops:
            stopped.add(row.material)
        else:
            card[row.material] = row
            stopped.discard(row.material)
    return {material: row for material, row in card.items()
            if material.id in keep or (material.is_active and material not in stopped)}


def kits_on(city, day):
    """{(kit type, phase): {material id: quantity}} on the day, one query; quantity 0 takes an item out."""
    latest = {}
    for row in KitItem.objects.filter(city=city, valid_from__lte=day).order_by("valid_from", "id"):
        latest[(row.kit_type, row.phase, row.material_id)] = row.qty_per_house
    kits = defaultdict(dict)
    for (kit_type, phase, material_id), quantity in latest.items():
        if quantity > 0:
            kits[(kit_type, phase)][material_id] = quantity
    return kits


class Picture:
    """What AVNI and verification say about one city on one day, read once per slum."""

    def __init__(self, city, day):
        self.city, self.day = city, day
        self.draft = None       # what the page sent for the bill being worked out, see elsewhere.begin
        self.challan_from = challan_from(city)
        self.one_sponsor = one_sponsor(city)
        verification = setting_for(city.id)
        self.verify_from = verification.verify_from if verification else None
        self.monitored_states = monitoring.covered_states(verification)
        self.needs_agreement = bool(verification and verification.bill_needs_agreement)
        self.chains = steps.chains()
        self.slums = {slum.id: slum for slum in Slum.objects.filter(electoral_ward__administrative_ward__city=city)
                      .select_related("electoral_ward__administrative_ward__city")}
        self.cache, self.cards, self.held, self.shifts, self.eligible_cache, self.projects = {}, {}, {}, {}, {}, {}
        self.kits = kits_on(city, day)
        self.counted = set(sources.count_materials(city.id).values())
        self.compulsory = sources.compulsory_materials(city.id)
        from invoices import switch
        from invoices.models import TRIAL

        self.trial = switch.mode_for(city) == TRIAL

    def challan_slums(self):
        """Slums of the city whose register has a live challan: the only ones a vendor's challans can be in."""
        if "challan slums" not in self.cache:
            self.cache["challan slums"] = sorted(set(Record.objects.filter(
                slum_id__in=list(self.slums), kind="subject", is_voided=False,
                subject_type=DELIVERY_REGISTER).values_list("slum_id", flat=True)))
        return self.cache["challan slums"]

    def card(self, vendor, keep=frozenset()):
        key = (vendor.id, frozenset(keep))
        if key not in self.cards:
            self.cards[key] = rate_card(vendor, self.day, keep)
        return self.cards[key]

    def billed(self, slum_ids, invoice=None, practice=None, only_copied=False):
        """{(slum id, house key, material id, phase): (bill number, vendor name)} of the normal material on other bills."""
        return self.holding(slum_ids, invoice, practice, only_copied).bills()

    def holding(self, slum_ids, invoice=None, practice=None, only_copied=False):
        """What other bills hold; a trial bill (practice, or a new bill while the city is on trial) is also held by other trial bills."""
        trial = bool(self.trial if practice is None else practice) and not only_copied
        key = (tuple(sorted(slum_ids)), invoice.pk if invoice is not None else None, trial, only_copied)
        if key not in self.held:
            held = self.held[key] = holding.Held(slum_ids, invoice, trial, only_copied)
            for slum_id in slum_ids:
                data = self.slum(slum_id)
                held.sort_periods(slum_id, data["houses"], data["challans"])
        return self.held[key]

    def hold_of(self, group, entry, material, vendor, invoice=None, practice=None, slum_ids=None):
        """The other bill that has this material of the house already, or the question a person must answer, else None."""
        own = self.held_here(group, entry, material, invoice, practice, slum_ids) or self.on_old_bill(
            group, entry, material, vendor, invoice, practice, slum_ids)
        return self.or_elsewhere(own, group, entry, material, vendor, invoice, practice)

    def on_old_bill(self, group, entry, material, vendor, invoice, practice, slum_ids):
        """The hold of an old-screen bill that has this phase of the house, or of the house it came from, under other items."""
        house, phase = entry["facts"], group["phase"]
        if not group["challan"] or house.get("parts") or house.get("delivery") or periods.several(house, phase):
            return None
        held, day = self.holding(slum_ids or {group["slum_id"]}, invoice, practice), group["challan"]["day"]
        row = held.on_old_bill(group["slum_id"], house, phase, material.id, vendor, day)
        if row is None:
            return self.shifted(held, group["slum_id"]).on_old_bill(house["uuid"], phase, material, vendor, day)
        return holding.Hold(holding.HELD, "House {}: its {} material is already on {}, so {} is not billed again. Is it missing "
                                    "there? Add it to that bill in the old screen".format(
                                        house["number"], PHASE_NAMES.get(phase, phase), holding.on_bill(row), material.name), "")

    def or_elsewhere(self, own, group, entry, material, vendor, invoice, practice):
        """own, what the bills of the house's own slum say, unless its material is billed at a house of another slum."""
        if own is not None and own.state == holding.HELD:
            return own
        other = elsewhere.hold(self, group, entry, vendor, invoice, practice)
        return named(other, material) if other is not None and (own is None or other.state == holding.HELD) else own

    def held_here(self, group, entry, material, invoice, practice, slum_ids):
        """hold_of, by the bills of the house's own slum."""
        held = self.holding(slum_ids or {group["slum_id"]}, invoice, practice)
        house, phase = entry["facts"], group["phase"]
        if periods.several(house, phase) and (group["slum_id"], house_key(house["number"]), material.id, phase) in held.unclear:
            row = held.unclear[(group["slum_id"], house_key(house["number"]), material.id, phase)]
            return holding.Hold(holding.ASK, "House {}: {} is on {}".format(house["number"], material.name, holding.on_bill(row)) +
                                holding.NO_CHALLAN.format(house["number"], holding.who_changes(row)), "")
        if house.get("parts"):
            return self.open_parts(group, entry, material, invoice, practice, slum_ids).hold
        if house.get("delivery"):
            return named(holding.extra_hold(held, group["slum_id"], house, phase, material.id), material)
        key, shifted = (group["slum_id"], periods.slot(house), material.id, phase), self.shifted(held, group["slum_id"])
        row = held.normal.get(key)
        if row is None:         # what a bill paid of it when it still was one of several parts
            mine = {house_key(number) for number in self.came_from(group, entry)} if key in held.parts else ()
            row = next((part for part in held.parts.get(key, ()) if mine.intersection(holding.came_from(part))), None)
        if row is None or house.get("untold") and len(house["vendor_names"].get(phase, ())) > 1:
            return named(shifted.hold(house["uuid"], phase, material.id, group["challan"], house.get("untold", "")), material)
        return named(shifted.restarted(house, phase, row), material) or holding.Hold(
            holding.HELD, "House {} is already billed for {} on {}".format(house["number"], material.name, holding.on_bill(row)), "")

    def shifted(self, held, slum_id):
        key = (id(held), slum_id)
        if key not in self.shifts:
            data = self.slum(slum_id)
            self.shifts[key] = holding.Shifted(held, slum_id, data["houses"], data["given_by"], data["challans"], data["parts"],
                                                lambda: self.once_on(slum_id))
        return self.shifts[key]

    def parts_of(self, slum_id, uuid, phase):
        """([holding.Part], "") when the house got this phase from several houses, ([], why they cannot be told) or ([], "")."""
        data = self.slum(slum_id)
        if (uuid, phase) not in data["split"]:
            house, found = data["houses"].get(uuid), ([], "")
            if house and house["form"] == TRACKING and data["parts"].several(uuid, phase):
                found = data["parts"].of(uuid, phase)
            data["split"][(uuid, phase)] = found
        return data["split"][(uuid, phase)]

    def open_parts(self, group, entry, material, invoice=None, practice=None, slum_ids=None):
        """What no bill has yet of the parts this challan brought, each with its giving house's own count."""
        slum_id, phase, mine = group["slum_id"], group["phase"], entry["facts"]["parts"]
        house = self.slum(slum_id)["houses"][entry["facts"]["uuid"]]
        every = self.parts_of(slum_id, house["uuid"], phase)[0]
        shifted = self.shifted(self.holding(slum_ids or {slum_id}, invoice, practice), slum_id)
        if material.id in self.counted:
            total = house["counts"].get(material.id)
            counts, fits = holding.counted(every, material.id, total)
        else:
            counts = {part.number: self.kits.get((part.kit_type, phase), {}).get(material.id) or 0 for part in every}
            total, fits = None, True
        given = any(counts.values())
        holds = {part.number: named(holding.part_hold(shifted, house, every, part, counts, total, phase, material.id, group["challan"]), material)
                 for part in every if counts[part.number] or not given}
        if not fits:
            vendors = set().union(*[part.vendors | part.unmapped for part in every])
            if len(vendors) == 1 and not any(holds.values()):        # all of it is one vendor's: the house's own count is right
                counts = dict.fromkeys(counts, 0)
                counts[every[0].number] = total or 0
                return OpenParts(every, counts, None, True, given)
            question = next((hold for hold in holds.values() if hold and hold.state == holding.ASK), None)
            if question is None and all(holds.values()):
                question = next(iter(holds.values()))
            return OpenParts([], counts, question or named(holding.Hold(holding.ASK, holding.wrong_sum(house, every, counts, total), ""), material),
                             False, given)
        asked = [holds.get(part.number) for part in mine if holds.get(part.number)]
        hold = next((one for one in asked if one.state == holding.ASK), asked[0] if asked else None)
        free = [part for part in mine if part.number in holds and holds[part.number] is None]
        whole = len(free) == len(holds) and not any(holds.values())
        return OpenParts([] if hold and hold.state == holding.ASK else free, counts, hold, whole, given)

    def first_of(self, group, house, material, invoice, practice, slum_ids):
        """Whether the row of a house with several agreements is its unnamed one: the oldest, while no other bill has that place."""
        phase, held = group["phase"], self.holding(slum_ids or {group["slum_id"]}, invoice, practice)
        options = periods.listed(house, phase)
        rows = [held.normal.get((group["slum_id"], periods.slot(one), material.id, phase)) for one in options if one["uuid"] != house["uuid"]]
        return options[0]["uuid"] == house["uuid"] and not any(row is not None and not row.repeat_reason for row in rows)

    def eligible(self, slum, numbers):
        """{number: readiness entry}, read once per slum for every house the slum's picture knows."""
        if slum.id not in self.eligible_cache:
            known = [house["number"] for house in self.slum(slum.id)["houses"].values() if house["number"]]
            self.eligible_cache[slum.id] = readiness.check(slum, sorted(set(known) | set(numbers))) if known or numbers else {}
        found = self.eligible_cache[slum.id]
        missing = [number for number in numbers if number not in found]
        if missing:
            found.update(readiness.check(slum, missing))
        return found

    def sponsor_projects(self, sponsor, slum):
        key = (sponsor.id if sponsor else None, slum.id)
        if key not in self.projects:
            self.projects[key] = sources.sponsor_projects(sponsor, slum)
        return self.projects[key]

    def slum(self, slum_id):
        if slum_id not in self.cache:
            challans = sources.challans([slum_id])
            houses = sources.houses(slum_id, city_id=self.city.id)
            served = {uuid for challan in challans for uuid in challan["house_uuids"]}
            for house in list(houses.values()):
                houses.update({one["uuid"]: one for one in house.get("periods", ())})
            states, waits = sources.papers(slum_id, self.chains)
            self.cache[slum_id] = {
                "challans": challans, "houses": houses, "states": states, "waits": waits,
                "missing": facts.missing_households(served - set(houses), slum_id),
                "given_by": holding.given_by_index(houses), "split": {},
            }
            self.cache[slum_id]["parts"] = holding.Parts(slum_id, self.city.id, houses, self.cache[slum_id]["given_by"])
        return self.cache[slum_id]

    def came_from(self, group, entry):
        """[number] of the houses the entry's material passed through before it, the nearest first."""
        data = self.slum(group["slum_id"])
        return holding.ancestors(data["houses"], data["given_by"], entry["facts"]["uuid"], group["phase"])

    def once_on(self, slum_id):
        """{(challan uuid, household uuid)} of the houses that data verification saw on a challan which no longer names them."""
        key = ("once on", slum_id)
        if key not in self.cache:
            self.cache[key] = sources.once_on(slum_id)
        return self.cache[key]

    def period_of(self, slum_id, uuid, challan):
        """(facts of the house in the agreement this challan is for, "") or (its facts with every vendor's name, the question)."""
        house = self.slum(slum_id)["houses"].get(uuid)
        if house is None or not periods.several(house, challan["phase"]):
            return house, ""
        phase, found = challan["phase"], periods.pick(house, challan["phase"], challan["day"])
        if found is not None:
            return found, ""
        return dict(house, **{name: dict(house[name], **{phase: set().union(*[one[name].get(phase, ()) for one in periods.listed(house, phase)])})
                              for name in ("vendors", "vendor_names", "unmapped")}), periods.untold(house, phase, challan)

    def monitored(self, slum_id):
        """{household uuid: {phase: monitoring entry}} of the slum, read once."""
        key = ("monitoring", slum_id)
        if key not in self.cache:
            self.cache[key] = monitoring.by_household(slum_id, self.verify_from) if self.verify_from else {}
        return self.cache[key]

    def unmonitored(self, challan, slum_id, uuid):
        """The monitoring entry of a house of the challan that still needs its visit before billing, else None.

        A phase verification does not ask a visit for (given before the start day, or no agreement paper yet) is not held:
        the data team could not clear it."""
        if challan["phase"] not in facts.MONITORED_PHASES or not checks.in_scope(challan["day"], self.verify_from):
            return None
        entry = self.monitored(slum_id).get(uuid, {}).get(challan["phase"])
        return entry if entry is not None and entry["state"] not in self.monitored_states else None

    def delivery_for(self, challan, slum_id, house, vendor):
        """(the delivery of the house this challan is for, None for its normal one; the question left, or ""): see extra."""
        parts = self.parts_of(slum_id, house["uuid"], challan["phase"])[0] if house else []
        if not parts and not (house and house["extra"].get(challan["phase"])):
            return None, ""
        others = [other for other in self.slum(slum_id)["challans"] if other["uuid"] != challan["uuid"]
                  and other["phase"] == challan["phase"] and periods.real(house["uuid"]) in other["house_uuids"]
                  and (self.period_of(slum_id, periods.real(house["uuid"]), other)[0] or house)["uuid"] == house["uuid"]]
        return extra.delivery_for(house, challan["phase"], challan, vendor, others, parts)

    def facts_of(self, slum_id, own, phase, delivery, day):
        """The house as one delivery of a phase sees it (own: its facts)."""
        if delivery:
            return extra.part_facts(own, phase, delivery, day) if delivery.get("parts") else extra.facts_for(own, phase, delivery)
        untold = self.parts_of(slum_id, own["uuid"], phase)[1] if own else ""
        if not untold:
            return own
        dates = own["toilet"]["dates"]      # the newest of several deliveries: an earlier challan is no wrong date
        if day and dates.get(phase) and day < dates[phase]:
            dates = dict(dates, **{phase: day})
        return dict(own, untold=untold, toilet=dict(own["toilet"], dates=dates))

    def challan_group(self, challan, slum_id, house_uuids=None, vendor=None):
        """The challan with its houses. vendor: who is billed; only a house with extra deliveries needs it, to say which
        delivery the challan is for when its date fits more than one."""
        data = self.slum(slum_id)
        entries = {}
        for uuid in challan["house_uuids"]:
            if house_uuids is not None and uuid not in house_uuids:
                continue
            own, which = self.period_of(slum_id, uuid, challan)
            delivery, unclear = self.delivery_for(challan, slum_id, own, vendor)
            unclear = which or unclear
            house = self.facts_of(slum_id, own, challan["phase"], delivery, challan["day"])
            entries[uuid] = {
                "uuid": uuid, "number": house["number"] if house else "", "facts": house,
                "key": extra.entry_key(uuid, delivery, periods.mark(own, challan["phase"]) if own else None),
                "problems": checks.house_problems(uuid, house, data["missing"].get(uuid), challan["phase"], challan, data["states"],
                                                  self.verify_from, self.challan_from, data["waits"], self.needs_agreement),
            }
            if delivery or unclear:
                entries[uuid]["problems"] += checks.delivery_problems(
                    uuid, own, challan["phase"], None if delivery and delivery.get("parts") else delivery, unclear)
        for uuid, entry in entries.items():
            before = entry["facts"] is not None and periods.MARK in entry["facts"]["uuid"]       # visits are for the present agreement
            missing = self.unmonitored(challan, slum_id, uuid) if entry["facts"] is not None and not before else None
            if missing:
                entry["problems"].append(checks.monitoring_problem(uuid, entry["number"], challan["phase"], missing, self.chains))
        problems = checks.challan_problems(challan, data["states"], self.verify_from, data["waits"])
        names = sorted({sponsor_name(entry) for entry in entries.values()} - {""})
        if self.one_sponsor and house_uuids is None and len(names) > 1:
            problems.append(checks.remark("A29", "Challan {} has houses of {} sponsors: {}".format(
                challan["number"], len(names), ", ".join(names))))
        key = "challan:" + challan["uuid"] + ("" if house_uuids is None else ":" + ",".join(sorted(entries)))
        return {"key": key, "source": "challan", "challan": challan, "slum_id": slum_id,
                "slum": self.slums.get(slum_id), "phase": challan["phase"], "houses": entries, "problems": problems}

    def toilet_group(self, vendor, slum_id, phase, house_uuids=None):
        data = self.slum(slum_id)
        if house_uuids is None:
            house_uuids = [uuid for uuid, house in data["houses"].items()
                           if house["toilet"]["dates"].get(phase) and house["toilet"]["dates"][phase] < self.challan_from
                           and vendor.id in house["vendors"].get(phase, set())]
        else:
            house_uuids = [one for uuid in house_uuids for one in self.given_before(slum_id, uuid, phase, vendor)]
        entries = {}
        for one in house_uuids:
            house, uuid = data["houses"].get(one), periods.real(one)
            marked = periods.mark(house, phase) if house else None
            parts = [part for part in self.parts_of(slum_id, one, phase)[0] if vendor.id in part.vendors or part.unmapped]
            delivery = {"parts": parts} if parts else None
            house = self.facts_of(slum_id, house, phase, delivery, None)
            entries[one] = {
                "uuid": uuid, "number": house["number"] if house else "", "facts": house, "key": extra.entry_key(uuid, delivery, marked),
                "problems": checks.house_problems(uuid, house, "The household is not in this slum's synced copy", phase, None, data["states"],
                                                  self.verify_from, self.challan_from, data["waits"], self.needs_agreement),
            }
        return {"key": "toilet:{}:{}".format(slum_id, phase), "source": "toilet", "challan": None, "slum_id": slum_id,
                "slum": self.slums.get(slum_id), "phase": phase, "houses": entries, "problems": []}

    def given_before(self, slum_id, uuid, phase, vendor):
        """The periods of a house whose material of the phase this vendor brought before challans were kept; the house itself
        when it has one agreement or none fits."""
        house = self.slum(slum_id)["houses"].get(uuid)
        if house is None or not periods.several(house, phase):
            return [uuid]
        return [one["uuid"] for one in periods.listed(house, phase) if vendor.id in one["vendors"].get(phase, ())
                and one["toilet"]["dates"].get(phase) and one["toilet"]["dates"][phase] < self.challan_from] or [uuid]

    def find_challan(self, uuid):
        slum_id = Record.objects.filter(external_id=uuid, kind="subject", is_voided=False,
                                        slum_id__in=list(self.slums)).values_list("slum_id", flat=True).first()
        if slum_id is None:
            return None, None
        found = [challan for challan in self.slum(slum_id)["challans"] if challan["uuid"] == uuid]
        return (found[0], slum_id) if found else (None, None)

    def all_challan_groups(self, vendor=None):
        for slum_id in self.challan_slums():
            for challan in self.slum(slum_id)["challans"]:
                yield self.challan_group(challan, slum_id, vendor=vendor)


"""What is open of a house that got a phase from several houses: free parts, {giving house: count}, the hold or question,
whether it is all of the phase, and whether any part has this material."""
OpenParts = namedtuple("OpenParts", "free counts hold whole given")


def named(hold, material):
    return hold and hold._replace(text=hold.text.replace("{material}", material.name), changed=hold.changed.replace("{material}", material.name))


def challan_group(city, uuid, day=None, picture=None, house_uuids=None, vendor=None):
    picture = picture or Picture(city, day or datetime.date.today())
    challan, slum_id = picture.find_challan(uuid)
    return picture.challan_group(challan, slum_id, house_uuids, vendor) if challan else None


def toilet_group(city, vendor, slum, phase, day, house_uuids=None, picture=None):
    picture = picture or Picture(city, day)
    return picture.toilet_group(vendor, slum.id, phase, house_uuids)


def not_given_why(house, phase, material, compulsory):
    """Why a house simply did not get this AVNI-counted item, or "" when its count is compulsory or cannot be trusted.

    Only the tracking form is trusted to leave a count blank on purpose. Type A-D fill bricks, cement and sand in
    themselves, so a missing one is a mistake in AVNI; for Other and for later phases an item may be left out."""
    if house["form"] != TRACKING or not (house["kit_type"] or house["kit_other"]):
        return ""
    for ids in compulsory:
        if material.id in ids:
            if any((house["counts"].get(other) or 0) > 0 for other in ids):
                return QUIET
            if phase == "p1" and house["kit_type"]:
                return ""
    return "Other: counts typed by hand" if house["kit_other"] else CASES.get(house["kit_type"], "")


QUIET = "got another kind of this item"


def compulsory_for(house, phase, material, compulsory):
    return phase == "p1" and bool(house["kit_type"]) and house["form"] == TRACKING and any(
        material.id in ids for ids in compulsory)


def shifted_into(group):
    """{house number: number of the house whose material it received} within one group."""
    moved = {}
    for entry in group["houses"].values():
        went = entry["facts"]["away"].get(group["phase"]) if entry["facts"] else None
        for target in went.to if went else ():
            moved[target] = entry["number"]
    return moved


def lines(vendor, groups, day, invoice=None, picture=None, typed=None, practice=None):
    """Draft lines: one per group and rate-card material of the group's phase, with the houses this vendor supplied.
    typed: {(house key, material id): (quantity, reason)} kit quantities changed on the bill; 0 leaves the house out."""
    typed = typed or {}
    if picture is None:
        slum = groups[0]["slum"] if groups and groups[0]["slum"] else (
            Slum.objects.select_related("electoral_ward__administrative_ward__city").get(pk=groups[0]["slum_id"])
            if groups else None)
        if slum is None:
            return []
        picture = Picture(slum.electoral_ward.administrative_ward.city, day)
    card = picture.card(vendor, kept_materials(invoice))
    slum_ids = {group["slum_id"] for group in groups}
    kits, counted = picture.kits, picture.counted
    found = []
    taken = {}
    for group in groups:
        slum = group["slum"] or picture.slums[group["slum_id"]]
        moved = shifted_into(group)
        entries = [entry for entry in group["houses"].values() if checks.billable(entry, group["phase"], vendor)]
        eligible = picture.eligible(slum, [entry["number"] for entry in entries]) if entries else {}
        projects = {}
        for material, rate in sorted(card.items(), key=lambda pair: (pair[0].display_order, pair[0].name)):
            if material.phase != group["phase"]:
                continue
            houses = []
            for entry in entries:
                house = entry["facts"]
                delivery = house.get("delivery")
                if delivery and material.id not in delivery["materials"] and (material.id in counted or not delivery["by_hand"]):
                    continue        # that extra delivery did not bring it
                parts = picture.open_parts(group, entry, material, invoice, practice, slum_ids) if house.get("parts") else None
                if parts and not parts.free and not parts.hold:
                    continue        # another giving house's part brought it
                hold = picture.or_elsewhere(parts.hold if not parts.free else None, group, entry, material, vendor, invoice, practice) \
                    if parts else picture.hold_of(group, entry, material, vendor, invoice, practice, slum_ids)
                if hold is not None:
                    if hold.state == holding.PAIR:
                        group.setdefault("asks", {})[entry["uuid"]] = (house["number"], hold.text)
                    elif hold.state == holding.ASK:
                        group.setdefault("ask", []).append((entry["uuid"], house["number"], hold.text))
                    elif hold.changed:
                        group.setdefault("changed", []).append((entry["uuid"], house["number"], hold.changed))
                    continue
                own_key = (group["slum_id"], periods.slot(house), material.id, group["phase"])
                keys = [own_key + (delivery and delivery["key"],)]
                if parts:
                    keys = [own_key + ("from", part.number) for part in parts.free]
                    first = next((taken[key] for key in keys if key in taken), None)
                    parts = parts._replace(free=[part for part, key in zip(parts.free, keys) if key not in taken], whole=parts.whole and first is None)
                    keys = [key for key in keys if key not in taken]
                if not keys or keys[0] in taken:
                    group.setdefault("repeated", []).append((house["number"], material.name, taken[keys[0]] if keys else first))
                    continue
                kit_quantity, reason = None, ""
                if material.id not in counted and (entry["key"], material.id) in typed:
                    kit_quantity = None if delivery else parts_count(parts) if parts else kits.get(
                        (house["kit_type"], group["phase"]), {}).get(material.id)
                    changed, reason = typed[(entry["key"], material.id)]
                    if changed == 0:
                        continue
                taken.update(dict.fromkeys(keys, (group["challan"] or {}).get("number") or "the toilet data"))
                bad_count = None
                if material.id in counted:
                    quantity = parts_count(parts) if parts else house["counts"].get(material.id)
                    source = "avni" if quantity is not None else ""
                    if quantity is not None and quantity < 0:
                        bad_count, quantity, source = quantity, None, ""
                    elif not quantity and not delivery:
                        why = not_given_why(house, group["phase"], material, picture.compulsory)
                        if why:
                            for key in keys:
                                taken.pop(key, None)
                        if why == QUIET:
                            continue
                        if why:
                            group.setdefault("not_given", []).append({
                                "uuid": entry["uuid"], "number": house["number"], "material": material.name,
                                "material_id": material.id, "why": why})
                            continue
                elif reason:
                    quantity, source = changed, "typed"
                elif delivery:
                    quantity, source = None, ""     # the kit is for a whole house, never for an extra
                elif parts:
                    quantity = parts_count(parts)
                    source = "kit" if quantity is not None else ""
                else:
                    quantity = kits.get((house["kit_type"], group["phase"]), {}).get(material.id)
                    source = "kit" if quantity is not None else ""
                chain = [] if delivery else parts_chain(parts.free) if parts else picture.came_from(group, entry)
                some = [part.number for part in parts.free] if parts and not parts.whole else []
                marked = periods.mark(house, group["phase"])
                repeat = extra.label(delivery) if delivery else extra.part_label(some) if some else ""
                if marked and not repeat and not picture.first_of(group, house, material, invoice, practice, slum_ids):
                    repeat = periods.label(marked)
                sponsor = house["sponsor"]
                if sponsor not in projects:
                    projects[sponsor] = picture.sponsor_projects(sponsor, slum)
                houses.append({
                    "uuid": entry["uuid"], "number": house["number"], "quantity": quantity, "qty_source": source,
                    "kit_type": house["kit_type"], "kit_other": house.get("kit_other", False), "avni_vendors": sorted(house["vendor_names"].get(group["phase"], set())),
                    "shifted_from": "" if delivery else ", ".join(part.number for part in parts.free) if parts
                                    else moved.get(house["number"], "") or ", ".join(chain[:1]),
                    "key": entry["key"], "extra": delivery, "came_from": chain, "part": some,
                    "days": [part.day for part in parts.free if part.day] if parts else [],
                    "repeat_reason": repeat, "period": marked, "sponsor": sponsor,
                    "avni_sponsor": house["avni_sponsor"], "sponsor_projects": projects[sponsor],
                    "sponsor_project": projects[sponsor][0] if len(projects[sponsor]) == 1 else None,
                    "eligible": eligible.get(house["number"], {}).get("ready"),
                    "missing_papers": eligible.get(house["number"], {}).get("missing", []), "bad_count": bad_count,
                    "problems": entry["problems"], "kit_quantity": kit_quantity, "change_reason": reason,
                    "compulsory": material.id in counted and not delivery and compulsory_for(house, group["phase"], material, picture.compulsory),
                })
            if not houses:
                continue
            added = vendor.gst_mode == "added"
            gst_percent = rate.gst_percent if added else rate.gst_percent * 0
            figures = money_line([house["quantity"] for house in houses if house["quantity"] is not None], rate.rate,
                                 gst_percent, added)
            found.append({
                "key": "{}:{}".format(group["key"], material.id), "group": group, "material": material,
                "slum_id": group["slum_id"], "phase": group["phase"], "source": group["source"],
                "challan": group["challan"], "rate": rate.rate, "gst_percent": gst_percent,
                "card_gst_percent": rate.gst_percent,
                "rate_source": "Rate card from {}".format(rate.valid_from.strftime("%d-%b-%Y")),
                "counted": material.id in counted,
                "houses": houses, "figures": figures,
            })
    return found


def parts_count(parts):
    """What the open parts add up to; None when none of them has this material at all."""
    return sum(parts.counts[part.number] for part in parts.free) or None


def parts_chain(parts):
    """[number] of every house these parts passed through, without repeats."""
    return list(OrderedDict.fromkeys(number for part in parts for number in part.through + [part.number] + part.before))


def left_out_by_item(group):
    """[{material, houses: [numbers], why}] of the houses that did not get an AVNI-counted item (not billed for it)."""
    found = {}
    for row in group.get("not_given", []):
        entry = found.setdefault(row["material_id"], {"material": row["material"], "houses": [], "why": row["why"]})
        if row["number"] not in entry["houses"]:
            entry["houses"].append(row["number"])
    for entry in found.values():
        entry["houses"].sort(key=house_order)
    return sorted(found.values(), key=lambda entry: entry["material"])


def vendor_houses(group, vendor):
    """Houses of the group that name this vendor, or whose vendor name for the phase is not mapped yet."""
    return [entry for entry in group["houses"].values() if entry["facts"] is None
            or vendor.id in entry["facts"]["vendors"].get(group["phase"], set())
            or entry["facts"]["unmapped"].get(group["phase"])]


def by_old_form(house, went, phase):
    """Whether only the toilet row of the old form says the shift, next to a Tracking entry that has the phase as given."""
    return bool(went.to) and not went.houses and house["form"] == TRACKING and bool(house["toilet"]["dates"].get(phase))


def still_names_the_giver(picture, group, vendor, invoice=None):
    """A challan that names a house whose material went to another one, by that house's Tracking entry, and nobody was billed
    for it: it waits for the challan to be changed, else the vendor's delivery would be nowhere on the page."""
    held, phase, slum_id, texts, numbers = picture.holding({group["slum_id"]}, invoice), group["phase"], group["slum_id"], [], []
    served = {uuid for challan in picture.slum(slum_id)["challans"] if challan["phase"] == phase for uuid in challan["house_uuids"]}
    for entry in vendor_houses(group, vendor):
        went = entry["facts"]["away"].get(phase) if entry["facts"] else None
        if not went or not (set(went.houses) - served or by_old_form(entry["facts"], went, phase)) \
                or not picture.slum(slum_id)["houses"][entry["facts"]["uuid"]]["away"].get(phase):
            continue
        keys = [(slum_id, house_key(number), material.id, phase) for material in picture.card(vendor) if material.phase == phase
                for number in [entry["number"]] + went.to]
        if any(key in held.normal or key in held.parts or key in held.received for key in keys):
            continue
        numbers.append(entry["number"])
        if not went.houses:
            texts.append("House {}: the old form says that its {} material went to {}. If challan {} is for new material of house {}, answer No to "
                         "\"{}\" in its Tracking entry in AVNI; if not, the challan must name {}".format(
                             entry["number"], PHASE_NAMES.get(phase, phase), checks.houses_text(went.to), group["challan"]["number"],
                             entry["number"], SHIFTED, checks.houses_text(went.to)))
            continue
        texts.append("House {}: {} material was shifted to {}; challan {} must name {} instead of {} in AVNI (Sanitation desk, Shifted "
                     "houses)".format(entry["number"], PHASE_NAMES.get(phase, phase), checks.houses_text(went.to), group["challan"]["number"],
                                      checks.houses_text(went.to), entry["number"]))
    if texts:
        group.update(lines=[], state="waiting", waiting_codes=["A7"] * len(texts), houses_to_bill=0,
                     house_numbers=sorted(numbers, key=house_order), waiting=texts)
    return bool(texts)


def ready(city, vendor, day, picture=None, invoice=None):
    """The vendor's challans in the city with something still to bill, ready ones first, then newest."""
    picture = picture or Picture(city, day)
    found = []
    for group in picture.all_challan_groups(vendor):
        mine = vendor_houses(group, vendor)
        if not any(entry["facts"] and vendor.id in entry["facts"]["vendors"].get(group["phase"], set()) for entry in mine):
            continue
        group_lines = lines(vendor, [group], day, invoice=invoice, picture=picture,
                            practice=invoice.is_practice if invoice is not None and invoice.pk else None)
        questions = group.get("ask", []) + (group.get("changed", []) if not group_lines else [])
        if not group_lines and questions:
            numbers = sorted({number for uuid, number, text in questions}, key=house_order)
            group.update(lines=[], state="waiting", waiting_codes=["A35"] * len(questions), houses_to_bill=0,
                         house_numbers=numbers, waiting=[text for uuid, number, text in questions])
            found.append(group)
            continue
        if not group_lines and not group.get("asks") and still_names_the_giver(picture, group, vendor, invoice):
            found.append(group)
            continue
        if not group_lines and not group.get("asks") and group.get("not_given"):
            left = left_out_by_item(group)
            numbers = sorted({number for item in left for number in item["houses"]}, key=house_order)
            group.update(lines=[], state="waiting", waiting_codes=["A33"], left_out=left, houses_to_bill=0,
                         house_numbers=numbers, waiting=["Nothing to bill: AVNI has no count (or 0) of {} for house{} {}".format(
                             ", ".join(item["material"] for item in left), "" if len(numbers) == 1 else "s", ", ".join(numbers))])
            found.append(group)
            continue
        if not group_lines and not group.get("asks"):
            if any(material.phase == group["phase"] for material in picture.card(vendor, kept_materials(invoice))):
                continue
            numbers = sorted({entry["number"] for entry in mine if entry["number"] and entry["facts"]
                              and vendor.id in entry["facts"]["vendors"].get(group["phase"], set())}, key=house_order)
            group.update(lines=[], state="waiting", waiting_codes=["A12"], needs_rates=True, houses_to_bill=len(numbers),
                         house_numbers=numbers, waiting=["No rates for {} items of {}: add them under Vendor rates".format(
                             PHASE_NAMES.get(group["phase"], group["phase"]), vendor.name)])
            found.append(group)
            continue
        stops = list(group["problems"]) + [checks.remark("A35", text, house=uuid, number=number) for uuid, number, text in questions]
        asks = group.get("asks", {})        # answered on the bill: the challan can be added, these houses wait for the answer
        billed = {house["uuid"] for line in group_lines for house in line["houses"]}.union(asks)
        for entry in mine:
            if any(problem.code == "A7" for problem in entry["problems"]):
                continue        # left out of the bill: its material is another house's
            problems = entry["problems"] + checks.vendor_problems(entry["uuid"], entry["facts"], group["phase"], vendor)
            stops.extend(problem for problem in checks.only_billed(problems, billed)
                         if problem.kind == checks.STOP and problem.code != "A10")
        for line in group_lines:
            for house in line["houses"]:
                stop = checks.count_stop(house, line["material"].name) if line.get("counted") else None
                if stop is not None:
                    stops.append(stop)
                elif house["quantity"] is None:
                    stops.append(checks.remark("A14", "House {}: no quantity for {} ({})".format(
                        house["number"], line["material"].name, "AVNI has no count for this house" if line.get("counted")
                        else "an extra delivery has no kit" if house["extra"]
                        else "no kit for {}".format(CASES.get(house["kit_type"], "case not set")))))
        waiting = [problem.text for problem in stops]
        group.update(lines=group_lines, stops=stops, waiting=waiting, waiting_codes=[problem.code for problem in stops],
                     left_out=left_out_by_item(group),
                     to_bill=billed, questions=[text for number, text in asks.values()],
                     state="waiting" if waiting else "ready", houses_to_bill=len(billed),
                     house_numbers=sorted({house["number"] for line in group_lines for house in line["houses"] if house["number"]}.union(
                         number for number, text in asks.values()), key=house_order))
        found.append(group)
    return sorted(found, key=lambda group: (group["state"] != "ready", -(group["challan"]["day"] or datetime.date.min).toordinal()))


def reasons(group):
    """The remarks that hold a waiting group: only of the houses this vendor is billed for, once that is worked out."""
    if "stops" in group:
        return group["stops"]
    return list(group["problems"]) + [problem for entry in group["houses"].values() for problem in entry["problems"]]


def vendors_with_work(city, day):
    """[(vendor, houses ready to bill)] for the vendor box, most houses first."""
    from invoices.models import Vendor

    picture = Picture(city, day)
    named = {vendor_id for slum_id in picture.challan_slums() for house in picture.slum(slum_id)["houses"].values()
             for vendor_id in extra.vendor_ids(house)}
    counts = []
    for vendor in Vendor.objects.filter(pk__in=named, is_active=True):
        houses = sum(group["houses_to_bill"] for group in ready(city, vendor, day, picture) if group["state"] == "ready")
        if houses:
            counts.append((vendor, houses))
    return sorted(counts, key=lambda pair: (-pair[1], pair[0].name))
