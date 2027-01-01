"""Material that went to a house outside the slum, and the house of another slum that can have got it.

The giving house keeps its challan and is billed (checks.house_problems says so). The house that got the material can have an entry
and a challan of its own in the other slum, for the same delivery. AVNI does not say which house that is, and the same challan
number in two slums proves nothing: one paper challan often serves several slums. So only two houses are ever questioned: the
giving house, and a house of another slum whose challan has the same number, phase and vendor and a near day, with the same
counts of this vendor's items. A person answers on the bill (A37): the same material, billed once at the house billed first, or
two deliveries, both billed. The answer is kept in the bill's reasons (Invoice.reasons, so in its history) and counts for the
vendor's other bills as long as that bill is not cancelled. Every other house of both challans is billed as always."""

from collections import defaultdict, namedtuple

from invoices import checks, extra
from invoices.holding import HELD, PAIR, Hold
from invoices.models import Invoice, InvoiceHouse
from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.visits import DAILY_REPORTING, DELIVERY_REGISTER, TRACKING
from survey.models import Answer, Record
from verification.services import facts
from verification.services.system_checks import is_real_number, number_key

CODE = "A37"
SAME, TWO = "The same material", "Two deliveries"
Side = namedtuple("Side", "slum_id key entry group")        # one of the two houses; key: its key on the page (extra.entry_key)
Pair = namedtuple("Pair", "code phase giver other alike")   # alike: the day and the counts are the same too


def answer_of(text):
    return next((answer for answer in (SAME, TWO) if str(text or "").startswith(answer)), "")


def is_answer(code):
    return str(code).split(":")[0] == CODE


def left_houses(picture):
    """{slum id: {uuid of a household whose material went outside its slum}} of the city, one query for the page."""
    if "left the slum" not in picture.cache:
        found = defaultdict(set)
        for slum_id, uuid in Answer.objects.filter(
                question__name=facts.SHIFTED, value_text=facts.OUTSIDE, record__slum_id__in=list(picture.slums), record__is_voided=False,
                record__kind="program_encounter", record__encounter_type__in=(TRACKING, DAILY_REPORTING)).values_list(
                    "record__slum_id", "record__subject_external_id"):
            found[slum_id].add(uuid)
        picture.cache["left the slum"] = dict(found)
    return picture.cache["left the slum"]


def slums_by_number(picture):
    """{challan number: {slum id}} of the city's delivery register."""
    records = {row["id"]: row for row in Record.objects.filter(
        slum_id__in=list(picture.slums), kind="subject", subject_type=DELIVERY_REGISTER, is_voided=False).values(
            "id", "slum_id", "household_number")}
    numbers = dict(Answer.objects.filter(record_id__in=list(records), question__name=facts.NUMBER).values_list("record_id", "value_text"))
    found = defaultdict(set)
    for row_id, row in records.items():
        found[number_key(numbers.get(row_id) or row["household_number"] or "")].add(row["slum_id"])
    return found


def billed_challans(picture):
    """{slum id: [challan]} as the bills have them, each with the houses billed on it."""
    found = {}
    for uuid, number, day, phase, slum_id, house in InvoiceHouse.objects.filter(
            is_active=True, slum_id__in=list(picture.slums)).exclude(line__challan_uuid="").exclude(line__challan_number="").values_list(
                "line__challan_uuid", "line__challan_number", "line__challan_date", "phase", "slum_id", "household_uuid"):
        paper = found.setdefault((slum_id, uuid), {"uuid": uuid, "number": number, "day": day, "phase": phase, "phase_text": "",
                                                   "slum_id": slum_id, "house_uuids": []})
        if house and house not in paper["house_uuids"]:
            paper["house_uuids"].append(house)
    by_slum = defaultdict(list)
    for (slum_id, uuid), paper in found.items():
        by_slum[slum_id].append(paper)
    return by_slum


