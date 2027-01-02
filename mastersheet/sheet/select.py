"""Server-side filtering, searching, sorting and paging of the mastersheet grids, and the journey counts.

Rows are dicts holding only their filled values. Work done for one view of a slum (the journey counts of a
scope, the filtered and sorted order of a grid view) is remembered, so moving between pages only slices a list."""

import hashlib
import json
import re

from mastersheet.sheet.checks import NO_AGREEMENT
from mastersheet.sheet.legacy import normalize_household_number

TICKED = ("p1", "p2", "p3")
PHASES = ("p1", "p2", "st", "p3")
SCOPE_KEYS = ("from", "to", "houses")
VIEW_KEYS = SCOPE_KEYS + ("view", "legend", "search", "order", "dir", "filters", "monitor", "given_from", "given_to")
MONITOR_WANTED = ("open", "done")


def has(row, key):
    value = row.get(key)
    return value is not None and str(value).strip() != ""


def monitoring_due(row):
    return any(row.get(p + "_monitoring") == "Due" for p in TICKED)


def journey():
    """(key, name, previous stage, test) of the toilet journey. Monitored has no previous stage: its "still
    waiting" is the households with a compulsory monitoring visit due (see WAITING)."""
    return (
        ("agreement", "Agreement", None,
         lambda row: has(row, "agreement_date_str") and row.get("status") not in NO_AGREEMENT),
        ("p1", "Phase 1", "agreement", lambda row: has(row, "p1_delivered")),
        ("p2", "Phase 2", "p1", lambda row: has(row, "p2_delivered")),
        ("st", "Septic tank", None, lambda row: has(row, "st_delivered")),
        ("p3", "Phase 3 (door)", "p2", lambda row: has(row, "p3_delivered")),
        ("completed", "Completed", "p3", lambda row: row.get("status") == "Completed"),
        ("in_use", "In use", "completed", lambda row: row.get("in_use") == "Yes"),
        ("monitored", "Monitored", None, lambda row: any(row.get(p + "_monitoring") == "Done" for p in TICKED)),
    )


WAITING = {"monitored": monitoring_due}


FACTS = (
    ("households", "households registered", False, lambda row: not has(row, "no_rhs_flag")),
    ("due", "with monitoring due", True, monitoring_due),
    ("mhm", "with a member in the MHM programme", False, lambda row: has(row, "mhm_enrolled")),
    ("cup_back", "with a cup to take back", True, lambda row: has(row, "mhm_take_back")),
    ("mobilised", "attended a mobilisation activity", False, lambda row: has(row, "activities")),
    ("invoiced", "invoiced", False, lambda row: any(has(row, p + "_invoices") for p in PHASES)),
    ("unpaid", "with an unpaid invoice", True, lambda row: any(row.get(p + "_paid") == "Unpaid" for p in PHASES)),
    ("checks", "with a data check to look at", True, lambda row: bool(row.get("checks"))),
)


def view_test(chosen):
    """The test of one chosen view: `reached:p1`, `waiting:p1`, `fact:due` or `check:monitoring_due`."""
    kind, _, key = (chosen or "").partition(":")
    stages = {item[0]: item for item in journey()}
    if kind == "reached" and key in stages:
        return stages[key][3]
    if kind == "waiting" and key in WAITING:
        return WAITING[key]
    if kind == "waiting" and key in stages and stages[key][2]:
        before, test = stages[stages[key][2]][3], stages[key][3]
        return lambda row: before(row) and not test(row)
    if kind == "fact":
        for name, _, _, test in FACTS:
            if name == key:
                return test
    if kind == "check":
        return lambda row: key in (row.get("checks") or [])
    return None


def house_number_key(value):
    """Natural order for numbers like 12, 12A, 103."""
    text = str(value or "")
    digits = re.match(r"\d+", text)
    return (int(digits.group()) if digits else float("inf"), text)


