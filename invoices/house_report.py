"""The Accounts reports house by house, over old bills (copied) and the new form's bills: the rows of a choice of filters,
their sums, and the pivot. Money is worked in whole paise; the rows of a bill add up to the total on the bill."""

from collections import OrderedDict, defaultdict, namedtuple
from decimal import Decimal

from django.db.models import Q

from invoices import marks, money
from invoices.access import as_id
from invoices.bills import SMALL_ROUND_OFF
from invoices.billed import OLD_PHASE_CODES, material_name
from invoices.dashboard import COUNTED, billed_vendors, of_city
from invoices.models import PHASE_NAMES, Invoice, InvoiceHouse, InvoiceLine, Material, house_key
from master.models import Slum
from mastersheet.models import UNITS, InvoiceItems, ToiletConstruction, household_list
from mastersheet.sheet.legacy import normalize_household_number
from monitoring import cycles
from sponsor.models import SponsorProjectDetails
from utils import day_range

SBM_PROJECT = 1
NO_FUNDER_SLUM, NO_FUNDER = "No Funder For This Slum", "Funder Not Assign"
NOT_SPLIT = "(not split to houses)"
FROM = (("copied", "Old screen"), ("page", "New form, without trial"), ("new", "New form, with trial"), ("trial", "Trial only"))
PAYMENT = (("paid", "Paid"), ("unpaid", "Not paid"))
CHUNK = 200
OLD_HEADER = ["Date", "Invoice No", "Name of Vendor", "Donar Name", "Sponsor Project", "City", "Slum", "House No", "Phase I",
              "Phase II", "Phase III", "Type of Material", "Quantity", "Rate", "Gross Amount", "Tax Rate", "Tax Amount",
              "Transport Charges", "Unloading Charges", "Amount", "Toilet Record In MasterSheet"]
HEADER = OLD_HEADER + ["Unit", "Round-off", "Amount With Round-off", "Challan No", "Extra Delivery", "Status", "From", "Trial",
                       "Paper Bill Collected", "Collected On", "Payment", "Payment Date", "Notes"]
OLD_PHASE_NAMES = {"1": "Phase - I", "2": "Phase - II", "3": "Phase - III"}

Row = namedtuple("Row", "bill slum_id slum house key phase material quantity rate gst_percent gross tax transport loading "
                        "amount round_off total donor project challan extra toilet notes unit")


def this_year(today):
    """The default choice: the financial year of today."""
    return day_range.YEAR + day_range.year_name(day_range.year_start(today).year)


def read(params, city, default=""):
    """The filters of the reports as the page sends them; what cannot be read filters nothing."""
    source, paid = params.get("source", ""), params.get("paid", "")
    donor, text = ((params.get(key) or "").replace("\0", "").strip() for key in ("donor", "q"))
    return {"city": city, "dates": day_range.read(params, default), "slum": as_id(params.get("slum")),
            "vendor": as_id(params.get("vendor")), "material": as_id(params.get("material")),
            "donor": donor[:512], "paid": paid if paid in dict(PAYMENT) else "",
            "source": source if source in dict(FROM) else "", "q": text[:100]}


def query(asked):
    """The filters as address parts, to keep them in links."""
    found = {key: str(asked[key]) for key in ("slum", "vendor", "material", "donor", "paid", "source", "q") if asked[key]}
    return dict({"city": str(asked["city"].id), "cycle": ""}, **dict(found, **day_range.query(asked["dates"])))