def challans_of(picture, slum_id, billed):
    """The slum's challans in the register, and what bills have that the register no longer says: a challan that is gone, or a
    house taken off its challan."""
    register = picture.slum(slum_id)["challans"]
    named = {challan["uuid"]: set(challan["house_uuids"]) for challan in register}
    gone = [dict(paper, house_uuids=[uuid for uuid in paper["house_uuids"] if uuid not in named.get(paper["uuid"], ())])
            for paper in billed.get(slum_id, ())]
    return register + [paper for paper in gone if paper["house_uuids"]]


def papers(picture):
    """(challans of the slums that material left, {(number, phase): [challan]} of every slum with one of their numbers)."""
    if "papers" not in picture.cache:
        slums, billed, left = slums_by_number(picture), billed_challans(picture), left_houses(picture)
        for slum_id, listed in billed.items():
            for paper in listed:
                slums[number_key(paper["number"])].add(slum_id)
        giving = [challan for slum_id in left for challan in challans_of(picture, slum_id, billed)
                  if challan["phase"] and is_real_number(challan["number"]) and left[slum_id].intersection(challan["house_uuids"])]
        wanted, by_number = {number_key(challan["number"]) for challan in giving}, defaultdict(list)
        for slum_id in sorted({slum_id for number in wanted for slum_id in slums.get(number, ())}):
            for challan in challans_of(picture, slum_id, billed):
                by_number[(number_key(challan["number"]), challan["phase"])].append(challan)
        picture.cache["papers"] = giving, by_number
    return picture.cache["papers"]


def sides(picture, challan, vendor, uuids=None):
    """The houses of a challan this vendor is billed for."""
    group = picture.challan_group(challan, challan["slum_id"], uuids, vendor)
    return [Side(challan["slum_id"], entry["key"], entry, group) for entry in group["houses"].values()
            if checks.billable(entry, challan["phase"], vendor)]


def items(picture, vendor, side):
    """{material id: how many the house has of it, None for none} of what the vendor sells of the phase."""
    house, phase, found = side.entry["facts"], side.group["phase"], {}
    for material in picture.card(vendor):
        if material.phase != phase:
            continue
        if material.id in picture.counted:
            count = sum(part.counts.get(material.id) or 0 for part in house["parts"]) if house.get("parts") else house["counts"].get(material.id)
        else:
            count = None if house.get("delivery") else picture.kits.get((house["kit_type"], phase), {}).get(material.id)
        found[material.id] = count or None
    return found


def alike(picture, vendor, giver, other):
    mine = items(picture, vendor, giver)
    return extra.near(giver.group["challan"]["day"], other.group["challan"]["day"]) and mine == items(picture, vendor, other) \
        and any(count or material_id not in picture.counted for material_id, count in mine.items())


def all_pairs(picture, vendor):
    """Every giving house with every house of another slum on a challan of the same number, phase and vendor."""
    key = ("pairs", vendor.id)
    if key not in picture.cache:
        found, left = {}, left_houses(picture)
        giving, by_number = papers(picture)
        for challan in giving:
            others = [other for other in by_number[(number_key(challan["number"]), challan["phase"])] if other["slum_id"] != challan["slum_id"]]
            for giver in sides(picture, challan, vendor, left[challan["slum_id"]]) if others else ():
                went = giver.entry["facts"]["away"].get(challan["phase"])
                if not (went and went.outside) or giver.entry["facts"].get("delivery"):
                    continue
                for paper in others:
                    for other in sides(picture, paper, vendor):
                        code = "{}:{}:{}".format(CODE, "|".join(sorted((giver.key, other.key))), challan["phase"])
                        pair = Pair(code, challan["phase"], giver, other, alike(picture, vendor, giver, other))
                        if code not in found or pair.alike and not found[code].alike:
                            found[code] = pair
        picture.cache[key] = list(found.values())
    return picture.cache[key]


def begin(picture, reasons, groups):
    """What the page sent for the bill that is being worked out: its answers and its challans, in order."""
    picture.draft = {code: text for code, text in reasons.items() if is_answer(code)}, groups


