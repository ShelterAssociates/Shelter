"""Which bill already holds a house's material, so that no delivery is paid twice.

A house's normal material is held under its own number and material (the database refuses a second one). Four more cases
are worked out here: an extra delivery, held by the day it was entered; material that was billed under the house it came
from (or went to) before it was shifted; material of several giving houses, where each house's part is a delivery of
its own (Part); and a house with a second agreement, whose rows are held for the agreement they are for (periods). Where it
cannot be told whether it is the same delivery, a person decides: the text says what clears it. A house that is in none of
these cases is held by its own rows only."""

from collections import defaultdict, namedtuple

from django.db.models import Q

from invoices import extra, periods
from invoices.models import InvoiceHouse, house_key
from mastersheet.sheet.challans import PHASE_NAMES
from verification.services.system_checks import is_real_number, number_key

FIELDS = ("slum_id", "household_key", "material_id", "phase", "line__invoice__bill_number", "line__invoice__vendor__name",
          "line__invoice__vendor_id", "quantity", "line__challan_uuid", "line__challan_date", "repeat_reason", "shifted_from",
          "verified_at_save", "line__invoice__bill_date", "household_number", "line__challan_number", "line__invoice__status",
          "line__invoice__source")
Row = namedtuple("Row", "slum_id key material_id phase bill vendor vendor_id quantity challan_uuid challan_date repeat_reason "
                        "shifted_from saved bill_date number challan_number status source")
HELD, ASK, SOME = "held", "ask", "some"      # some: held, but not all that a middle house passed on
PAIR = "pair"       # a person must say whether two houses of two slums got the same material (elsewhere)
Hold = namedtuple("Hold", "state text changed")


class Held:
    """The house rows of other bills in some slums, sorted by what they hold. trial: for a trial bill, which the other trial
    bills hold too; what it was saved with stays on it."""

    def __init__(self, slum_ids, invoice=None, trial=False, only_copied=False):
        rows = InvoiceHouse.objects.filter(slum_id__in=list(slum_ids))
        rows = rows.filter(Q(is_active=True) | Q(line__invoice__is_practice=True)).exclude(
            line__invoice__status="cancelled") if trial else rows.filter(is_active=True)
        mine = InvoiceHouse.objects.filter(line__invoice=invoice) if invoice is not None and invoice.pk else InvoiceHouse.objects.none()
        self.own = set((mine if trial else mine.filter(is_active=True)).values_list("slum_id", "household_key", "material_id", "phase"))
        if only_copied:
            rows = rows.filter(line__invoice__source="copied")
        if invoice is not None and invoice.pk:
            rows = rows.exclude(line__invoice=invoice)
        self.normal, self.extras, self.received, self.parts = {}, defaultdict(list), defaultdict(list), defaultdict(list)
        self.dated, self.unclear = [], {}       # rows of a second agreement; rows no period can be told for
        self.copied = defaultdict(list)         # {(slum id, house key, phase): [row]} of the old screen's bills
        for values in rows.order_by("is_active", "id").values_list(*FIELDS):
            row = Row(*values)
            key = (row.slum_id, row.key, row.material_id, row.phase)
            if trial and key in self.own:
                continue
            if row.source == "copied":
                self.copied[(row.slum_id, row.key, row.phase)].append(row)
            saved = row.saved if isinstance(row.saved, dict) else {}
            if saved.get("extra"):
                self.extras[key].append(row)
            elif saved.get("part") or saved.get("period") or not row.repeat_reason:
                if saved.get("part"):
                    self.parts[key].append(row)
                elif saved.get("period"):
                    self.dated.append(row)
                else:
                    self.normal[key] = row
                for giver in came_from(row):
                    self.received[(row.slum_id, giver, row.material_id, row.phase)].append(row)

    def sort_periods(self, slum_id, houses, challans):
        """Puts the rows of each house with a second agreement under the agreement they are for."""
        again = {house_key(house["number"]): house for house in houses.values() if house.get("periods") and house["number"]
                 and house["uuid"] == house["periods"][-1]["uuid"]}
        register = {challan["uuid"]: challan for challan in challans}

        def place(row):
            house = again.get(row.key)
            found = periods.of_row(row, house, register) if house else None
            if house and found is None:
                self.unclear[(slum_id, row.key, row.material_id, row.phase)] = row
            return (slum_id, periods.slot(found) if found else row.key, row.material_id, row.phase) if found or not house else None

        moved = [row for key, row in list(self.normal.items()) if key[0] == slum_id and key[1] in again]
        for row in moved:
            del self.normal[(slum_id, row.key, row.material_id, row.phase)]
        for row in moved + [row for row in self.dated if row.slum_id == slum_id]:
            key = place(row)
            if key:
                self.normal[key] = row
        for listed in (self.extras, self.parts):
            for key in [key for key in listed if key[0] == slum_id and key[1] in again]:
                for row in listed.pop(key):
                    found = place(row)
                    if found:
                        listed[found].append(row)

    def on_old_bill(self, slum_id, house, phase, material_id, vendor, day):
        """The vendor's old-screen bill that has other items of this house's phase, dated on or after the challan, else None.
        Old bills name no challan and call an item differently ("Tiles 12x12"), so one holds the whole phase of the house."""
        key = (slum_id, house_key(house["number"]), phase)
        if day is None or key[:2] + (material_id, phase) in self.own:
            return None
        return next((row for row in self.copied.get(key, ()) if row.vendor_id == vendor.id and row.bill_date and row.bill_date >= day), None)

    def bills(self):
        """{(slum id, house key, material id, phase): (bill number, vendor name)} of the normal material."""
        return {key: (row.bill, row.vendor) for key, row in self.normal.items()}


