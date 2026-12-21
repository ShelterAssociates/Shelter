"""A bill's lines worked out on the server from the challans chosen: houses, quantities, rates and sponsors from AVNI."""

import datetime
from collections import defaultdict

from invoices import checks, sources
from invoices.models import CASES, CHALLAN_FROM, CitySetting, InvoiceHouse, InvoiceLine, KitItem, VendorRate, house_key
from invoices.money import house_order, line as money_line
from master.models import Slum
from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.visits import DELIVERY_REGISTER, TRACKING
from survey.models import Record
from verification.services import facts, monitoring, readiness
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


def billed(slum_ids, invoice=None, without_copied=False, only_copied=False):
    """{(slum id, house key, material id, phase): (bill number, vendor name)} held by active houses of other bills.
    without_copied leaves out bills copied from the old screen (a trial bill may take their houses); only_copied gives
    just those."""
    rows = InvoiceHouse.objects.filter(slum_id__in=list(slum_ids), is_active=True, repeat_reason="")
    if without_copied:
        rows = rows.exclude(line__invoice__source="copied")
    if only_copied:
        rows = rows.filter(line__invoice__source="copied")
    if invoice is not None and invoice.pk:
        rows = rows.exclude(line__invoice=invoice)
    return {(slum_id, key, material_id, phase): (number, vendor) for slum_id, key, material_id, phase, number, vendor in
            rows.values_list("slum_id", "household_key", "material_id", "phase", "line__invoice__bill_number",
                             "line__invoice__vendor__name")}


class Picture:
    """What AVNI and verification say about one city on one day, read once per slum."""

    def __init__(self, city, day):
        self.city, self.day = city, day
        self.challan_from = challan_from(city)
        self.one_sponsor = one_sponsor(city)
        verification = setting_for(city.id)
        self.verify_from = verification.verify_from if verification else None
        self.slums = {slum.id: slum for slum in Slum.objects.filter(electoral_ward__administrative_ward__city=city)
                      .select_related("electoral_ward__administrative_ward__city")}
        self.cache, self.cards, self.held, self.eligible_cache, self.projects = {}, {}, {}, {}, {}
        self.kits = kits_on(city, day)
        self.counted = set(sources.count_materials(city.id).values())
        self.compulsory = sources.compulsory_materials(city.id)
        from invoices import switch
        from invoices.models import TRIAL

        self.trial = switch.mode_for(city) == TRIAL

    def challan_slums(self):
        """Slums of the city whose register has a live challan: the only ones a vendor's challans can be in."""
        return sorted(set(Record.objects.filter(slum_id__in=list(self.slums), kind="subject", is_voided=False,
                                                subject_type=DELIVERY_REGISTER).values_list("slum_id", flat=True)))

    def card(self, vendor, keep=frozenset()):
        key = (vendor.id, frozenset(keep))
        if key not in self.cards:
            self.cards[key] = rate_card(vendor, self.day, keep)
        return self.cards[key]

    def billed(self, slum_ids, invoice=None, practice=None, only_copied=False):
        """Held houses; a trial bill (practice, or a new bill while the city is on trial) is not held by old-screen bills."""
        without = self.trial if practice is None else practice
        key = (tuple(sorted(slum_ids)), invoice.pk if invoice is not None else None, bool(without), only_copied)
        if key not in self.held:
            self.held[key] = billed(slum_ids, invoice, without_copied=bool(without) and not only_copied, only_copied=only_copied)
        return self.held[key]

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
            self.cache[slum_id] = {
                "challans": challans, "houses": houses, "states": sources.paper_states(slum_id),
                "missing": facts.missing_households(served - set(houses), slum_id),
            }
        return self.cache[slum_id]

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
        return entry if entry is not None and entry["state"] not in monitoring.COVERED else None

    def challan_group(self, challan, slum_id, house_uuids=None):
        data = self.slum(slum_id)
        entries = {}
        for uuid in challan["house_uuids"]:
            if house_uuids is not None and uuid not in house_uuids:
                continue
            house = data["houses"].get(uuid)
            entries[uuid] = {
                "uuid": uuid, "number": house["number"] if house else "", "facts": house,
                "problems": checks.house_problems(uuid, house, data["missing"].get(uuid), challan["phase"], challan,
                                                  data["states"], self.verify_from, self.challan_from),
            }
        for uuid, entry in entries.items():
            missing = self.unmonitored(challan, slum_id, uuid) if entry["facts"] is not None else None
            if missing:
                entry["problems"].append(checks.monitoring_problem(uuid, entry["number"], challan["phase"], missing))
        problems = checks.challan_problems(challan, data["states"], self.verify_from)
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
        entries = {}
        for uuid in house_uuids:
            house = data["houses"].get(uuid)
            entries[uuid] = {
                "uuid": uuid, "number": house["number"] if house else "", "facts": house,
                "problems": checks.house_problems(uuid, house, "The household is not in this slum's synced copy", phase,
                                                  None, data["states"], self.verify_from, self.challan_from),
            }
        return {"key": "toilet:{}:{}".format(slum_id, phase), "source": "toilet", "challan": None, "slum_id": slum_id,
                "slum": self.slums.get(slum_id), "phase": phase, "houses": entries, "problems": []}

    def find_challan(self, uuid):
        slum_id = Record.objects.filter(external_id=uuid, kind="subject", is_voided=False,
                                        slum_id__in=list(self.slums)).values_list("slum_id", flat=True).first()
        if slum_id is None:
            return None, None
        found = [challan for challan in self.slum(slum_id)["challans"] if challan["uuid"] == uuid]
        return (found[0], slum_id) if found else (None, None)

    def all_challan_groups(self):
        for slum_id in self.challan_slums():
            for challan in self.slum(slum_id)["challans"]:
                yield self.challan_group(challan, slum_id)