def house_test(text):
    """Households asked for as '12, 15, 20-40'; None when the box is empty."""
    wanted, ranges = set(), []
    for token in re.split(r"[,\s]+", text or ""):
        if not token:
            continue
        span = re.match(r"^(\d+)-(\d+)$", token)
        if span:
            ranges.append((int(span.group(1)), int(span.group(2))))
        else:
            wanted.add(normalize_household_number(token).lower())
    if not wanted and not ranges:
        return None

    def test(number):
        number = normalize_household_number(str(number or "")) or ""
        if number.lower() in wanted:
            return True
        digits = re.match(r"\d+", number)
        return bool(digits) and any(low <= int(digits.group()) <= high for low, high in ranges)
    return test


def in_window(row, start, end):
    """Agreement date inside the chosen window; households without an agreement are left out once a window is set."""
    day = str(row.get("agreement_date_str") or "").strip()[:10]
    return bool(day) and (not start or day >= start) and (not end or day <= end)


def scope(rows, params):
    """Rows inside the agreement window (`from`, `to`) and the household numbers asked for (`houses`)."""
    start, end = params.get("from") or "", params.get("to") or ""
    if start or end:
        rows = [row for row in rows if in_window(row, start, end)]
    test = house_test(params.get("houses") or "")
    if test:
        rows = [row for row in rows if test(row.get("Household_number"))]
    return rows


def text_day(value):
    """A day the page sent (2026-10-31), or "" for anything else."""
    return value[:10] if isinstance(value, str) else ""


def given_in(row, phase, start, end):
    """The phase's material was given, inside the chosen days when there are any."""
    day = str(row.get(phase + "_delivered") or "")[:10]
    return bool(day) and (not start or day >= start) and (not end or day <= end)


def monitored_as(row, phase, wanted, start="", end=""):
    """`open`: given and no toilet monitoring visit has covered it yet; `done`: given and covered."""
    if not given_in(row, phase, start, end):
        return False
    status = row.get(phase + "_monitoring")
    return status == "Done" if wanted == "done" else status in ("Due", "Not required")


def monitor_choices(params):
    """[(phase, wanted)] ticked in the monitoring filter, from a list or 'p1:open,p2:done'."""
    asked = params.get("monitor") or []
    asked = asked.split(",") if isinstance(asked, str) else asked if isinstance(asked, (list, tuple)) else []
    found = []
    for entry in asked:
        phase, _, wanted = str(entry).partition(":")
        if phase in TICKED and wanted in MONITOR_WANTED:
            found.append((phase, wanted))
    return found


def monitor_counts(rows, params):
    """{phase: {open, done}} of the scoped rows, for the material given inside the chosen days."""
    start, end = text_day(params.get("given_from")), text_day(params.get("given_to"))
    return {phase: {wanted: sum(1 for row in rows if monitored_as(row, phase, wanted, start, end)) for wanted in MONITOR_WANTED}
            for phase in TICKED}


def narrowed(rows, params):
    """Scoped rows narrowed to the chosen view, to any ticked colour legend entry and to the monitoring filter
    (a household matches when any ticked phase and state does)."""
    rows = scope(rows, params)
    test = view_test(params.get("view"))
    if test:
        rows = [row for row in rows if test(row)]
    choices = monitor_choices(params)
    if choices:
        start, end = text_day(params.get("given_from")), text_day(params.get("given_to"))
        rows = [row for row in rows if any(monitored_as(row, phase, wanted, start, end) for phase, wanted in choices)]
    legend = params.get("legend") or []
    legend = legend.split(",") if isinstance(legend, str) else legend if isinstance(legend, (list, tuple)) else []
    legend = {str(key) for key in legend} - {""}
    if legend:
        rows = [row for row in rows if legend & set(row.get("checks") or [])]
    return rows