def stored(house):
    """A stored InvoiceHouse as a Row."""
    values = []
    for name in FIELDS:
        value = house
        for part in name.split("__"):
            value = getattr(value, part)
        values.append(value)
    return Row(*values)


def came_from(row):
    """[key] of the houses the material of a stored row had come from, [] when the row does not say."""
    saved = row.saved if isinstance(row.saved, dict) else {}
    return [house_key(giver) for giver in saved.get("came_from") or (row.shifted_from.split(", ") if row.shifted_from else [])]


def on_bill(row):
    return "bill {} ({})".format(row.bill, row.vendor)


def who_changes(row):
    """What must happen before accounts can change the bill, for the end of a text that asks for it."""
    if row.source == "copied":
        return " (it was copied from the old screen: change it there)"
    return " (it is paid: an administrator has to take it out of paid first)" if row.status == "paid" else ""


NO_CHALLAN = ", which names no challan. House {} got material twice, and it cannot be told which one that bill is for: cancel it and " \
             "enter it again with its challan{}"


def number_text(value):
    return "{:f}".format(value.normalize()) if value is not None else "no count"


# ---------- material that was shifted ----------

def givers(houses, given_by, uuid, phase):
    """[(uuid or "", number, day it was shifted)] of the houses this house's material of the phase came from."""
    house = houses[uuid]
    source = house["came_from"].get(phase) or {"houses": []}
    found = {}
    for giver in source["houses"]:
        number = houses[giver["uuid"]]["number"] if giver["uuid"] in houses else giver["number"]
        if number:
            found[house_key(number)] = (period_that_gave(houses, giver["uuid"], uuid, phase), number, giver["shifted_on"])
    for giver in given_by.get((phase, house_key(house["number"])) if house["number"] else None, ()):
        if not periods.ran_on(house, houses[giver]["away"][phase].on):
            continue
        found.setdefault(house_key(houses[giver]["number"]), (giver, houses[giver]["number"], houses[giver]["away"][phase].on))
    found.pop(house_key(house["number"]) if house["number"] else "", None)
    return list(found.values())


def period_that_gave(houses, giver, receiver, phase):
    """The giving house, as the period whose entry says that this phase went to the receiving house."""
    every = houses[giver].get("periods") or [] if giver in houses else []
    return next((one["uuid"] for one in every if phase in one["away"] and periods.real(receiver) in one["away"][phase].houses), giver)