class Pairs:
    """The questions of one vendor in the city, with what a person answered and which house a bill has, for one bill or none."""

    def __init__(self, picture, vendor, invoice, practice):
        self.picture, self.vendor, self.practice = picture, vendor, practice
        self.invoice = invoice if invoice is not None and invoice.pk else None
        self.kept = {code: text for code, text in (self.invoice.reasons or {}).items() if is_answer(code)} if self.invoice else {}
        typed, groups = picture.draft or (self.kept, [])
        self.places = {}
        for group in groups:
            for entry in group["houses"].values() if group["challan"] else ():
                if checks.billable(entry, group["phase"], vendor):
                    self.places.setdefault((entry["key"], group["phase"]), len(self.places))
        pairs = all_pairs(picture, vendor)
        self.elsewhere = self.on_other_bills() if pairs else {}
        self.pairs = [pair for pair in pairs if pair.alike or pair.code in self.elsewhere or pair.code in self.kept]
        self.by_house = defaultdict(list)
        for pair in self.pairs:
            for side in (pair.giver, pair.other):
                self.by_house[(side.key, pair.phase)].append(pair)
        self.stored = set(InvoiceHouse.objects.filter(line__invoice=self.invoice).values_list("slum_id", "household_uuid", "phase")) \
            if self.invoice and self.pairs else set()
        self.answers, self.bill_of = {}, {}
        self.read(typed)

    def on_other_bills(self):
        """{code: (answer, bill number)} of the vendor's other bills. A trial bill answers for itself only."""
        bills = Invoice.objects.filter(vendor=self.vendor, is_practice=False).exclude(status="cancelled").exclude(reasons={})
        if self.invoice:
            bills = bills.exclude(pk=self.invoice.pk)
        return {code: (answer_of(text), number) for number, reasons in bills.order_by("id").values_list("bill_number", "reasons")
                for code, text in (reasons or {}).items() if is_answer(code) and answer_of(text)}

    def read(self, typed):
        """The answer of each pair. A house has the same material as one other house at most: that settles its other pairs."""
        self.settled, taken = set(), set()
        for pair in sorted(self.pairs, key=lambda pair: (pair.code not in self.elsewhere, pair.code)):
            answer, bill = self.elsewhere.get(pair.code) or (answer_of(typed.get(pair.code)), "")
            keys = {(pair.giver.key, pair.phase), (pair.other.key, pair.phase)}
            if answer == SAME and not keys.intersection(taken):
                taken.update(keys)
            elif answer == SAME:
                answer = ""
            self.answers[pair.code], self.bill_of[pair.code] = answer, bill
        for pair in self.pairs:
            if not self.answers[pair.code] and taken.intersection({(pair.giver.key, pair.phase), (pair.other.key, pair.phase)}):
                self.settled.add(pair.code)

    def billed(self, side):
        """Where another bill has this house's material, or ""."""
        for material in self.picture.card(self.vendor):
            if material.phase == side.group["phase"]:
                hold = self.picture.held_here(side.group, side.entry, material, self.invoice, self.practice, {side.slum_id})
                if hold is not None and hold.state == HELD:
                    return hold.text
        return ""

    def is_stored(self, side):
        return (side.slum_id, side.entry["uuid"], side.group["phase"]) in self.stored

    def before(self, one, other):
        """Whether this bill has the first house, and has it rather than the second: the one saved on it already, else by order."""
        places = [self.places.get((side.key, side.group["phase"]), 0 if self.picture.draft is None and self.is_stored(side) else None)
                  for side in (one, other)]
        if None in places:
            return places[0] is not None and (self.is_stored(one) or not self.is_stored(other))
        return (not self.is_stored(one), places[0]) < (not self.is_stored(other), places[1])

    def decide(self, pair, key):
        """HELD: the other house is billed for the same material; PAIR: nobody answered yet; else None."""
        mine, other = (pair.giver, pair.other) if pair.giver.key == key else (pair.other, pair.giver)
        answer = self.answers[pair.code]
        if answer == TWO or pair.code in self.settled:
            return None
        billed = self.billed(other)
        first = bool(billed) or self.before(other, mine)
        if answer == SAME:
            return Hold(HELD, "House {}: its {} material is the same as that of {}. {} (answered on {})".format(
                mine.entry["number"], PHASE_NAMES[pair.phase], self.name(other), billed or "That house is on this bill",
                self.answered_on(pair)), "") if first else None
        if self.is_stored(mine) and not first:
            return None
        return Hold(PAIR, self.question(pair), "")

    def answered_on(self, pair):
        return "bill {}".format(self.bill_of[pair.code]) if self.bill_of[pair.code] else "this bill"

    def name(self, side):
        return "house {} ({})".format(side.entry["number"], self.picture.slums[side.slum_id])

    def question(self, pair):
        giver, other = pair.giver, pair.other
        found = "House {} and {} can be one delivery: the {} material of house {} went outside its slum, and both are on challan {} of {} with the " \
                "same counts. Is it the same material?".format(
                    self.name(giver)[len("house "):], self.name(other), PHASE_NAMES[pair.phase], giver.entry["number"], giver.group["challan"]["number"],
                    extra.day_text(giver.group["challan"]["day"]))
        billed = [text for text in (self.billed(giver), self.billed(other)) if text]
        if billed:
            return "{} {}. An answer is kept with a saved bill: if this bill has nothing else, answer on that one.".format(found, ". ".join(billed))
        return found

    def of(self, key, phase):
        return self.by_house.get((key, phase), ())

    def text(self, pair, answer):
        """What the bill keeps: the answer, and about which two houses."""
        return "{}: {} and {}, {}, challan {}".format(answer, self.name(pair.giver), self.name(pair.other), PHASE_NAMES[pair.phase],
                                                      pair.giver.group["challan"]["number"])

    def remarks(self):
        """([the questions of this bill's houses, and the answers it keeps], {code: the answer to keep})."""
        found, keep = [], {}
        for pair in self.pairs:
            here = [side for side in (pair.giver, pair.other) if (side.key, pair.phase) in self.places]
            if pair.code in self.settled or not (here or pair.code in self.kept):
                continue
            answer = self.answers[pair.code]
            if self.bill_of[pair.code]:
                found.append(checks.remark(CODE, "{}. Answered on bill {}: change it there".format(
                    self.text(pair, answer), self.bill_of[pair.code]), checks.REMARK))
                continue
            if answer:
                keep[pair.code] = self.text(pair, answer)
            holds = [(side, self.decide(pair, side.key)) for side in here]
            dropped = self.invoice is not None and self.invoice.status != "draft" and any(
                self.is_stored(side) and hold is not None and hold.state == PAIR for side, hold in holds)
            waits = [side.entry["number"] for side, hold in holds if hold is not None and hold.state == PAIR]
            text = self.question(pair) + (" Until then {} {} not on this bill.".format(
                checks.houses_text(waits), "is" if len(waits) == 1 else "are") if waits else "")
            found.append(checks.remark(pair.code, text, checks.REASON if dropped else checks.QUESTION, choices=[SAME, TWO], answer=answer))
        return found, keep


def pairs_of(picture, vendor, invoice, practice):
    key = ("asked", vendor.id, invoice.pk if invoice is not None else None, practice)
    if key not in picture.cache:
        picture.cache[key] = Pairs(picture, vendor, invoice, practice)
    return picture.cache[key]


def hold(picture, group, entry, vendor, invoice, practice):
    """What the answer, or the question nobody answered yet, does to a house of a challan; None for every ordinary house."""
    if not group["challan"] or not left_houses(picture):
        return None
    pairs, found = pairs_of(picture, vendor, invoice, practice), None
    for pair in pairs.of(entry["key"], group["phase"]):
        one = pairs.decide(pair, entry["key"])
        if one is not None and one.state == HELD:
            return one
        found = found or one
    return found


def remarks(picture, vendor, invoice, practice):
    return pairs_of(picture, vendor, invoice, practice).remarks() if left_houses(picture) else ([], {})
