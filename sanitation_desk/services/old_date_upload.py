"""Allow old-date corrections for many entries from one file (CSV or XLSX).

Columns: slum (name or id), household number, form (tracking, daily or factsheet), days (1 to 30), reason.
`check` reads only the web app's copy and says for every row what was found; nothing is written. `apply` checks the
rows again the same way and saves each ready row through safe_write (preview, then confirm) as its own logged
change, with the row's reason. A row whose live reading has a warning or an error is not written: it is reported,
to be done from the entry on the slum page where the warning can be read and ticked.

Households are matched as everywhere on the desk: whole numbers, leading zeros, spaces and case ignored, never a
part of a number (42 is 0042, never 142 or 420).
"""

import csv
import io
import re

from django.urls import reverse
from openpyxl import load_workbook

from avni.client import AvniError
from mastersheet.sheet.legacy import normalize_household_number
from mastersheet.sheet_views import slum_index
from master.models import Slum
from sanitation_desk import permissions
from sanitation_desk.models import MIN_REASON_LENGTH
from sanitation_desk.services import budget, days, entries, old_date, safe_write, slum_view

MAX_ROWS = 500
MAX_BYTES = 2 * 1024 * 1024
APPLY_BATCH = 5          # rows per apply request: about 7 AVNI calls each, well inside the desk's minute
COLUMNS = ("slum", "household", "form", "days", "reason")
HEADERS = {
    "slum": "slum", "slum id": "slum", "slum name": "slum",
    "household number": "household", "household": "household", "house number": "household", "house": "household",
    "household no": "household", "house no": "household",
    "form": "form", "days": "days", "reason": "reason",
}
FORMS = {"tracking": "tracking", "toilet tracking": "tracking", "daily": "daily", "daily reporting": "daily",
         "factsheet": "factsheet", "family factsheet": "factsheet"}
READY = "ready"
STATES = {
    READY: "Ready", "slum_not_found": "Slum not found", "slum_ambiguous": "Several slums with this name",
    "household_not_found": "Household not found", "household_ambiguous": "Several households with this number",
    "several_entries": "Several entries", "no_entry": "No entry", "invalid_days": "Invalid days",
    "invalid_form": "Unknown form", "invalid_reason": "Reason missing or too short", "repeated": "Repeated row",
    "not_applied": "Not written", "unchanged": "Already allowed",
}


def header_key(value):
    text = re.sub(r"[\s_]+", " ", str(value or "")).strip().lower()
    return HEADERS.get(text.rstrip(".").replace(".", ""))