def given_by_index(houses):
    """{(phase, key of the receiving house): [uuid of a house whose entry or row says its material went there]}."""
    found = defaultdict(list)
    for uuid, house in houses.items():
        for phase, went in house["away"].items():
            for number in went.to if house["number"] else ():
                found[(phase, house_key(number))].append(uuid)
    return dict(found)


def ancestors(houses, given_by, uuid, phase, seen=()):
    """[number] of every house the material passed through before this one, the nearest first."""
    found = []
    for giver, number, _ in givers(houses, given_by, uuid, phase):
        if number not in found:
            found.append(number)
        if giver in houses and giver not in seen and giver != uuid:
            found += [other for other in ancestors(houses, given_by, giver, phase, tuple(seen) + (uuid,)) if other not in found]
    return found


def worst(states):
    """The first question of some states, else the first that is held in part, else the first that is held, else None."""
    return min((state for state in states if state), key=lambda state: (ASK, SOME, HELD).index(state[0]), default=None)


class Shifted:
    """Looks for the bill that already has a receiving house's material under another house's number."""

    def __init__(self, held, slum_id, houses, given_by, challans=(), parts=None, once_on=None):
        """once_on: the function that gives the {(challan uuid, household uuid)} that were on a challan and no longer are."""
        self.held, self.slum_id, self.houses, self.given_by, self.parts = held, slum_id, houses, given_by, parts
        self.once_on, self._by_key = once_on or set, None
        self.challans = {challan["uuid"]: challan for challan in challans}
        self.receivers, self.sold = defaultdict(list), defaultdict(list)
        for row in held.normal.values():
            if row.slum_id == slum_id:
                self.sold[(row.material_id, row.phase)].append(row)
        for uuid, house in houses.items():
            for phase in PHASE_NAMES:
                for giver, number, shifted_on in givers(houses, given_by, uuid, phase):
                    self.receivers[(house_key(number), phase)].append((uuid, giver, shifted_on))
        for uuid, house in houses.items():      # it gave that phase away, and has new material since
            for phase, went in house["left"].items() if house["number"] else ():
                found = self.receivers[(house_key(house["number"]), phase)]
                found += [(other, uuid, went.on) for other in went.houses if other in houses and other not in [one[0] for one in found]]

    @property
    def by_key(self):
        if self._by_key is None:
            self._by_key = {house_key(house["number"]): house for uuid, house in self.houses.items() if house["number"] and periods.real(uuid) == uuid}
        return self._by_key

    def hold(self, uuid, phase, material_id, challan, untold=""):
        """untold: why the parts of several giving houses cannot be told apart. It matters as soon as they have several vendors
        or a bill has some of them."""
        house = self.houses[uuid]
        given = house["toilet"]["dates"].get(phase)
        original = (house["came_from"].get(phase) or {}).get("day")
        states = self.states(uuid, phase, material_id, challan, [day for day in (given, original) if day], (uuid,))
        found = worst(states)
        if untold and (len(house["vendors"].get(phase, ())) + len(house["unmapped"].get(phase, ())) > 1
                       or found is not None and (None in states or found[0] != HELD)):
            return Hold(ASK, untold, "")
        if found is None:
            return self.undone(house, phase, material_id, challan, given)
        state, row, number = found
        if state != ASK:
            return Hold(HELD, "House {}: {{material}} came from house {} and is already billed on {}".format(
                house["number"], number, on_bill(row)), "")
        return self.other_date(house, row, number, given)

    def other_date(self, house, row, number, given):
        text = "House {}: {{material}} came from house {}, billed on {}".format(house["number"], number, on_bill(row))
        if row.challan_date is None:
            return Hold(ASK, text + NO_CHALLAN.format(number, who_changes(row)), "")
        return Hold(ASK, text + " for a delivery of {}; AVNI dates this one {}. If it is the same delivery, correct the date in AVNI; if house {} "
                                "got both, its challan of {} must be in the delivery register with house {}".format(
                                    extra.day_text(row.challan_date), extra.day_text(given), number, extra.day_text(row.challan_date), number), "")

    def states(self, uuid, phase, material_id, challan, days, seen):
        """For each giving house (held | ask, row, number of the giving house), or None when no bill has its material."""
        listed, found = givers(self.houses, self.given_by, uuid, phase), []
        for giver, number, shifted_on in listed:
            entry = self.parts.entry(giver, uuid, phase) if len(listed) > 1 and self.parts else None
            own = [entry["dates"][phase]] if entry and entry["dates"].get(phase) else days       # not the other house's day
            found.append(self.billed_under(giver, number, shifted_on, uuid, phase, material_id, challan, own, seen))
        return found

    def billed_under(self, giver, number, shifted_on, receiver, phase, material_id, challan, days, seen):
        key = (self.slum_id, house_key(number), material_id, phase)
        its = self.houses.get(giver)
        if its and periods.several(its, phase) and key in self.held.unclear:
            return ASK, self.held.unclear[key], number
        row = self.held.normal.get((self.slum_id, periods.slot(its), material_id, phase) if its and its["number"] else key)
        if row is not None:
            state = self.same_delivery(row, giver, shifted_on, receiver, phase, material_id, challan, days)
            if state:
                return state, row, number
        receiver_key = house_key(self.houses[receiver]["number"])
        for other in self.held.received.get(key, ()):       # billed at a house the material was moved on from since
            if other.key != receiver_key and not self.still_receives(other.key, number, phase) and is_near(other, challan, days):
                return HELD, other, number
        if giver in self.houses and giver not in seen:
            states = self.states(giver, phase, material_id, challan, days, seen + (giver,))
            found = worst(states)
            return (SOME,) + found[1:] if found and found[0] == HELD and None in states else found
        return None

    def still_receives(self, key, giver_number, phase):
        return any(self.houses[uuid]["number"] and house_key(self.houses[uuid]["number"]) == key
                   for uuid, giver, shifted_on in self.receivers.get((house_key(giver_number), phase), ()))

    def same_delivery(self, row, giver, shifted_on, receiver, phase, material_id, challan, days):
        if is_near(row, challan, days):
            return HELD
        if row.challan_date is None:
            return self.undated(row, giver, receiver, phase, material_id, days)
        if shifted_on and row.challan_date > shifted_on:
            return None         # the giving house's own new material, delivered after the shift
        other = self.challans.get(row.challan_uuid)
        if other and periods.real(giver) in other["house_uuids"] and not any(extra.near(other["day"], day) for day in days):
            return None         # another delivery, with its own challan in the register
        return ASK

    def undated(self, row, giver, receiver, phase, material_id, days):
        """A copied bill names no challan: it is for the shifted material, unless the giving house got new material since."""
        house = self.houses.get(giver)
        if self.only_delivery(row, house, phase, days):
            return HELD
        entry = self.parts.entry(giver, receiver, phase) if self.parts else None
        given = entry["counts"].get(material_id) if entry else None
        return HELD if given is not None and given == row.quantity != house["counts"].get(material_id) else ASK

    @staticmethod
    def only_delivery(row, house, phase, days):
        """Whether the giving house had no new material of its own before this bill."""
        own = house["toilet"]["dates"].get(phase) if house else None
        return own is None or not days or any(extra.near(own, day) for day in days) or bool(row.bill_date and own > row.bill_date)

    def on_old_bill(self, uuid, phase, material, vendor, day):
        """Held.on_old_bill of the houses the material came from: the old bill may call this item differently there too."""
        house = self.houses[uuid]
        if (self.slum_id, house_key(house["number"]), material.id, phase) in self.held.own:
            return None
        found = self.old_bill_of_giver(uuid, phase, material.id, vendor, day)
        if found is None:
            return None
        state, row, number = found
        text = "House {}: its {} material came from house {} and is already on {}".format(
            house["number"], PHASE_NAMES.get(phase, phase), number, on_bill(row))
        if state == ASK:
            return Hold(ASK, text + NO_CHALLAN.format(number, who_changes(row)), "")
        return Hold(HELD, text + ", so {} is not billed again. Is it missing there? Add it to that bill in the old screen".format(material.name), "")

    def old_bill_of_giver(self, uuid, phase, material_id, vendor, day, seen=()):
        """(held | ask, row, number of the giving house), or None when no old bill has the phase of any house it passed."""
        for giver, number, _ in givers(self.houses, self.given_by, uuid, phase):
            row = self.held.on_old_bill(self.slum_id, {"number": number}, phase, material_id, vendor, day)
            if row is not None:
                return HELD if self.only_delivery(row, self.houses.get(giver), phase, [day]) else ASK, row, number
            if giver in self.houses and giver not in seen:
                found = self.old_bill_of_giver(giver, phase, material_id, vendor, day, seen + (uuid,))
                if found:
                    return found
        return None

    def undone(self, house, phase, material_id, challan, given):
        """The material was billed at the house it had been shifted to, and the shift was taken back since."""
        for row in self.held.received.get((self.slum_id, house_key(house["number"]), material_id, phase), ()):
            if self.still_receives(row.key, house["number"], phase) or (given and row.bill_date and given > row.bill_date):
                continue
            if is_near(row, challan, [given]) or given is None or given.isoformat() in (row.saved.get("days") or ()):
                return Hold(HELD, "House {}: {{material}} is already billed under the house it was shifted to, on {}".format(
                    house["number"], on_bill(row)), "")
            return Hold(ASK, "House {}: {} has {{material}} that had come from it, for house {} and a delivery of {}. Cancel that bill or save it "
                             "again with its challan as it is now{}".format(
                                 house["number"], on_bill(row), row.number, extra.day_text(row.challan_date), who_changes(row)), "")
        return self.unnamed(house, phase, material_id, challan, given)

    def unnamed(self, house, phase, material_id, challan, given):
        """The same delivery on a bill that does not say whose it was, for a house this challan named before and names no
        more: that house has none in AVNI now, or the bill has what both houses have together. Only the challan's own history
        shows it: that bill is for this very challan (a copied one by its number), or data verification saw that house on it."""
        own = house_key(house["number"])
        for row in self.sold.get((material_id, phase), ()) if challan else ():
            if row.key == own or own in came_from(row) or row.vendor_id not in house["vendors"].get(phase, ()) \
                    or (given and row.bill_date and given > row.bill_date):
                continue
            other = self.by_key.get(row.key)
            if other is None or other.get("periods") or other["uuid"] in challan["house_uuids"] or phase in other["away"] \
                    or not (self.is_for(row, challan) or (challan["uuid"], other["uuid"]) in self.once_on()):
                continue
            mine = self.is_for(row, challan) or not (row.challan_uuid or is_real_number(row.challan_number))       # else it is for another challan
            count, its = house["counts"].get(material_id), other["counts"].get(material_id)
            if other["toilet"]["dates"].get(phase) is None and count in (None, row.quantity) and not came_from(row) and mine:
                return Hold(ASK, "House {}: {} has the same {{material}} ({}) for house {}, which has none in AVNI now. Cancel that bill or save it "
                                 "again with house {}{}; if house {} did get its own, enter that in AVNI".format(
                                     house["number"], on_bill(row), number_text(row.quantity), row.number, house["number"], who_changes(row),
                                     row.number), "")
            if count and its and count + its == row.quantity and givers(self.houses, self.given_by, other["uuid"], phase):
                return Hold(ASK, "House {}: {} has {} {{material}} for house {}, which is what both houses have together, and challan {} named house "
                                 "{} before. Cancel that bill or save it again with its challans as they are now{}; if house {} did get {}, "
                                 "correct its count in AVNI".format(
                                     house["number"], on_bill(row), number_text(row.quantity), row.number, challan["number"], row.number,
                                     who_changes(row), row.number, number_text(row.quantity)), "")
        return None

    @staticmethod
    def is_for(row, challan):
        if row.challan_uuid:
            return row.challan_uuid == challan["uuid"]
        return is_real_number(row.challan_number) and number_key(row.challan_number) == number_key(challan["number"])

    def restarted(self, house, phase, row):
        """A question when the bill of a house has the material it gave away since, and the house got new material of its own. A
        bill without a challan has the new one only when its count says so."""
        given, left = house["toilet"]["dates"].get(phase), house["left"].get(phase)
        if left and left.outside and (row.challan_date or row.bill_date) <= left.on:
            return Hold(ASK, "House {}: {} has the {{material}} that went outside the slum on {}; the new material of {} is not paid. In AVNI, put the "
                             "first delivery back in the Tracking entry that says so, and enter the new one in a new Tracking entry".format(
                                 house["number"], on_bill(row), extra.day_text(left.on), extra.day_text(given)), "")
        for uuid, giver, shifted_on in self.receivers.get((house_key(house["number"]), phase), ()) if given and phase not in house["away"] else ():
            receiver = self.houses[uuid]
            moved = shifted_on or (receiver["came_from"].get(phase) or {}).get("day")
            if not moved or given <= moved:
                continue
            if row.challan_date is None and row.bill_date >= given:
                if row.quantity == house["counts"].get(row.material_id):
                    continue
                return Hold(ASK, "House {}: {{material}} is on {}".format(house["number"], on_bill(row)) + NO_CHALLAN.format(
                    house["number"], who_changes(row)), "")
            if row.challan_date is None or row.challan_date <= moved:
                return Hold(ASK, "House {}: {} has the {{material}} that went to house {} since; the new material of {} is not paid. Save that bill "
                                 "again with the challan that now names house {}, then this one can be billed{}".format(
                                     house["number"], on_bill(row), receiver["number"], extra.day_text(given), receiver["number"], who_changes(row)), "")
        return None