def challan_group(city, uuid, day=None, picture=None, house_uuids=None):
    picture = picture or Picture(city, day or datetime.date.today())
    challan, slum_id = picture.find_challan(uuid)
    return picture.challan_group(challan, slum_id, house_uuids) if challan else None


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
        target = entry["facts"]["shifted_to"].get(group["phase"]) if entry["facts"] else None
        if target:
            moved[target] = entry["number"]
    return moved


def lines(vendor, groups, day, invoice=None, picture=None, typed=None, practice=None):
    """Draft lines: one per group and rate-card material of the group's phase, with the houses this vendor supplied.
    typed: {(house uuid, material id): (quantity, reason)} kit quantities changed on the bill; 0 leaves the house out."""
    typed = typed or {}
    if picture is None:
        slum = groups[0]["slum"] if groups and groups[0]["slum"] else (
            Slum.objects.select_related("electoral_ward__administrative_ward__city").get(pk=groups[0]["slum_id"])
            if groups else None)
        if slum is None:
            return []
        picture = Picture(slum.electoral_ward.administrative_ward.city, day)
    card = picture.card(vendor, kept_materials(invoice))
    held = picture.billed({group["slum_id"] for group in groups}, invoice, practice)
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
                key = (group["slum_id"], house_key(house["number"]), material.id, group["phase"])
                if key in held:
                    continue
                if key in taken:
                    group.setdefault("repeated", []).append((house["number"], material.name, taken[key]))
                    continue
                kit_quantity, reason = None, ""
                if material.id not in counted and (entry["uuid"], material.id) in typed:
                    kit_quantity = kits.get((house["kit_type"], group["phase"]), {}).get(material.id)
                    changed, reason = typed[(entry["uuid"], material.id)]
                    if changed == 0:
                        continue
                taken[key] = (group["challan"] or {}).get("number") or "the toilet data"
                bad_count = None
                if material.id in counted:
                    quantity = house["counts"].get(material.id)
                    source = "avni" if quantity is not None else ""
                    if quantity is not None and quantity < 0:
                        bad_count, quantity, source = quantity, None, ""
                    elif not quantity:
                        why = not_given_why(house, group["phase"], material, picture.compulsory)
                        if why == QUIET:
                            taken.pop(key, None)
                            continue
                        if why:
                            taken.pop(key, None)
                            group.setdefault("not_given", []).append({
                                "uuid": entry["uuid"], "number": house["number"], "material": material.name,
                                "material_id": material.id, "why": why})
                            continue
                elif reason:
                    quantity, source = changed, "typed"
                else:
                    quantity = kits.get((house["kit_type"], group["phase"]), {}).get(material.id)
                    source = "kit" if quantity is not None else ""
                sponsor = house["sponsor"]
                if sponsor not in projects:
                    projects[sponsor] = picture.sponsor_projects(sponsor, slum)
                houses.append({
                    "uuid": entry["uuid"], "number": house["number"], "quantity": quantity, "qty_source": source,
                    "kit_type": house["kit_type"], "kit_other": house.get("kit_other", False), "avni_vendors": sorted(house["vendor_names"].get(group["phase"], set())),
                    "shifted_from": moved.get(house["number"], ""), "sponsor": sponsor,
                    "avni_sponsor": house["avni_sponsor"], "sponsor_projects": projects[sponsor],
                    "sponsor_project": projects[sponsor][0] if len(projects[sponsor]) == 1 else None,
                    "eligible": eligible.get(house["number"], {}).get("ready"),
                    "missing_papers": eligible.get(house["number"], {}).get("missing", []), "bad_count": bad_count,
                    "problems": entry["problems"], "kit_quantity": kit_quantity, "change_reason": reason,
                    "compulsory": material.id in counted and compulsory_for(house, group["phase"], material, picture.compulsory),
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


def ready(city, vendor, day, picture=None, invoice=None):
    """The vendor's challans in the city with something still to bill, ready ones first, then newest."""
    picture = picture or Picture(city, day)
    found = []
    for group in picture.all_challan_groups():
        mine = vendor_houses(group, vendor)
        if not any(entry["facts"] and vendor.id in entry["facts"]["vendors"].get(group["phase"], set()) for entry in mine):
            continue
        group_lines = lines(vendor, [group], day, invoice=invoice, picture=picture,
                            practice=invoice.is_practice if invoice is not None and invoice.pk else None)
        if not group_lines and group.get("not_given"):
            left = left_out_by_item(group)
            numbers = sorted({number for item in left for number in item["houses"]}, key=house_order)
            group.update(lines=[], state="waiting", waiting_codes=["A33"], left_out=left, houses_to_bill=0,
                         house_numbers=numbers, waiting=["Nothing to bill: AVNI has no count (or 0) of {} for house{} {}".format(
                             ", ".join(item["material"] for item in left), "" if len(numbers) == 1 else "s", ", ".join(numbers))])
            found.append(group)
            continue
        if not group_lines:
            if any(material.phase == group["phase"] for material in picture.card(vendor, kept_materials(invoice))):
                continue
            numbers = sorted({entry["number"] for entry in mine if entry["number"] and entry["facts"]
                              and vendor.id in entry["facts"]["vendors"].get(group["phase"], set())}, key=house_order)
            group.update(lines=[], state="waiting", waiting_codes=["A12"], needs_rates=True, houses_to_bill=len(numbers),
                         house_numbers=numbers, waiting=["No rates for {} items of {}: add them under Vendor rates".format(
                             PHASE_NAMES.get(group["phase"], group["phase"]), vendor.name)])
            found.append(group)
            continue
        stops = list(group["problems"])
        billed = {house["uuid"] for line in group_lines for house in line["houses"]}
        for entry in mine:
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
                        else "no kit for {}".format(CASES.get(house["kit_type"], "case not set")))))
        waiting = [problem.text for problem in stops]
        group.update(lines=group_lines, waiting=waiting, waiting_codes=[problem.code for problem in stops],
                     left_out=left_out_by_item(group),
                     to_bill={house["uuid"] for line in group_lines for house in line["houses"]},
                     state="waiting" if waiting else "ready",
                     houses_to_bill=len({house["uuid"] for line in group_lines for house in line["houses"]}),
                     house_numbers=sorted({house["number"] for line in group_lines for house in line["houses"] if house["number"]},
                                          key=house_order))
        found.append(group)
    return sorted(found, key=lambda group: (group["state"] != "ready", -(group["challan"]["day"] or datetime.date.min).toordinal()))


def vendors_with_work(city, day):
    """[(vendor, houses ready to bill)] for the vendor box, most houses first."""
    from invoices.models import Vendor

    picture = Picture(city, day)
    named = {vendor_id for slum_id in picture.challan_slums() for house in picture.slum(slum_id)["houses"].values()
             for ids in house["vendors"].values() for vendor_id in ids}
    counts = []
    for vendor in Vendor.objects.filter(pk__in=named, is_active=True):
        houses = sum(group["houses_to_bill"] for group in ready(city, vendor, day, picture) if group["state"] == "ready")
        if houses:
            counts.append((vendor, houses))
    return sorted(counts, key=lambda pair: (-pair[1], pair[0].name))