def bills_of(asked, every=False):
    """The bills with a line in these filters. Entered and paid bills only, trial ones when asked for; `every` is for the
    audit: drafts, trial and cancelled bills too."""
    bills = of_city(asked["city"])
    if not every:
        bills = bills.filter(status__in=COUNTED)
    source = asked["source"]
    if source == "trial":
        bills = bills.filter(is_practice=True)
    elif source == "new":
        bills = bills.filter(source="page")
    elif not every or source:
        bills = bills.filter(is_practice=False)
    if source in ("copied", "page"):
        bills = bills.filter(source=source)
    bills = day_range.narrow(bills, "bill_date", asked["dates"])
    if asked["vendor"]:
        bills = bills.filter(vendor_id=asked["vendor"])
    if asked["paid"]:
        bills = bills.filter(status="paid") if asked["paid"] == "paid" else bills.exclude(status="paid")
    lines = {key + "_id": asked[key] for key in ("slum", "material") if asked[key]}
    if lines:
        bills = bills.filter(pk__in=InvoiceLine.objects.filter(**lines).values("invoice"))
    if asked["q"]:
        bills = bills.filter(
            Q(bill_number__icontains=asked["q"])
            | Q(pk__in=InvoiceLine.objects.filter(challan_number__iexact=asked["q"]).values("invoice"))
            | Q(pk__in=InvoiceHouse.objects.filter(household_key=house_key(asked["q"])).values("line__invoice")))
    return bills


def whole_bills(asked, every=False):
    """The same bills for the files that list whole bills; a donor is known only house by house."""
    bills = bills_of(asked, every)
    if asked["donor"]:
        ids = {row.bill.pk for row in rows(asked, bills)}
        bills = Invoice.objects.filter(pk__in=ids)
    return bills.select_related("vendor")


class Funders:
    """The funder of each house of some slums, by their sponsor projects."""

    def __init__(self, slums):
        self.funders = defaultdict(dict)
        for slum_id, name, codes in SponsorProjectDetails.objects.filter(slum__in=slums).exclude(
                sponsor_project=SBM_PROJECT).order_by("id").values_list("slum_id", "sponsor_project__name", "household_code"):
            for code in household_list(codes):
                self.funders[slum_id].setdefault(normalize_household_number(code), name)
            self.funders[slum_id]

    def funder(self, slum_id, number):
        if slum_id not in self.funders:
            return NO_FUNDER_SLUM
        return self.funders[slum_id].get(normalize_household_number(number), NO_FUNDER)

    def donor(self, source, slum_id, number, project, sponsor, avni_name):
        """The donor of a house on a bill: the one it was billed to on the new form, else the funder of the house."""
        billed = (project or sponsor or avni_name) if source == "page" else ""
        return billed or self.funder(slum_id, number)


class Names(Funders):
    """What the rows name: slums of the city, materials, the funder of each house, houses with a toilet record."""

    def __init__(self, city):
        slums = Slum.objects.filter(electoral_ward__administrative_ward__city=city)
        super().__init__(slums)
        self.slums = dict(slums.values_list("id", "name"))
        self.materials = {material.pk: material_name(material) for material in Material.objects.select_related("old_material")}
        self.toilets = {(slum_id, normalize_household_number(number)) for slum_id, number in ToiletConstruction.objects.filter(
            slum__in=slums).exclude(agreement_cancelled=True).exclude(
                phase_one_material_date=None, phase_two_material_date=None, phase_three_material_date=None).values_list(
                    "slum_id", "household_number")}


def paise(amount):
    return int((amount or 0) * 100)


def equal_parts(total, count):
    """Whole parts that add up to the total, the bigger ones first."""
    base, left = divmod(total, count)
    return [base + 1 if index < left else base for index in range(count)]