# ---------- material of several giving houses ----------

"""What one giving house gave of a phase that came from several: its own count, vendor and day. through: the numbers of the
houses it passed on the way, the nearest first; before: of the houses it had come from; split: None, or when it also gave to
other houses their counts together, {} when they cannot be told."""
Part = namedtuple("Part", "uuid number through before day shifted_on counts kit_type vendors vendor_names unmapped split")


class Parts:
    """The parts of the houses of a slum that got one phase from several houses."""

    def __init__(self, slum_id, city_id, houses, given_by):
        self.slum_id, self.city_id, self.houses, self.given_by = slum_id, city_id, houses, given_by
        self._entries = None

    def entries(self, uuid):
        if self._entries is None:
            from invoices import sources

            wanted = {giver for house in self.houses for phase in PHASE_NAMES
                      for giver, number, day in givers(self.houses, self.given_by, house, phase) if giver}
            numbers = {house: facts["number"] for house, facts in self.houses.items()}
            self._entries = sources.giving_entries(self.slum_id, {periods.real(giver) for giver in wanted}, numbers, self.city_id)
        return self._entries.get(periods.real(uuid), [])

    def entry(self, giver, receiver, phase):
        """The giving house's Tracking entry that says this phase went to the receiving house, or None."""
        return next((entry for entry in self.entries(giver)
                     if phase in entry["away"] and periods.real(receiver) in entry["away"][phase].houses), None)

    def several(self, uuid, phase, seen=()):
        """Whether the phase of this house came from more than one house, directly or through the house that gave it."""
        found = givers(self.houses, self.given_by, uuid, phase)
        return len(found) > 1 or (len(found) == 1 and found[0][0] in self.houses and found[0][0] not in seen
                                  and self.several(found[0][0], phase, seen + (uuid,)))

    def of(self, uuid, phase, seen=()):
        """([Part], "") of the house's material, or ([], what is missing in AVNI)."""
        found, name = [], self.houses[uuid]["number"]
        for giver, number, shifted_on in givers(self.houses, self.given_by, uuid, phase):
            if giver in self.houses and giver not in seen and self.several(giver, phase):
                parts, missing = self.of(giver, phase, seen + (uuid,))
                if missing:
                    return [], missing
                found += [part._replace(through=[number] + part.through) for part in parts]
                continue
            entry = self.entry(giver, uuid, phase)
            if entry is None:
                return [], "House {}: its {} material came from several houses, and the Tracking entry of house {} does not say that it gave {} to " \
                           "house {}. Enter it in AVNI (what it got, and where it went)".format(
                               name, PHASE_NAMES[phase], number, PHASE_NAMES[phase], name)
            before = ancestors(self.houses, self.given_by, giver, phase) if giver in self.houses else []
            found.append(Part(giver, number, [], before, entry["dates"].get(phase), shifted_on or entry["away"][phase].on, entry["counts"],
                              entry["kit_type"], entry["vendors"].get(phase, set()), entry["vendor_names"].get(phase, set()),
                              entry["unmapped"].get(phase, set()), self.others(entry["away"][phase].houses, uuid, phase)))
        return found, ""

    def others(self, receivers, uuid, phase):
        """The counts together of the other houses the same material went to: see Part.split."""
        rest = [other for other in receivers if other != periods.real(uuid)]
        if not rest:
            return None
        if any(other not in self.houses or len(givers(self.houses, self.given_by, other, phase)) != 1 for other in rest):
            return {}
        found = defaultdict(int)
        for other in rest:
            for material_id, count in self.houses[other]["counts"].items():
                found[material_id] += count
        return dict(found)


