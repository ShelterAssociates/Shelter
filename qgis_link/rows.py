"""The household table of one slum, built once and cut down to what the person's profile shares.

The mastersheet's rows carry names, mobile and Aadhaar numbers. They stay inside `building()`: only the cells of
chosen columns are read out of them, and an error never repeats a value.
"""

import datetime
import decimal
import logging
import math
import re
import traceback
from contextlib import contextmanager

from django.utils import timezone

from component.kobotoolbox import OCCUPANCY, consent_refused
from mastersheet.sheet import build, monitoring, visits
from qgis_link import checks, columns, gaps, health
from qgis_link.answers import Refused
from qgis_link.busy import building
from qgis_link.models import ProblemReport
from qgis_link.numbers import in_order, match_key

logger = logging.getLogger(__name__)

PARENT = "Parent_household_number"
SURVEYED = "Surveyed"
NOT_SURVEYED = "Not surveyed"
CONSENT_NOT_GIVEN = "Consent not given"
OCCUPIED = "Occupied house"
OWN_COLUMNS = (
    {"key": "house_no", "title": "House number", "group": "", "kind": "text"},
    {"key": "survey_state", "title": "Survey state", "group": "", "kind": "text"},
    {"key": "data_checks", "title": "Data checks", "group": "", "kind": "text"},
    {"key": "needs_care", "title": "Needs care", "group": "", "kind": "yes_no"},
)

HIDDEN = "[hidden]"
# What people put between the digits of a number they type.
BETWEEN = r"[\s.()/\-\u2010-\u2015]{0,3}"
MOBILE = re.compile(r"(?<!\d)(?:(?:\+|00)?91" + BETWEEN + "|0" + BETWEEN + r")?[6-9६-९](?:" + BETWEEN + r"\d){9}(?!\d)")
AADHAAR = re.compile(r"(?<!\d)\d(?:" + BETWEEN + r"\d){11}(?!\d)")
# Commas part the items of a list, such as days, so with commas only the usual groups of digits count.
WITH_COMMAS = re.compile(r"(?<!\d)(?:\d{4}\s?,\s?\d{4}\s?,\s?\d{4}|[6-9६-९]\d{4}\s?,\s?\d{5}"
                         r"|[6-9६-९]\d{2}\s?,\s?\d{3}\s?,\s?\d{4})(?!\d)")
NOT_DIGITS = re.compile(r"\D")
NAME_PARTS = re.compile(r"[^\w\u0900-\u0963\u0966-\u097f]+")
MARATHI = re.compile(r"[\u0900-\u097f]$")
# Long numbers that are not a person's: a permit number may look like a phone number.
LONG_NUMBER_KEYS = ("application_id",)
# Someone types these, so the household's own name can be in them.
FREE_TEXT_KEYS = ("comment", "sbm_comment", "verification", "group_oi8ts04/If_yes_why",
                  "group_oi8ts04/If_no_why", "group_oi8ts04/Reason_for_not_using_toilet")
# Lists of programme or activity names, where one about menstrual hygiene is left out.
NAME_LIST_KEYS = ("programmes", "mob_attended", "mob_missing")

# What a monitoring visit fills in. Visits of the menstrual hygiene project use the same form as those to a toilet.
MONITORING_KEYS = ("mon_visits", "mon_last", "mon_stage", "mon_in_use", "mon_satisfied", "mon_repair")
MONITORING_FORM = columns.VISIT_PREFIX + visits.MONITORING
TOILET_PROJECT = "OHOT"

DAY = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}).*)?$")
NUMBER = re.compile(r"^-?(?:\d+|\d{1,3}(?:,\d{2,3})*,\d{3})(?:\.\d+)?$")
LARGEST_NUMBER = 10 ** 9
VISIT_VALUE = re.compile(r"^(\d+) · \d{4}-\d{2}-\d{2}$")
INDIA = datetime.timedelta(hours=5, minutes=30)


def text_of(value):
    """A stored value as text; a record inside a record has none."""
    if value is None or isinstance(value, dict):
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (list, tuple, set)):
        return ", ".join(text for text in (text_of(item) for item in value) if text)
    return str(value).strip()