def rupee_parts(total, count):
    """A charge over the rows as the old report shared it, in whole rupees; paise of the charge go to the first row."""
    parts = [part * 100 for part in equal_parts(total // 100, count)]
    parts[0] += total % 100
    return parts


def weighed(total, weights):
    """Paise by weight, adding up to the total."""
    if not sum(weights):
        return equal_parts(total, len(weights))
    return [paise(part) for part in money.split(Decimal(total) / 100, dict(enumerate(weights))).values()]


def by_quantity(total, houses):
    """A line's paise over its house rows by quantity; equal quantities give the odd paise in house order."""
    if len({house["quantity"] for house in houses}) > 1:
        return weighed(total, [house["quantity"] for house in houses])
    found = [0] * len(houses)
    order = sorted(range(len(houses)), key=lambda index: money.house_order(houses[index]["household_number"]))
    for index, part in zip(order, equal_parts(total, len(houses))):
        found[index] = part
    return found


def shares(line, houses):
    """The stored share of each house row; worked out again when a house stands twice on the line, so the line adds up."""
    stored = [paise(house["share"]) for house in houses]
    return stored if sum(stored) == paise(line["line_total"]) else by_quantity(paise(line["line_total"]), houses)


def bill_units(bill, lines, houses):
    """[(line, house, gross, share, transport, loading, round-off)] of a bill, in paise. A line without readable houses,
    and a bill without lines, is one unit, so that nothing of the bill is lost."""
    units = []
    for line in lines:
        own = houses.get(line["id"])
        if own:
            units += zip([line] * len(own), own, by_quantity(paise(line["taxable"]), own), shares(line, own))
        else:
            units.append((line, None, paise(line["taxable"]), paise(line["line_total"])))
    units = units or [(None, None, 0, 0)]
    transport, loading = paise(bill.transport), paise(bill.loading)
    total = paise(bill.bill_total if bill.bill_total is not None else bill.system_total)
    left = total - transport - loading - sum(unit[3] for unit in units)
    small = abs(left) <= SMALL_ROUND_OFF * 100
    left = equal_parts(left, len(units)) if small else weighed(left, [unit[3] for unit in units])
    return [unit + parts for unit, parts in zip(units, zip(rupee_parts(transport, len(units)), rupee_parts(loading, len(units)), left))]


def notes_of(ids):
    """{bill id: its notes in one cell, the newest first}."""
    return {pk: marks.notes_text(events) for pk, events in marks.notes_of(ids).items()}


def extras_of(ids):
    """The house rows of the new form's bills that are for an extra delivery."""
    return {pk for pk, saved in InvoiceHouse.objects.filter(line__invoice__in=ids, line__invoice__source="page").values_list(
        "id", "verified_at_save") if (saved or {}).get("extra")}


def units_of(ids):
    """{line id: its unit} of some bills: an old bill's as typed in the old screen, else the material's."""
    typed, found = defaultdict(list), {}
    for old_id, old_material, slum_id, unit in InvoiceItems.objects.filter(invoice__in=Invoice.objects.filter(
            pk__in=ids, source="copied").exclude(old_invoice=None).values("old_invoice")).order_by("id").values_list(
            "invoice_id", "material_type_id", "slum_id", "unit"):
        typed[old_id, old_material, slum_id].append(unit)
    for pk, old_id, old_material, slum_id, unit in InvoiceLine.objects.filter(invoice__in=ids).order_by("id").values_list(
            "id", "invoice__old_invoice_id", "material__old_material_id", "slum_id", "material__unit"):
        own = typed.get((old_id, old_material, slum_id))
        found[pk] = dict(UNITS).get(own.pop(0) if own else unit, "")
    return found


def also_in(ids, city):
    """{bill id: the other cities with a line on it}; such a bill is in full in the files of each of them."""
    found = defaultdict(set)
    for pk, name in InvoiceLine.objects.filter(invoice__in=ids).exclude(
            slum__electoral_ward__administrative_ward__city=city).order_by().values_list(
            "invoice_id", "slum__electoral_ward__administrative_ward__city__name__city_name").distinct():
        found[pk].add(name)
    return {pk: ", ".join(sorted(names)) for pk, names in found.items()}


LINE_FIELDS = ("id", "invoice_id", "slum_id", "material_id", "phase", "challan_number", "rate", "gst_percent", "quantity",
               "taxable", "line_total")
HOUSE_FIELDS = ("id", "line_id", "household_number", "household_key", "quantity", "share", "sponsor__organization_name",
                "sponsor_project__name", "avni_sponsor_name")


def chunk_rows(ids, names, asked):
    bills = Invoice.objects.select_related("vendor", "old_sponsor_project").in_bulk(ids)
    notes, extras, units = notes_of(ids), extras_of(ids), units_of(ids)
    lines, houses = defaultdict(list), defaultdict(list)
    for line in InvoiceLine.objects.filter(invoice__in=ids).order_by("id").values(*LINE_FIELDS):
        lines[line["invoice_id"]].append(line)
    for house in InvoiceHouse.objects.filter(line__invoice__in=ids).order_by("id").values(*HOUSE_FIELDS):
        houses[house["line_id"]].append(house)
    wanted_house, wanted_text = house_key(asked["q"]), asked["q"].lower()
    for pk in ids:
        bill = bills.get(pk)
        if bill is None:
            continue
        whole = not wanted_text or wanted_text in bill.bill_number.lower()
        for line, house, gross, share, transport, loading, left in bill_units(bill, lines[pk], houses):
            slum_id, challan = (line["slum_id"], line["challan_number"]) if line else (None, "")
            if slum_id not in names.slums and (line or asked["slum"]) or asked["slum"] and slum_id != asked["slum"]:
                continue
            if asked["material"] and (not line or line["material_id"] != asked["material"]):
                continue
            number, key = (house["household_number"], house["household_key"]) if house else (NOT_SPLIT, "")
            if not whole and wanted_text != challan.lower() and wanted_house != key:
                continue
            project = bill.old_sponsor_project.name if bill.old_sponsor_project else ""
            if house and bill.source == "page":
                project = house["sponsor_project__name"] or ""
            donor = names.donor(bill.source, slum_id, number, project, house["sponsor__organization_name"],
                                house["avni_sponsor_name"]) if house else ""
            if asked["donor"] and donor != asked["donor"]:
                continue
            yield Row(
                bill, slum_id, names.slums.get(slum_id, ""), int(number) if number.isdecimal() else number, key,
                line["phase"] if line else "", names.materials.get(line["material_id"], "") if line else "",
                house["quantity"] if house else line["quantity"] if line else 0, line["rate"] if line else 0,
                line["gst_percent"] if line else 0, gross, share - gross, transport, loading, share + transport + loading,
                left, share + transport + loading + left, donor, project, challan, bool(house) and house["id"] in extras,
                bool(house) and (slum_id, normalize_household_number(number)) in names.toilets, notes.get(pk, ""),
                units.get(line["id"], "") if line else "")


def rows(asked, bills=None):
    """The report's rows, read a few bills at a time; oldest bill first."""
    bills = bills_of(asked) if bills is None else bills
    ids = [pk for pk, day in bills.order_by("bill_date", "id").values_list("id", "bill_date")]
    names = Names(asked["city"]) if ids else None
    for start in range(0, len(ids), CHUNK):
        yield from chunk_rows(ids[start:start + CHUNK], names, asked)


def rupees(amount):
    return amount / 100


def as_rupees(amount):
    """Paise as an exact rupee amount, for the page."""
    return Decimal(amount) / 100


def source_name(bill):
    return "Old screen" if bill.source == "copied" else "New form"


def collected(bill):
    """(Yes or No, the day it was marked)."""
    return ("Yes", cycles.ist_day(bill.collected_on)) if bill.collected_on else ("No", None)


def payment(bill):
    """Paid or Not paid, the words of the bill's badge."""
    return marks.PAYMENT_WORDS.get(bill.status, "")


def cells(row, city):
    """A row as the file and the preview show it, in the order of HEADER."""
    bill, phase = row.bill, OLD_PHASE_CODES.get(row.phase, "")
    return [bill.bill_date, bill.bill_number, bill.vendor.name, row.donor, row.project, city, row.slum, row.house] + [
        OLD_PHASE_NAMES[code] if phase == code else "" for code in ("1", "2", "3")] + [
        row.material, row.quantity, row.rate, rupees(row.gross), row.gst_percent, rupees(row.tax), rupees(row.transport),
        rupees(row.loading), rupees(row.amount), "Toilet Record Found" if row.toilet else "Toilet Record Not Found",
        row.unit, rupees(row.round_off), rupees(row.total), row.challan, "Yes" if row.extra else "", bill.get_status_display(),
        source_name(bill), "Trial" if bill.is_practice else ""] + list(collected(bill)) + [payment(bill), bill.payment_date, row.notes]


MONEY = ("gross", "tax", "transport", "loading", "amount", "round_off", "total")
FROM_GROSS, TO_TOTAL = Row._fields.index("gross"), Row._fields.index("total") + 1       # they stand together in a row
SUM_HEADER = ["Bills", "Houses", "Rows", "Quantity", "Gross Amount", "Tax Amount", "Transport Charges", "Unloading Charges",
              "Amount", "Round-off", "Amount With Round-off", "Paid", "Not Paid"]


class Sums:
    """Bills, houses and money of some rows."""

    def __init__(self):
        self.bills, self.houses, self.rows, self.quantity, self.paid = set(), set(), 0, Decimal(0), 0
        self.sums = [0] * len(MONEY)

    def add(self, row):
        self.bills.add(row.bill.pk)
        if row.key:
            self.houses.add((row.slum_id, row.key))
        self.rows += 1
        self.quantity += row.quantity
        self.sums = [total + part for total, part in zip(self.sums, row[FROM_GROSS:TO_TOTAL])]
        if row.bill.status == "paid":
            self.paid += row.total

    @property
    def money(self):
        return dict(zip(MONEY, self.sums))

    def cells(self):
        return [len(self.bills), len(self.houses), self.rows, self.quantity] + [rupees(amount) for amount in self.sums] + [
            rupees(self.paid), rupees(self.sums[-1] - self.paid)]


def month_of(row):
    return row.bill.bill_date.strftime("%Y-%m"), row.bill.bill_date.strftime("%b %Y")


def cycle_of(row):
    cycle = cycles.cycle_of(row.bill.bill_date)
    return cycle.start.isoformat(), cycles.label(cycle)


def year_of(row):
    name = day_range.year_name(day_range.year_start(row.bill.bill_date).year)
    return name, name


def day_of(row):
    return row.bill.bill_date.isoformat(), row.bill.bill_date.strftime("%d-%b-%Y")


def house_of(row):
    return (row.slum.lower(), row.slum_id or 0) + money.house_order(row.house), "{}, {}".format(row.slum, row.house)


def bill_of(row):
    return (row.bill.bill_number.lower(), row.bill.pk), "{}, {}".format(row.bill.bill_number, row.bill.vendor.name)


def number_of(field):
    """Groups of a number on the line, the smallest first."""
    return lambda row: (getattr(row, field), money.plain(Decimal(getattr(row, field))))


def by_name(name_of):
    """Text groups, in alphabetical order."""
    return lambda row: (name_of(row).lower(), name_of(row))


FIELDS = OrderedDict((
    ("vendor", ("Vendor", by_name(lambda row: row.bill.vendor.name))),
    ("slum", ("Slum", by_name(lambda row: row.slum))),
    ("material", ("Material", by_name(lambda row: row.material))),
    ("donor", ("Donor / Sponsor", by_name(lambda row: row.donor))),
    ("project", ("Sponsor project", by_name(lambda row: row.project or "(none on the bill)"))),
    ("phase", ("Phase", lambda row: (row.phase, PHASE_NAMES.get(row.phase, "")))),
    ("month", ("Month", month_of)),
    ("cycle", ("Billing cycle", cycle_of)),
    ("year", ("Financial year", year_of)),
    ("status", ("Status", by_name(lambda row: row.bill.get_status_display()))),
    ("source", ("From", by_name(lambda row: source_name(row.bill)))),
    ("gst", ("Tax rate", number_of("gst_percent"))),
    ("toilet", ("Toilet record in Mastersheet", by_name(lambda row: "Found" if row.toilet else "Not found"))),
    ("paper", ("Paper bill collected", by_name(lambda row: collected(row.bill)[0]))),
    ("day", ("Bill date", day_of)),
    ("bill", ("Bill no.", bill_of)),
    ("house", ("House", house_of)),
    ("rate", ("Rate", number_of("rate"))),
))
LONG = ("day", "bill", "house", "rate")     # only down the side: a sheet has no room for so many columns
VALUES = OrderedDict((
    ("total", "Amount with round-off"), ("amount", "Amount"), ("gross", "Gross amount"), ("tax", "Tax amount"),
    ("transport", "Transport charges"), ("loading", "Unloading charges"), ("quantity", "Quantity"), ("houses", "Houses"),
    ("bills", "Bills"), ("rows", "Rows"),
))
PIVOT = {"rows": "vendor", "cols": "month", "value": "total"}


def pivot_choice(params):
    """What to put in rows and columns, and what to add up; vendor by month when nothing is chosen."""
    found = {key: params.get(key, "") for key in PIVOT}
    return {"rows": found["rows"] if found["rows"] in FIELDS else PIVOT["rows"],
            "cols": found["cols"] if found["cols"] in FIELDS and found["cols"] not in LONG or "cols" in params and not found["cols"] else PIVOT["cols"],
            "value": found["value"] if found["value"] in VALUES else PIVOT["value"]}


class Table:
    """One sheet of sums: a field down the side."""

    def __init__(self, field):
        self.name, self.key = FIELDS[field]
        self.field = field
        self.found, self.all = defaultdict(Sums), Sums()

    def add(self, row):
        self.found[self.key(row)].add(row)
        self.all.add(row)

    def sheet(self):
        header = [self.name] + SUM_HEADER
        body = [[key[1]] + self.found[key].cells() for key in sorted(self.found)] + [["Total"] + self.all.cells()]
        place = header.index("Quantity")
        if self.field == "material":
            body[-1][place] = None        # pieces of different materials are not added up
            return header, body
        return header[:place] + header[place + 1:], [row[:place] + row[place + 1:] for row in body]


class Cross:
    """One sheet with a field down the side and another across; houses and bills are counted once in every total."""

    def __init__(self, down, across, value):
        self.name, self.down = FIELDS[down]
        self.across = FIELDS[across][1] if across else lambda row: ("", VALUES[value])
        self.single, self.value = not across, value
        start = set if value in ("houses", "bills") else int
        self.found, self.by_row, self.by_col, self.all = defaultdict(start), defaultdict(start), defaultdict(start), start()

    def add(self, row):
        down, across = self.down(row), self.across(row)
        if self.value in ("houses", "bills"):
            item = {row.bill.pk} if self.value == "bills" else {(row.slum_id, row.key)} if row.key else set()
            self.found[down, across] |= item
            self.by_row[down] |= item
            self.by_col[across] |= item
            self.all |= item
            return
        item = 1 if self.value == "rows" else getattr(row, self.value)
        self.found[down, across] += item
        self.by_row[down] += item
        self.by_col[across] += item
        self.all += item

    def shown(self, item):
        return len(item) if isinstance(item, set) else item if self.value in ("quantity", "rows") else rupees(item)

    def sheet(self, most_down=None, most_across=None):
        """The header and the rows, the totals of everything last; the page asks for the first rows and columns only."""
        across = sorted(self.by_col)[:most_across]
        last = [] if self.single else ["Total"]
        body = [[down[1]] + [self.shown(self.found[down, one]) if (down, one) in self.found else None for one in across]
                + [self.shown(self.by_row[down])] * len(last) for down in sorted(self.by_row)[:most_down]]
        total = ["Total"] + [self.shown(self.by_col[one]) for one in across] + [self.shown(self.all)] * len(last)
        return [self.name] + [one[1] for one in across] + last, body + [total]

    def text(self, value):
        """A cell for the page."""
        if value is None or isinstance(value, str):
            return value or ""
        return money.rupees(value) if self.value not in ("quantity", "houses", "bills", "rows") else cell_text(value)[0]

    def on_page(self, most_down=30, most_across=12):
        """The first rows and columns with the totals of everything, and how many there are in the file."""
        header, body = self.sheet(most_down, most_across)
        return {"header": header, "rows": [[self.text(value) for value in row] for row in body], "down": len(self.by_row),
                "across": len(self.by_col), "cut": len(self.by_row) > most_down or len(self.by_col) > most_across,
                "most_down": min(most_down, len(self.by_row)), "most_across": min(most_across, len(self.by_col))}


class Houses:
    """One row per house: what each phase cost and the bills it is on."""

    HEADER = ["Slum", "House", "Donor", "Phase I", "Phase II", "Phase III", "Not by phase", "Amount With Round-off", "Bills",
              "Bill numbers"]

    def __init__(self):
        self.found = OrderedDict()

    def add(self, row):
        key = (row.slum, money.house_order(row.house), row.slum_id, str(row.house))
        house = self.found.setdefault(key, {"house": row.house, "donors": OrderedDict(), "bills": OrderedDict(),
                                            "phases": defaultdict(int)})
        house["donors"][row.donor] = house["bills"][row.bill.bill_number, row.bill.vendor_id] = True
        house["phases"][OLD_PHASE_CODES.get(row.phase, "")] += row.total

    def sheet(self):
        return self.HEADER, [
            [key[0], house["house"], "; ".join(name for name in house["donors"] if name)]
            + [rupees(house["phases"][code]) for code in ("1", "2", "3", "")]
            + [rupees(sum(house["phases"].values())), len(house["bills"]), ", ".join(number for number, vendor in house["bills"])]
            for key, house in sorted(self.found.items())]


class GivenAndBilled:
    """Per slum and phase: houses given the material in these dates (toilet data) and houses on the bills of the report."""

    DATES = (("1", "phase_one_material_date"), ("2", "phase_two_material_date"), ("3", "phase_three_material_date"))

    def __init__(self, asked, wards=False):
        self.asked, self.wards, self.billed = asked, wards, defaultdict(set)

    def add(self, row):
        if row.key:
            self.billed[row.slum_id, OLD_PHASE_CODES.get(row.phase, "")].add(row.key)

    def sheet(self):
        asked, given, body = self.asked, defaultdict(int), []
        slums = Slum.objects.filter(electoral_ward__administrative_ward__city=asked["city"])
        if asked["slum"]:
            slums = slums.filter(pk=asked["slum"])
        for code, field in self.DATES:
            houses = ToiletConstruction.objects.filter(slum__in=slums).exclude(agreement_cancelled=True).exclude(**{field: None})
            for slum_id in day_range.narrow(houses, field, asked["dates"]).values_list("slum_id", flat=True):
                given[slum_id, code] += 1
        for slum_id, slum, ward, admin in slums.order_by("name").values_list(
                "id", "name", "electoral_ward__name", "electoral_ward__administrative_ward__name"):
            counts = [count for code, field in self.DATES for count in (given[slum_id, code], len(self.billed[slum_id, code]))]
            if any(counts):
                body.append([admin, ward, slum] + counts)
        total = ["Total", "", ""] + [sum(row[index] for row in body) for index in range(3, 9)]
        names = ["Administrative ward", "Electoral ward", "Slum"]
        if self.wards:
            found = defaultdict(lambda: [0] * 6)
            for row in body:
                found[row[0], row[1]] = [count + more for count, more in zip(found[row[0], row[1]], row[3:])]
            names, body, total = names[:2], [list(ward) + counts for ward, counts in sorted(found.items())], total[:2] + total[3:]
        return names + [
            "Phase {} {}".format(name, what) for name in ("I", "II", "III") for what in ("given", "billed")], body + [total]


def words(asked):
    """The chosen filters in words, for the page and the file."""
    found = [("City", str(asked["city"])), ("Bill date", asked["dates"]["dates"] or "every date")]
    slums = Slum.objects.filter(electoral_ward__administrative_ward__city=asked["city"])
    for key, label, rows in (("slum", "Slum", slums), ("vendor", "Vendor", billed_vendors(asked["city"]))):
        if asked[key]:
            found.append((label, rows.filter(pk=asked[key]).values_list("name", flat=True).first() or "not found"))
    if asked["material"]:
        material = Material.objects.filter(pk=asked["material"]).select_related("old_material").first()
        found.append(("Material", material_name(material) if material else "not found"))
    found += [(label, asked[key]) for key, label in (("donor", "Donor"), ("q", "Search")) if asked[key]]
    found += [("Payment", dict(PAYMENT)[asked["paid"]])] if asked["paid"] else []
    return found + [("From", dict(FROM).get(asked["source"]) or "Old screen and new form, trial bills left out")]


NOTES = (
    "One row per house, material and delivery. Amount is the house's part of the bill's line with GST, plus its part of "
    "transport and unloading.",
    "Transport and unloading are shared equally over all rows of a bill in whole rupees. With one slum chosen, only that slum's "
    "part is here; the old report put the bill's whole transport and unloading in the file of each slum.",
    "A house can cost a little more or less here than in Cost per house and sponsor, where transport, unloading and round-off are "
    "shared over the houses of a bill and not over its rows. The totals are the same.",
    "Round-off is the bill's total less its lines, transport and unloading. Amount With Round-off adds up to the total on the bill.",
    "Drafts and cancelled bills are never counted. Trial bills are counted only when they are asked for.",
)


def totals_sheet(asked, sums, now):
    """The first sheet of a file: the filters, and whether the rows add up to the bills."""
    on_bills = sum((bill if bill is not None else system for bill, system in Invoice.objects.filter(
        pk__in=sums.bills).values_list("bill_total", "system_total")), Decimal(0))
    shown = Decimal(sums.money["total"]) / 100
    body = [[label, value] for label, value in words(asked)] + [["Downloaded on", now], ["", None]]
    body += [["Rows", sums.rows], ["Bills", len(sums.bills)], ["Houses", len(sums.houses)]]
    body += [[label, rupees(sums.money[name])] for label, name in zip(SUM_HEADER[4:11], MONEY)]
    body += [["Total on these bills", on_bills], ["Of it on rows these filters leave out", on_bills - shown], ["", None]]
    return ["About this file", ""], body + [["Note", note] for note in NOTES]


def choices(city):
    """What the page's selects offer: slums, vendors, materials and donors with something on a bill of the city."""
    lines = InvoiceLine.objects.filter(slum__electoral_ward__administrative_ward__city=city).order_by()
    materials = Material.objects.filter(pk__in=lines.values("material")).select_related("old_material")
    donors = set(SponsorProjectDetails.objects.filter(slum__electoral_ward__administrative_ward__city=city).exclude(
        sponsor_project=SBM_PROJECT).values_list("sponsor_project__name", flat=True))
    for project, sponsor, name in InvoiceHouse.objects.filter(
            line__in=lines.filter(invoice__source="page")).order_by().values_list(
            "sponsor_project__name", "sponsor__organization_name", "avni_sponsor_name").distinct():
        donors.add(project or sponsor or name)
    return {
        "slums": list(Slum.objects.filter(pk__in=lines.values("slum")).order_by("name").values_list("id", "name")),
        "vendors": list(billed_vendors(city).order_by("name").values_list("id", "name")),
        "materials": sorted(((item.pk, material_name(item)) for item in materials), key=lambda pair: pair[1].lower()),
        "donors": sorted((name for name in donors if name), key=str.lower) + [NO_FUNDER, NO_FUNDER_SLUM],
    }


def cell_text(value):
    """(text, whether it is a number) of a cell, for the page."""
    if hasattr(value, "strftime"):
        return value.strftime("%d-%b-%Y"), False
    if isinstance(value, float):
        return "{:.2f}".format(value), True
    return (money.plain(value), True) if isinstance(value, Decimal) else ("" if value is None else str(value), False)


def preview(asked, page, size, *tables):
    """(sums of every row, the rows of one page): what the file will hold, before it is downloaded. The tables are filled too."""
    sums, shown, first = Sums(), [], (page - 1) * size
    city = str(asked["city"])
    for row in rows(asked):
        if first <= sums.rows < first + size:
            shown.append([cell_text(value) for value in cells(row, city)])
        sums.add(row)
        for table in tables:
            table.add(row)
    return sums, shown