def counted(parts, material_id, total):
    """({number of the giving house: its count}, whether they add up to the receiving house's own count).

    A house that also gave to others has here what they did not get; when that is not known, what is left of the total."""
    counts = {part.number: (part.counts.get(material_id) or 0) - ((part.split or {}).get(material_id) or 0) for part in parts}
    open_ones = [part for part in parts if part.split == {} and part.counts.get(material_id)]
    total = total or 0
    if len(open_ones) == 1:
        part = open_ones[0]
        left = total - sum(count for number, count in counts.items() if number != part.number)
        if 0 <= left <= counts[part.number]:
            counts[part.number] = left
    return counts, sum(counts.values()) == total


def wrong_sum(house, parts, counts, total):
    split = [part.number for part in parts if part.split == {}]
    text = "House {}: {{material}} came from {}, together {}, but house {} says {}. Correct the count of the house that is wrong in AVNI".format(
        house["number"], " and ".join("house {} ({})".format(number, number_text(extra.to_decimal(count))) for number, count in counts.items()),
        number_text(extra.to_decimal(sum(counts.values()))), house["number"], number_text(extra.to_decimal(total or 0)))
    return text + (", or let only one of houses {} give to more than one house".format(", ".join(split)) if len(split) > 1 else "")


def part_hold(shifted, house, parts, part, counts, total, phase, material_id, challan):
    """The bill that has this part already (Hold), a question, or None. parts, counts: every part of the phase and its count;
    total: the count of the receiving house, None for a kit item (an old bill of the house then has all of it)."""
    held, number = shifted.held, house["number"]
    for place in [number] + part.through:
        key = (shifted.slum_id, periods.slot(house) if place == number else house_key(place), material_id, phase)
        for row in held.parts.get(key, []) + ([held.normal[key]] if key in held.normal else []):
            named = came_from(row)
            if named and house_key(part.number) not in named:
                continue
            if not named and total is not None and row.quantity != total:       # an old or copied bill: which part is it?
                same = [other for other in parts if counts[other.number] == row.quantity and row.vendor_id in other.vendors]
                if len(same) != 1:
                    return Hold(ASK, "House {}: {} has {} {{material}} for house {}, and AVNI says {} came from several houses. Cancel that bill and "
                                     "enter it again with its challan{}, or correct the counts in AVNI".format(
                                         number, on_bill(row), number_text(row.quantity), place, number_text(extra.to_decimal(total or 0)),
                                         who_changes(row)), "")
                if same[0] is not part:
                    continue
            if row.vendor_id not in part.vendors:
                return Hold(ASK, "House {}: {} has {} {{material}} for house {}, with what {} brought. Open that bill and save it again, or cancel "
                                 "it{}".format(number, on_bill(row), number_text(row.quantity), place,
                                               ", ".join(sorted(part.vendor_names)) or "another vendor", who_changes(row)), "")
            return Hold(HELD, "House {}: {{material}} from house {} is already billed on {}".format(number, part.number, on_bill(row)), "")
    found = shifted.billed_under(part.uuid, part.number, part.shifted_on, house["uuid"], phase, material_id, challan,
                                 [part.day] if part.day else [], (house["uuid"],))
    if found is None:
        return None
    state, row, giver = found
    if state != ASK:
        return Hold(HELD, "House {}: {{material}} came from house {} and is already billed on {}".format(number, giver, on_bill(row)), "")
    return shifted.other_date(house, row, giver, part.day)