def day_of(value):
    """The local day as YYYY-MM-DD, or None. Only ISO days are read: 03/04/2026 could be either month."""
    if isinstance(value, datetime.datetime):
        return (timezone.localtime(value) if timezone.is_aware(value) else value).date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    match = DAY.match(value.strip()) if isinstance(value, str) else None
    if not match:
        return None
    try:
        moment = datetime.datetime.strptime("{} {}".format(match.group(1), match.group(2) or "00:00"), "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    if match.group(2) and (value.strip().endswith("Z") or "+00:00" in value):
        moment += INDIA
    return moment.date().isoformat() if 1900 <= moment.year <= 2100 else None


def number_of(value):
    if isinstance(value, str):
        text = value.strip()
        if not NUMBER.match(text):
            return None
        value = float(text.replace(",", ""))
    if isinstance(value, bool) or not isinstance(value, (int, float, decimal.Decimal)):
        return None
    value = float(value)
    if not math.isfinite(value) or abs(value) >= LARGEST_NUMBER:
        return None
    return int(value) if value.is_integer() else value


def yes_no_of(value):
    if isinstance(value, bool):
        return value
    return {"yes": True, "true": True, "no": False, "false": False}.get(text_of(value).lower())


def typed(value, kind):
    """(value as the answer's kind, readable). Empty is None and readable."""
    if isinstance(value, str):
        value = value.strip()
    if value is None or value in ("", [], (), {}):
        return None, True
    if kind == "text":
        text = text_of(value)
        return (text, True) if text else (None, not isinstance(value, dict))
    found = {"date": day_of, "number": number_of, "yes_no": yes_no_of}[kind](value)
    return found, found is not None


def personal_values(row):
    """The household's own numbers and each part of its names, to be found again in what someone typed elsewhere: people
    write "Sunita", or leave the middle name out."""
    found = set()
    for text in (text_of(row.get(key)) for key in columns.PERSONAL_KEYS):
        digits = NOT_DIGITS.sub("", text)
        found.update([digits] if len(digits) >= 4 else [])
        found.update(part for part in NAME_PARTS.split(text) if len(part) >= 3 and not part.isdigit())
    return sorted(found, key=len, reverse=True)


def without(value, text):
    """The text with one of `personal_values` hidden, whatever its letter case or the marks between its digits."""
    if value.isdigit():
        if value not in NOT_DIGITS.sub("", text):
            return text
        pattern = r"(?<!\d)" + BETWEEN.join(value) + r"(?!\d)"
    elif value.lower() not in text.lower():
        return text
    else:
        # Marathi writes endings on to the name itself.
        pattern = r"(?<!\w)" + re.escape(value) + ("" if MARATHI.search(value) else r"(?!\w)")
    return re.sub(pattern, HIDDEN, text, flags=re.IGNORECASE)


def masked(text, key, own=()):
    """The text without anything that looks like a mobile or Aadhaar number, or repeats the household's own values."""
    if key not in LONG_NUMBER_KEYS:
        text = AADHAAR.sub(HIDDEN, MOBILE.sub(HIDDEN, text))
    for value in own:
        text = without(value, text)
    return WITH_COMMAS.sub(HIDDEN, text) if key in FREE_TEXT_KEYS else text


def cell(row, key, kind, group=""):
    """(value, as typed or None, readable) of one cell. A personal column's own value is sent as it is."""
    raw = row.get(key)
    if group == "visits" and not (isinstance(raw, str) and VISIT_VALUE.match(raw)):
        return None, None, raw is None
    value, readable = typed(raw, kind)
    if group in columns.DYNAMIC_GROUPS:
        return value, None, readable
    personal = key in columns.PERSONAL_KEYS
    if not readable:
        text = text_of(raw)
        return None, (text if personal else masked(text, key, personal_values(row))) or None, False
    if kind == "text" and value and not personal:
        if key in NAME_LIST_KEYS:
            value = ", ".join(name for name in value.split(", ") if not columns.HEALTH_WORDS.search(name))
        value = masked(value, key, personal_values(row) if key in FREE_TEXT_KEYS else ()) or None
    return value, None, True


def kind_of(column_key):
    return columns.kinds().get(column_key, "text")


def value_text(row, column_key):
    """One value as text, for change requests: Yes/No, YYYY-MM-DD, a plain number or the text itself."""
    if column_key in columns.NEVER_KEYS or column_key in columns.OWN_TICK_KEYS:
        return ""
    value, as_typed, readable = cell(row, column_key, kind_of(column_key))
    return text_of(value) if readable else (as_typed or "")


def survey_state(row, city_id):
    if consent_refused(row, city_id):
        return CONSENT_NOT_GIVEN
    occupancy = text_of(row.get(OCCUPANCY))
    if occupancy == OCCUPIED:
        return SURVEYED
    return masked(occupancy, OCCUPANCY) or NOT_SURVEYED


def place_of(problem):
    last = traceback.extract_tb(problem.__traceback__)[-1]
    return "{}:{}".format(last.filename.rsplit("/", 1)[-1], last.lineno)


@contextmanager
def sheet_of(slum):
    """The slum's freshly built sheet, alone on the server. An error is told by kind and place: its text may hold an answer."""
    with building():
        try:
            data = build.build(slum.pk)
            for row in data["rows"]:
                leave_out_health(row)
            yield data
        except Refused:
            raise
        except Exception as problem:
            logger.error("Household data of slum %s failed: %s at %s", slum.pk, type(problem).__name__, place_of(problem))
            raise Refused(500, "server") from None


def leave_out_health(row):
    """Takes what is about menstruation out of the sums too: an activity or a visit that is not shared is not counted either."""
    names = [name for name in (row.get("mob_attended") or "").split(", ") if name]
    shared = [name for name in names if not columns.HEALTH_WORDS.search(name)]
    if len(shared) < len(names):
        row["activities"] = len(shared) or None
        row["mob_last"] = max((typed(row.get(name), "date")[0] or "" for name in shared), default="") or None
    for key in [key for key in row if key.startswith(columns.VISIT_PREFIX) and columns.HEALTH_WORDS.search(key)]:
        told = VISIT_VALUE.match(str(row.pop(key)))
        if told and isinstance(row.get("visits_total"), int):
            row["visits_total"] = row["visits_total"] - int(told.group(1)) or None


def toilet_visits_only(row, made):
    """Take out of the row what a monitoring visit other than one to a toilet left in it. `made`: the house's monitoring
    visits, newest first."""
    toilet = [visit for visit in made if visit["project"] == TOILET_PROJECT]
    if toilet and len(toilet) == len(made):
        return
    if toilet:
        row["mon_visits"] = len(toilet)
    else:
        if row.get("mon_in_use") == "Yes" and row.get("tc_id") is None:
            row.pop("in_use", None)
        for key in MONITORING_KEYS:
            row.pop(key, None)
    told = VISIT_VALUE.match(str(row.pop(MONITORING_FORM, "")))
    if not told:
        return
    if toilet:
        row[MONITORING_FORM] = "{} · {}".format(len(toilet), toilet[0]["date"].isoformat())
    others = int(told.group(1)) - len(toilet)
    if others > 0 and isinstance(row.get("visits_total"), int):
        row["visits_total"] = row["visits_total"] - others or None


def fill_parents(rows, slum):
    """The mastersheet keeps the parent's number only for occupied houses. Without it an unoccupied part of a house that is drawn
    would count as missing on the map."""
    parents = dict(gaps.households_of([slum.pk])[slum.pk])
    for row in rows:
        parent = parents.get(match_key(row.get("Household_number")), "")
        if not row.get(PARENT) and parent not in ("", "0"):
            row[PARENT] = parent


def registered(row):
    return row.get("Household_id") is not None


def extra_checks(slum):
    """{check key: house numbers} for the checks the mastersheet does not make."""
    reports = ProblemReport.objects.filter(slum=slum, status="open").exclude(house_number="").order_by()
    return {
        "number_used_twice": gaps.numbers_used_twice(slum),
        "open_duplicate": {match_key(number) for number in
                           health.open_duplicates(slum).values_list("household_number", flat=True)},
        "open_report": {match_key(number) for number in reports.values_list("house_number", flat=True)},
    }


def chosen_from(data, profile, wanted_groups):
    """The answer's columns: what the profile shares of the wanted groups (None: every shared group)."""
    groups = [group for group in data["groups"] if wanted_groups is None or group["key"] in wanted_groups]
    return [
        {"key": column["data"], "title": column["title"], "group": column["group"], "kind": columns.kind_of(column)}
        for column in columns.chosen_columns(profile, groups) if columns.may_leave(column["data"], profile)
    ]


def household_table(slum, profile, wanted_groups, now, open_keys=()):
    """(the data route's table, {(house_no, column_key): text} for `open_keys`), from one build."""
    city_id = slum.electoral_ward.administrative_ward.city_id
    extra, settings = extra_checks(slum), checks.settings_for()
    with sheet_of(slum) as data:
        chosen = chosen_from(data, profile, wanted_groups)
        made = monitoring.visits_by_house(slum.pk)
        fill_parents(data["rows"], slum)
        for row in data["rows"]:
            toilet_visits_only(row, made.get(row.get("Household_number"), []))
        kept = [(match_key(row.get("Household_number")), row) for row in data["rows"]
                if registered(row) or row.get("no_rhs_flag")]
        kept.sort(key=lambda pair: in_order(pair[0]))
        table, as_typed, unreadable = [], {}, 0
        for house_no, row in kept:
            found = list(row.get("checks", [])) + [key for key, houses in extra.items() if house_no in houses]
            names, care = checks.seen(found, settings)
            line = [house_no, survey_state(row, city_id), "; ".join(names) or None, care]
            for column in chosen:
                value, text, readable = cell(row, column["key"], column["kind"], column["group"])
                line.append(value)
                unreadable += not readable
                if text:
                    as_typed.setdefault(str(len(table)), {})[column["key"]] = text
            table.append(line)
        by_house = {house_no: row for house_no, row in kept} if open_keys else {}
        values = {(house_no, key): value_text(by_house[house_no], key)
                  for house_no, key in open_keys if house_no in by_house}
        households = sum(1 for _, row in kept if registered(row))
    return {
        "columns": [dict(column) for column in OWN_COLUMNS] + chosen,
        "rows": table,
        "as_typed": as_typed,
        "built": timezone.localtime(now).replace(microsecond=0).isoformat(),
        "unreadable": unreadable,
        "households": households,
        "unregistered": len(table) - households,
        "personal": any(column["key"] in columns.OWN_TICK_KEYS for column in chosen),
    }, values


def value_of(slum, house_no, column_key):
    """(found, text) of one answer on the server now. A personal or never shared column is not found."""
    if column_key in columns.NEVER_KEYS or column_key in columns.OWN_TICK_KEYS:
        return False, ""
    wanted = match_key(house_no)
    with sheet_of(slum) as data:
        for row in data["rows"]:
            if (registered(row) or row.get("no_rhs_flag")) and match_key(row.get("Household_number")) == wanted:
                return True, value_text(row, column_key)
    return False, ""
