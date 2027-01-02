"""A paid or cancelled bill as it was saved: read from its own rows only, in the shape bills.build and compose give, so that no
rate, kit, paper or AVNI entry changed later shows on it."""

import datetime

from invoices import bills, checks, money

REASON_NAMES = {"A19": "Vendor bill total differs from the system total", "A21": "Bill date before the challan date", "A37": "One delivery or two"}


def is_locked(invoice):
    return invoice is not None and invoice.status in ("paid", "cancelled")


def rows_of(invoice):
    return invoice.lines.select_related("material", "slum").prefetch_related("houses__sponsor", "houses__sponsor_project").order_by("id")


def group_key(line):
    return "challan:" + line.challan_uuid if line.challan_uuid else "{}:{}:{}".format(line.source, line.slum_id, line.phase)


def challan_of(line):
    return {"uuid": line.challan_uuid, "number": line.challan_number, "day": line.challan_date} if line.challan_uuid or line.challan_number else None


def house_of(row):
    kept = row.verified_at_save or {}
    extra = kept.get("extra")
    if extra:
        extra = dict(extra, day=datetime.date(*map(int, extra["day"].split("-"))) if extra.get("day") else None)
    missing = row.qty_source == "typed" and not row.change_reason and not row.quantity       # a draft saved without its count
    return {
        "uuid": row.household_uuid, "key": row.household_uuid, "number": row.household_number, "extra": extra, "part": kept.get("part") or [],
        "period": kept.get("period"), "quantity": None if missing else row.quantity, "qty_source": "" if missing else row.qty_source,
        "kit_type": row.kit_type, "shifted_from": row.shifted_from, "sponsor": row.sponsor, "avni_sponsor": row.avni_sponsor_name,
        "sponsor_projects": [row.sponsor_project] if row.sponsor_project else [], "sponsor_project": row.sponsor_project,
        "eligible": kept.get("eligible"), "missing_papers": [], "kit_quantity": row.kit_quantity, "change_reason": row.change_reason}


def remarks(invoice, lines):
    """The reasons written on the bill and the quantities changed on it, as notes."""
    found = [checks.remark("", "{}: {}".format(REASON_NAMES.get(code.split(":")[0], "Reason"), text), checks.REMARK)
             for code, text in sorted((invoice.reasons or {}).items()) if text]
    return found + bills.typed_remarks({}, [], lines)


def draft(invoice):
    lines = []
    for line in rows_of(invoice):
        key = group_key(line)
        lines.append({
            "key": "{}:{}".format(key, line.material_id), "group": {"key": key}, "material": line.material, "slum_id": line.slum_id,
            "phase": line.phase, "challan": challan_of(line), "rate": line.rate, "rate_source": line.rate_source,
            "gst_percent": line.gst_percent, "houses": [house_of(row) for row in line.houses.all()],
            "figures": money.Line(line.quantity, line.taxable, line.cgst, line.sgst, line.gst, line.line_total)})
    figures = money.Bill(*(getattr(invoice, name) for name in money.Bill._fields))
    return {"saved": True, "gst_mode": "added" if invoice.gst_total else "none", "vendor": invoice.vendor, "city": invoice.vendor.city, "lines": lines, "figures": figures,
            "remarks": remarks(invoice, lines), "practice": invoice.is_practice, "typed": invoice.typed_quantities or {}, "moved": []}


def groups(invoice):
    """The bill's challans with the houses they were billed for, as compose.ready gives them."""
    found = {}
    for line in rows_of(invoice):
        if not line.challan_uuid:
            continue
        group = found.setdefault(line.challan_uuid, {
            "key": group_key(line), "source": line.source, "phase": line.phase, "slum_id": line.slum_id, "slum": line.slum,
            "challan": challan_of(line), "problems": [], "state": "ready", "houses": {}})
        for row in line.houses.all():
            group["houses"].setdefault(row.household_uuid, {
                "uuid": row.household_uuid, "number": row.household_number, "problems": [],
                "facts": {"avni_sponsor": row.avni_sponsor_name, "toilet": {"dates": {}}}})
    for group in found.values():
        group["house_numbers"] = sorted({entry["number"] for entry in group["houses"].values()}, key=money.house_order)
        group["houses_to_bill"] = len(group["house_numbers"])
    return list(found.values())


def drift(draft, invoice):
    """The words for an entered bill that today's rates, counts or houses would give another total than it was saved with."""
    if invoice is None or invoice.status != "entered" or draft["figures"].system_total == invoice.system_total:
        return ""
    before = {(line.challan_uuid, line.slum_id, line.phase, line.material_id): line for line in invoice.lines.all()}
    now = {((line["challan"] or {}).get("uuid", ""), line["slum_id"], line["phase"], line["material"].id): line for line in draft["lines"]}
    both = [(before[key], now[key]) for key in before if key in now]
    what = [name for name, changed in (
        ("rates", any((old.rate, old.gst_percent) != (new["rate"], new["gst_percent"]) for old, new in both)),
        ("quantities", any(old.quantity != new["figures"].quantity for old, new in both)),
        ("items", set(before) != set(now))) if changed]
    if not what:
        return ""       # only what is being typed on the page
    return ("{} changed since this bill was saved: saved total {}, today's total {}. Saving it again uses today's. "
            "A payment date follows the saved total.").format(
                " and ".join(what).capitalize(), money.rupees(invoice.system_total), money.rupees(draft["figures"].system_total))