def cell_text(value):
    """A cell as text: Excel's 578.0 is 578, blanks are empty."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def read_upload(name, data):
    """[{line, slum, household, form, days, reason}] from a CSV or XLSX file. ValueError with the message to show."""
    lowered = (name or "").lower()
    if len(data) > MAX_BYTES:
        raise ValueError("This file is larger than 2 MB. Split it into smaller files.")
    if lowered.endswith(".csv"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError("The file could not be read: save the CSV as UTF-8.")
        table = list(csv.reader(io.StringIO(text)))
    elif lowered.endswith((".xlsx", ".xlsm")):
        try:
            sheet = load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
            table = [list(row) for row in sheet.iter_rows(values_only=True)]
        except Exception as exc:  # noqa: BLE001 - any unreadable file gets the same plain answer
            raise ValueError("The file could not be read as a spreadsheet ({}).".format(type(exc).__name__))
    else:
        raise ValueError("Upload a CSV or XLSX file.")
    if not table:
        raise ValueError("The file is empty.")
    keys = [header_key(cell) for cell in table[0]]
    missing = [column for column in COLUMNS if column not in keys]
    if missing:
        named = {"household": "household number"}
        raise ValueError("The first row must name the columns: slum, household number, form, days, reason. Missing: {}.".format(
            ", ".join(named.get(column, column) for column in missing)))
    where = {column: keys.index(column) for column in COLUMNS}
    rows = []
    for number, line in enumerate(table[1:], 2):
        cells = {column: cell_text(line[index]) if index < len(line) else "" for column, index in where.items()}
        if not any(cells.values()):
            continue
        rows.append(dict(cells, line=number))
    if not rows:
        raise ValueError("The file has no rows under its headings.")
    if len(rows) > MAX_ROWS:
        raise ValueError("This file has {} rows; at most {} rows are taken at once. Split it into smaller files.".format(len(rows), MAX_ROWS))
    return rows


def clean_raw(row):
    """One row as the page sends it back for applying; ValueError when it is not in that shape."""
    if not isinstance(row, dict) or not isinstance(row.get("line"), int) or isinstance(row.get("line"), bool):
        raise ValueError
    cleaned = {"line": row["line"]}
    for column in COLUMNS:
        value = row.get(column)
        if not isinstance(value, str) or len(value) > 2000:
            raise ValueError
        cleaned[column] = value
    return cleaned


def collapse(text):
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


class Finder(object):
    """Slums the user may open, and each slum's households from the copy, read once per file."""

    def __init__(self, user):
        self.user = user
        self.allowed = {row["id"]: row for row in slum_index(user)}
        self.homes = {}

    def slum(self, text):
        """(slum or None, state, message)."""
        text = text.strip()
        if text.isdigit():
            ids = [int(text)] if int(text) in self.allowed else []
        else:
            ids = [pk for pk, row in self.allowed.items() if collapse(row["name"]) == collapse(text)]
        if not text or not ids:
            return None, "slum_not_found", "No slum “{}” among the slums you can open. Write its name as on the desk, or its id.".format(text)
        if len(ids) > 1:
            places = ", ".join(sorted("{} (id {}, {})".format(self.allowed[pk]["name"], pk, self.allowed[pk]["city"]) for pk in ids))
            return None, "slum_ambiguous", "Several slums are called “{}”: {}. Write the slum id instead.".format(text, places)
        slum = Slum.objects.select_related("electoral_ward__administrative_ward__city__name").get(pk=ids[0])
        if not permissions.slum_allowed(self.user, slum):
            return None, "slum_not_found", "No slum “{}” among the slums you can open.".format(text)
        return slum, READY, ""

    def households(self, slum):
        if slum.pk not in self.homes:
            found = slum_view.households(slum)
            by_number = {}
            for row in found.values():
                by_number.setdefault((normalize_household_number(row["number"]) or "").upper(), []).append(row)
            self.homes[slum.pk] = (found, by_number)
        return self.homes[slum.pk]


def check(user, rows, finder=None):
    """Every row with what was found for it. Reads the web app's copy only."""
    finder = finder or Finder(user)
    checked, taken = [], {}
    for raw in rows:
        checked.append(check_one(finder, raw, taken))
    return checked