def summary(rows, checks):
    """Journey stages with their counts and waiting counts, the facts line and the data check counts."""
    tests = {key: test for key, _, _, test in journey()}
    stages = []
    for key, name, after, test in journey():
        reached = sum(1 for row in rows if test(row))
        if key in WAITING:
            waiting = sum(1 for row in rows if WAITING[key](row))
        else:
            waiting = sum(1 for row in rows if tests[after](row) and not test(row)) if after else 0
        stages.append({"key": key, "name": name, "count": reached, "waiting": waiting})
    flagged = {}
    delivered = monitored = 0
    for row in rows:
        for key in row.get("checks") or []:
            flagged[key] = flagged.get(key, 0) + 1
        for phase in TICKED:
            status = row.get(phase + "_monitoring")
            if status in ("Done", "Due"):
                delivered += 1
                monitored += status == "Done"
    return {
        "stages": stages,
        "facts": [{"key": key, "label": label, "due": due, "count": sum(1 for row in rows if test(row))}
                  for key, label, due, test in FACTS],
        "checks": [dict(check, count=flagged.get(check["key"], 0)) for check in checks],
        "phases_delivered": delivered,
        "phases_monitored": monitored,
        "monitored_share": round(100.0 * monitored / delivered) if delivered else None,
    }


def text_of(value):
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    return "" if value is None else str(value)


HOUSE_KEYS = ("Household_number", "house", "houses")
HOUSE_NUMBER = re.compile(r"^\d+\s*[a-z]?$", re.I)


def house_column(rows, key, text):
    """The rows whose house column has one of the whole numbers asked for ("43", "43, 60-65"): 43 is not 143 or 430."""
    test = house_test(text)
    return [row for row in rows if any(test(number.strip()) for number in text_of(row.get(key)).split(","))]


def searched(rows, needle, keys):
    """The rows the search box finds. A typed house number finds that house; only when no row has it are the digits looked
    for in the other columns (a mobile number, a bill number)."""
    houses = [key for key in keys if key in HOUSE_KEYS]
    if houses and HOUSE_NUMBER.match(needle):
        found = [row for row in rows if any(house_column([row], key, "".join(needle.split())) for key in houses)]
        if found:
            return found
        keys = [key for key in keys if key not in HOUSE_KEYS]
    return [row for row in rows if any(needle in text_of(row.get(key)).lower() for key in keys)]


def ordered(rows, params, keys):
    """Column filters, search and sort of a grid request, without paging.

    `params` is the compact request the page sends: `search`, `order` (a column key), `dir` and
    `filters` ({column key: text}, only the filled ones). `keys` are the columns the search looks in."""
    allowed = set(keys)
    filters = params.get("filters") or {}
    if isinstance(filters, str):
        try:
            filters = json.loads(filters)
        except ValueError:
            filters = {}
    for key, needle in (filters.items() if isinstance(filters, dict) else ()):
        needle = str(needle).strip().lower()
        if needle and key in allowed and key in HOUSE_KEYS and re.search(r"\d", needle):
            rows = house_column(rows, key, needle)
        elif needle and key in allowed:
            rows = [row for row in rows if needle in text_of(row.get(key)).lower()]
    needle = str(params.get("search") or "").strip().lower()
    if needle:
        rows = searched(rows, needle, keys)
    key = params.get("order") or ""
    if key in allowed:
        if key in ("Household_number", "house"):
            sort_key = lambda row: house_number_key(row.get(key))  # noqa: E731
        else:
            sort_key = lambda row: (row.get(key) in (None, ""), text_of(row.get(key)).lower())  # noqa: E731
        rows = sorted(rows, key=sort_key, reverse=params.get("dir") == "desc")
    return rows


MAX_PAGE = 10000


def window(params):
    """(start, length) of the page asked for. A length of -1 ("All") asks for every row, up to MAX_PAGE: a slum's
    whole sheet on one screen, as the old Progress tracking page showed it."""
    try:
        start = max(int(params.get("start") or 0), 0)
        length = int(params.get("length") or 100)
    except (TypeError, ValueError):
        start, length = 0, 100
    if length < 0:
        return start, MAX_PAGE
    return start, min(length if length > 0 else 100, MAX_PAGE)


def signature(*parts):
    """A short stable key for remembered work."""
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()