def is_near(row, challan, days):
    return bool(row.challan_uuid and challan and row.challan_uuid == challan["uuid"]) or any(
        extra.near(row.challan_date, day) for day in days)


# ---------- extra deliveries ----------

def matched(rows, deliveries, material_id):
    """({key of a delivery: the row that paid it}, [rows whose delivery AVNI no longer has]).

    By its date, else by the day it was entered when all but the date is the same: when one is taken out of the list, another
    can have its place. The same count and vendor alone prove nothing."""
    found, left = {}, list(rows)
    open_ones = [delivery for delivery in deliveries if material_id in delivery["materials"] or delivery["by_hand"]]

    def tests(row):
        paid = row.saved["extra"]
        dated = [d for d in deliveries if d["day"] and d["day"].isoformat() == paid.get("day")]
        yield [d for d in dated if d["key"] == paid.get("key")]
        yield [d for d in dated if d["key"][:10] == str(paid.get("key"))[:10]]      # another one of that day was taken out
        yield [d for d in deliveries if d["key"] == paid.get("key") and row.vendor_id in d["vendors"]
               and d["counts"].get(material_id) in (None, row.quantity)]        # only its date was corrected
        yield [d for d in open_ones if d["day"] and d["day"].isoformat() == paid.get("day")]

    for step in range(4):
        for row in list(left):
            fits = [delivery for delivery in list(tests(row))[step] if delivery["key"] not in found]
            if fits:
                found[fits[0]["key"]] = row
                left.remove(row)
    return found, left