def check_one(finder, raw, taken):
    row = {"line": raw["line"], "raw": dict(raw), "slum_id": None, "slum_name": "", "number": raw["household"], "household_uuid": "",
           "form": "", "form_label": raw["form"], "entry_uuid": "", "entry_day": "", "days": None, "until": "", "until_shown": "",
           "reason": raw["reason"], "state": READY, "message": ""}

    def refuse(state, message):
        row.update(state=state, state_label=STATES[state], message=message)
        return row

    slum, state, message = finder.slum(raw["slum"])
    if slum is None:
        return refuse(state, message)
    row.update(slum_id=slum.pk, slum_name=slum.name)
    kind = FORMS.get(collapse(raw["form"]))
    if kind is None:
        return refuse("invalid_form", "Form “{}” is not one of: tracking, daily, factsheet.".format(raw["form"]))
    profile = entries.PROFILES[kind]
    row.update(form=kind, form_label=profile.label)
    count = old_date.days_from(raw["days"])
    if count is None:
        return refuse("invalid_days", "Days “{}” must be a whole number from {} to {}.".format(raw["days"], old_date.MIN_DAYS, old_date.MAX_DAYS))
    day = old_date.until(count)
    row.update(days=count, until=day.isoformat(), until_shown=days.show(day))
    if len(raw["reason"].strip()) < MIN_REASON_LENGTH:
        return refuse("invalid_reason", "Write the reason in at least {} characters.".format(MIN_REASON_LENGTH))
    found, by_number = finder.households(slum)
    text = raw["household"].strip()
    matches = [found[text]] if text in found else by_number.get((normalize_household_number(text) or "").upper(), []) if text else []
    if not matches:
        return refuse("household_not_found", "No household “{}” in {}.".format(text, slum.name))
    if len(matches) > 1:
        return refuse("household_ambiguous", "{} households hold number {} in {}: open the slum and choose there.".format(
            len(matches), text, slum.name))
    household = matches[0]
    row.update(number=household["number"], household_uuid=household["uuid"])
    listed = (household.get("all_entries") or {}).get(kind) or []
    if not listed:
        return refuse("no_entry", "House {} has no {}.".format(household["number"], profile.noun))
    if len(listed) > 1:
        return refuse("several_entries", "House {} has {} {}: open it on the slum page and allow the right one there.".format(
            household["number"], len(listed), plural_noun(profile.noun)))
    row.update(entry_uuid=listed[0]["uuid"], entry_day=listed[0]["day_shown"])
    if listed[0]["uuid"] in taken:
        return refuse("repeated", "The same entry is on line {} already.".format(taken[listed[0]["uuid"]]))
    taken[listed[0]["uuid"]] = raw["line"]
    row["state_label"] = STATES[READY]
    return row


def plural_noun(noun):
    return noun[:-1] + "ies" if noun.endswith("y") else noun + "s"


def counts(rows):
    ready = sum(1 for row in rows if row["state"] == READY)
    return {"rows": len(rows), "ready": ready, "not_ready": len(rows) - ready}


def apply(user, rows, api=None):
    """Check the rows again, then save each ready one as its own change. [row with state and message]."""
    api = api or safe_write.default_api()
    checked, busy = check(user, rows), ""
    for row in checked:
        if row["state"] != READY:
            continue
        if busy:
            row.update(state="not_applied", state_label=STATES["not_applied"], message=busy)
            continue
        try:
            apply_one(user, row, api)
        except budget.Busy as exc:
            busy = "Not sent: {}".format(exc)
            row.update(state="not_applied", state_label=STATES["not_applied"], message=busy)
        except safe_write.Refused as exc:
            row.update(state="not_applied", state_label=STATES["not_applied"], message=str(exc))
        except AvniError as exc:
            row.update(state="not_applied", state_label=STATES["not_applied"], message="AVNI did not answer as expected ({}). Nothing was changed.".format(exc.status_code))
    return checked


def apply_one(user, row, api):
    slum = Slum.objects.get(pk=row["slum_id"])
    item = {"uuid": row["entry_uuid"], "wanted": {"set": {old_date.FLAG: row["until"]}}}
    reviewed = safe_write.preview(user, slum, row["form"], [item], api=api)
    record = reviewed["records"][0]
    problems = record["errors"] + [warning["text"] for warning in record["warnings"]]
    if problems:
        row.update(state="not_applied", state_label=STATES["not_applied"], message="Not written: " + " ".join(problems) +
                   (" Allow it from the entry on the slum page, where the warning can be checked." if not record["errors"] else ""))
        return
    if not reviewed["token"]:
        row.update(state="unchanged", state_label=STATES["unchanged"], message="Already allowed until {}. Nothing was sent.".format(row["until_shown"]))
        return
    change_set = safe_write.confirm(user, reviewed["token"], [], old_date.CATEGORY, row["reason"], api=api)
    saved = change_set.records.first()
    row.update(state=saved.status, state_label=saved.get_status_display(), message=saved.error,
               url=reverse("sanitation_desk:change_detail", args=[change_set.pk]))