def extra_hold(held, slum_id, house, phase, material_id):
    """The bill that has this extra delivery's material (house: facts of the delivery), a question, or None."""
    delivery = house["delivery"]
    rows = held.extras.get((slum_id, periods.slot(house), material_id, phase))
    if not rows:
        return None
    paid, orphans = matched(rows, house["extra"][phase], material_id)
    number, day = house["number"], extra.day_text(delivery["day"])
    row = paid.get(delivery["key"])
    if row is not None:
        count, changed = delivery["counts"].get(material_id), ""
        if count is not None and count != row.quantity:
            changed = "House {}: {{material}} of the extra delivery of {} is billed as {} on {}, AVNI now says {}; correct AVNI " \
                      "or save that bill again{}".format(number, day, number_text(row.quantity), on_bill(row), number_text(count), who_changes(row))
        elif delivery["vendors"] and row.vendor_id not in delivery["vendors"]:
            changed = "House {}: {{material}} of the extra delivery of {} is already on {}, AVNI now names another vendor; " \
                      "correct AVNI or cancel that bill{}".format(number, day, on_bill(row), who_changes(row))
        return Hold(HELD, "House {}: the extra {{material}} of {} is already billed on {}".format(number, day, on_bill(row)), changed)
    if orphans:
        gone = extra.day_text(extra_day(orphans[0]))
        return Hold(ASK, "House {}: {} has extra {{material}} of {} that AVNI no longer shows. If this delivery of {} is the same one, save "
                         "that bill again with this challan; if both came, enter the one of {} in AVNI again; if that one never came, "
                         "cancel that bill{}".format(number, on_bill(orphans[0]), gone, day, gone, who_changes(orphans[0])), "")
    return None


def extra_day(row):
    from mastersheet.extra_material import day

    return day(row.saved["extra"].get("day"))
