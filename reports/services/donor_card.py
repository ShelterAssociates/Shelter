"""The donor report card: what it shows and how it is drawn."""

import base64
import hashlib
import io
import json
import mimetypes
import os
import posixpath
import re
from datetime import date
from urllib.parse import quote

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils._os import safe_join
from PIL import Image, ImageOps

from master.models import Slum
from reports.models import (
    BeneficiaryIndicator,
    Deliverable,
    SponsorProjectMonthlyPhoto,
    SponsorProjectMonthlyReportDetails,
    SponsorProjectMonthlyReportVersion,
    WorkProgressParameter,
)
from reports.services import donor_figures, donor_history, donor_pdf
from reports.services.monthly_report_service import format_location
from utils.uploads import inspect_photo
from utils.validators import contains_markup

CARD_TEMPLATE = "reports/donor_report/monthly_report_pdf.html"
SA_LOGO = "images/shelter.png"
PHOTO_SLOTS = 9
INDICATOR_SLOTS = 9
# What a project that has never chosen its beneficiary cards shows; raising INDICATOR_SLOTS must not change its card.
INDICATORS_AT_FIRST = 4
# How a card is drawn. 1: slums are columns, one A4 page (versions finished before December 2026). 2: from
# SLUM_ROWS_FROM slums each slum is a row, more cards and photos, and a page that grows. Kept in each snapshot.
CARD_LOOK = 2
SLUM_ROWS_FROM = 3
TIGHT_FROM = 5
# From this many work progress rows their names, as column heads, are printed smaller
MANY_COLUMNS_FROM = 8
# The page is A4 at 100 and grows in width and height together, so it always prints on A4 without blank strips.
PAGE_SIZES = (100, 125)
A4_WIDTH, A4_HEIGHT = 8.27, 11.69
DEFAULT_WORDING = {
    "title": "Monthly Progress Updates",
    "deliverables": "Deliverables Progress",
    "work": "Work Progress",
    "beneficiaries": "Beneficiary Details",
    "locations": "Project Locations",
}


NAME_KEY = re.compile(r"^(deliverable|indicator|parameter|location):[0-9]+$")
# What each box of the card holds without breaking its design. A longer or larger value is refused with a message that
# names the box and the limit, never cut. What was saved before a limit keeps showing, and is refused only when changed.
NUMBER_LIMIT = 999999
NAME_LIMITS = {"deliverable": 40, "indicator": 40, "parameter": 40, "location": 60}
WORDING_LIMITS = {"title": 40, "deliverables": 50, "work": 50, "beneficiaries": 50, "locations": 30}
UNIT_LIMIT = 100
CAPTION_LIMIT = 60
REMARKS_LIMIT = 1000
REMARKS_LINES = 12
# More would split their names into pieces, or run into each other, even on the largest page
MOST_COLUMNS = 12
COLUMNS_PROBLEM = "The card shows at most 12 work progress rows when there are 3 or more slums. This has %d."
MOST_DELIVERABLES = 10
LONGEST_NAME, LONGEST_PROJECT = 80, 160  # names that come from the lists and have no limit of their own there
MARKUP_PROBLEM = "%s: the text cannot contain < or >."
LENGTH_PROBLEM = "%s: at most %d characters. This has %d."
LINES_PROBLEM = "%s: at most %d lines. This has %d."
NUMBER_PROBLEM = "%s: whole numbers only, from 0 to 999,999."
STORED_LIMIT = 2147483647  # what the database column holds
# Numbers and texts that are on a card already and are only put back, or brought forward: no limit is new to them.
FROM_A_CARD = ("version", "earlier")
NAME_WORDS = {"deliverable": "Deliverable", "indicator": "Beneficiary card", "parameter": "Work progress row",
              "location": "Slum"}
INDICATOR_PROBLEM = "The card shows at most %d." % INDICATOR_SLOTS
CENTRE = [50, 50]
LAYOUT_KEY = re.compile(
    r"^(?:sa_logo|title|month|project_bar|donor_details|donor_logo|work_table|remarks|footer"
    r"|(?:deliverable_name|deliverable_icon|deliverable_value|deliverable_bar|deliverable_percent"
    r"|beneficiary_icon|beneficiary_text):[0-9]+|(?:photo|caption):[1-9])$")
SCALED_KEY = re.compile(r"^(?:sa_logo|donor_logo|(?:deliverable_icon|beneficiary_icon):[0-9]+)$")
MOVE_LIMIT = 40
# {block: (farthest to a side, farthest down)} in px, for blocks that would leave the page or push it longer. The same
# numbers are in static/reports/donor_card/layout.js.
MOVE_LIMITS = {"work_table": (20, 40), "remarks": (20, 40), "photo": (16, 40), "caption": (16, 40), "footer": (20, 8)}
SCALE_LIMITS = (0.7, 1.3)
PHOTO_SIDE = 1600
MOST_PIXELS = 40000000
LOGO_SIDE = 600
PHOTO_PAPER = (246, 247, 244)
PHOTO_PROBLEM = "The card shows %d photos. Remove one first." % PHOTO_SLOTS
PAGE_PROBLEM = "The card is longer than one page."
VALUE_ROWS = {"deliverable": "deliverable_achievements", "work": "work_progress", "beneficiary": "beneficiary_values"}
ROW_NAMES = {"deliverable": ("deliverable",), "work": ("parameter", "location"), "beneficiary": ("indicator",)}
SETTING_NAMES = {"parameters": "Work progress rows on the card", "indicators": "Beneficiary cards"}


def month_label(day):
    return day.strftime("%b %Y") if day else ""


def file_path(field):
    return field.name if field else ""


def percent_of(value, target):
    """Whole per cent of the target; 100 only once the target is reached."""
    if not target:
        return None
    percent = round(value * 100 / target)
    return min(percent, 99) if value < target else percent


def card_data(monthly_report):
    """Everything one month's card shows, as plain data."""
    project = monthly_report.project_report
    sponsor_project = project.sponsor_project
    sponsor = sponsor_project.sponsor
    chosen = project_settings(project)
    names = chosen["names"]
    slums = card_locations(project, names)
    missing = donor_figures.missing_boxes(monthly_report)
    return {
        "id": monthly_report.id,
        "month": month_label(monthly_report.month),
        "status": monthly_report.status,
        "look": CARD_LOOK,
        "page": PAGE_SIZES[0],
        "wording": chosen["wording"],
        "project": {
            "id": project.id,
            "sponsor_project_id": sponsor_project.id,
            "name": str(sponsor_project),
            "sponsor_name": sponsor.organization_name if sponsor else "",
            "sponsor_logo": file_path(sponsor.logo) if sponsor else "",
            "start_month": month_label(project.start_month),
            "end_month": month_label(project.end_month),
        },
        "locations": [slum["name"] for slum in slums],
        "deliverables": card_deliverables(monthly_report, names, missing),
        "work": card_work(monthly_report, slums, chosen["parameters"], names, missing),
        "beneficiaries": card_beneficiaries(monthly_report, chosen["indicators"], names, missing),
        "photos": card_photos(monthly_report),
        "remarks": monthly_report.remarks or "",
        "layout": card_layout(monthly_report, stored_settings(monthly_report)),
    }


def card_locations(project_report, names):
    return [
        {"id": slum.id, "name": names.get("location:%d" % slum.id) or format_location(slum.name)}
        for slum in project_report.project_locations.order_by("id")
    ]


def marked(item, key, missing):
    """The box with "missing" set when nobody and nothing has given its number: it shows as – and never as 0."""
    if key in missing:
        item["missing"] = True
    return item


def card_deliverables(monthly_report, names, missing=()):
    targets = {row.deliverable_id: row for row in monthly_report.project_report.project_deliverables.order_by("id")}
    achieved = {row.deliverable_id: row for row in monthly_report.deliverable_achievements.select_related("deliverable")}
    deliverables = []
    for deliverable_id, target in targets.items():
        row = achieved.get(deliverable_id)
        if row is None:
            continue
        key = "deliverable:%d" % row.id
        percent = None if key in missing else percent_of(row.value, target.target_value)
        deliverables.append(marked({
            "id": row.id,
            "deliverable_id": row.deliverable_id,
            "name": names.get("deliverable:%d" % row.deliverable_id) or row.deliverable.name,
            "abbr": row.deliverable.abbrevation or "",
            "icon": file_path(row.deliverable.icon),
            "value": row.value,
            "target": target.target_value,
            "unit": target.unit or "",
            "percent": percent,
            "bar": None if percent is None else min(percent, 100),
        }, key, missing))
    return deliverables


def card_work(monthly_report, slums, parameter_ids, names, missing=()):
    cells = {(row.location_id, row.parameter_id): row for row in monthly_report.work_progress.all()}
    parameters = WorkProgressParameter.objects.in_bulk(parameter_ids)
    rows = []
    for parameter_id in parameter_ids:
        found = [cells.get((slum["id"], parameter_id)) for slum in slums]
        if any(found):
            rows.append({
                "parameter_id": parameter_id,
                "name": names.get("parameter:%d" % parameter_id) or parameters[parameter_id].name,
                "cells": [marked({"id": row.id if row else None, "value": row.value if row else ""},
                                 "work:%d" % row.id if row else "", missing) for row in found],
            })
    return {"locations": slums, "rows": rows}


def card_beneficiaries(monthly_report, indicator_ids, names, missing=()):
    values = {row.indicator_id: row for row in monthly_report.beneficiary_values.select_related("indicator")}
    return [
        marked({
            "id": values[indicator_id].id,
            "indicator_id": indicator_id,
            "name": names.get("indicator:%d" % indicator_id) or values[indicator_id].indicator.name,
            "icon": file_path(values[indicator_id].indicator.icon),
            "value": values[indicator_id].value,
        }, "beneficiary:%d" % values[indicator_id].id, missing)
        for indicator_id in indicator_ids if indicator_id in values
    ]


def drawn_mark(card):
    """A mark of everything the card shows. Finish compares it, so nobody freezes a card they have not seen."""
    shown = {key: value for key, value in card.items() if key != "status"}
    return hashlib.sha256(json.dumps(shown, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]


def ordered_photos(monthly_report):
    order = id_list(stored_settings(monthly_report).get("photo_order"))
    return sorted(monthly_report.photos.all(),
                  key=lambda photo: (order.index(photo.id) if photo.id in order else len(order), photo.id))


def card_photos(monthly_report):
    """The first PHOTO_SLOTS photos in the order chosen in the editor; photos never ordered follow by id."""
    stored = stored_settings(monthly_report)
    positions = stored.get("photo_positions") if isinstance(stored.get("photo_positions"), dict) else {}
    photos = ordered_photos(monthly_report)
    return [
        {"id": photo.id, "slot": slot, "image": file_path(photo.image), "caption": photo.caption or "",
         "position": "%d%% %d%%" % tuple(photo_position(positions.get(str(photo.id))))}
        for slot, photo in enumerate(photos[:PHOTO_SLOTS], start=1)
    ]


def photo_position(raw):
    """[x, y] in whole per cent, the part of a photo its frame shows; the centre when not valid."""
    if isinstance(raw, list) and len(raw) == 2 and all(
            isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100 for value in raw):
        return raw
    return CENTRE


def data_uri(full_path):
    """The file as a data: URI, or "" when it is missing; the PDF service then needs no access to the app."""
    if not full_path or not os.path.isfile(full_path):
        return ""
    kind = mimetypes.guess_type(full_path)[0] or "image/png"
    with open(full_path, "rb") as handle:
        return "data:%s;base64,%s" % (kind, base64.b64encode(handle.read()).decode("ascii"))


def media_file(path):
    try:
        return safe_join(settings.MEDIA_ROOT, path) if path else ""
    except SuspiciousFileOperation:
        return ""


def photo_url(month_id, path):
    """Where a signed-in staff member's browser gets a card photo; the photo folder is private."""
    return "%s?path=%s" % (reverse("reports:donor_card_image", args=[month_id]), quote(path)) if path else ""


def page_percent(raw):
    """The page size asked for, as a whole per cent of A4 within PAGE_SIZES, or None when the card fits none."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if PAGE_SIZES[0] <= raw <= PAGE_SIZES[1] else None


def in_rows(items):
    """Up to five in one row, more in two even rows."""
    if len(items) <= 5:
        return [items]
    half = (len(items) + 1) // 2
    return [items[:half], items[half:]]


# Width of a box in per cent of the page, by how many boxes the fullest row holds; every row of a block has the same.
PEOPLE_WIDTHS = {3: 27, 4: 21.5, 5: 18}
PHOTO_WIDTHS = {1: 21.8, 2: 21.8, 3: 21.8, 4: 21.8, 5: 17.5}
PHOTO_WIDTH_OF_SIX = 27


def even_rows(items, width):
    """Rows of equal boxes with the same space at the left edge, between the boxes and at the right edge."""
    return [{"boxes": row, "width": "%.3f%%" % width, "gap": "%.3f%%" % ((100 - len(row) * width) / (len(row) + 1))}
            for row in in_rows(items) if row]


def page_shape(card):
    """What the template needs to draw the page: its size as text, and which of the denser styles apply."""
    percent = page_percent(card.get("page")) or PAGE_SIZES[0]
    new_look = card.get("look", 1) >= 2
    places, people, photos = card["work"]["locations"], card["beneficiaries"], card["photos"]
    goals = len(in_rows(card["deliverables"])[0])
    tight = new_look and max(len(places), len(people), len(photos), len(card["deliverables"])) >= TIGHT_FROM
    width, height = "%.4fin" % (A4_WIDTH * percent / 100), "%.4fin" % (A4_HEIGHT * percent / 100)
    return {
        "size": "A4" if percent == PAGE_SIZES[0] else "%s %s" % (width, height),
        "width": width,
        "height": height,
        "new_look": new_look,
        "by_slum": new_look and len(places) >= SLUM_ROWS_FROM and bool(card["work"]["rows"]),
        "tight": tight,
        "many_columns": new_look and len(card["work"]["rows"]) >= MANY_COLUMNS_FROM,
        "many_people": new_look and len(people) >= TIGHT_FROM,
        "many_photos": new_look and len(photos) >= TIGHT_FROM,
        "goals": goals,
        # Designed sizes in px of the icons, as in card_styles.html; a layout's scale multiplies them
        "icon_width": 122 if tight else 150,
        "people_icon": 42 if new_look and len(people) >= TIGHT_FROM else 56,
        "so_far": bool(new_look and card["project"]["start_month"] and card["project"]["start_month"] != card["month"]),
    }


def slum_rows(work):
    """The work table turned round: one row per slum with a number per parameter, and a total row."""
    rows = [{"name": place["name"], "cells": [row["cells"][index] for row in work["rows"]]}
            for index, place in enumerate(work["locations"])]
    totals = ["–" if row["cells"] and all(cell.get("missing") for cell in row["cells"] if cell["id"])
              else sum(cell["value"] for cell in row["cells"] if isinstance(cell["value"], int)) for row in work["rows"]]
    return {"rows": rows, "totals": totals}


def card_html(card, for_pdf=False, page=None):
    """The card as one HTML document: images embedded for the PDF, linked for the page.

    `page` is the page size in per cent of A4; without it the card's own size is used.
    """
    if page is not None:
        card = dict(card, page=page)
    if for_pdf:
        def media(path):
            return data_uri(media_file(path))
        photo = media
        sa_logo = data_uri(finders.find(SA_LOGO))
    else:
        def media(path):
            return settings.MEDIA_URL + path if path else ""

        def photo(path):
            return photo_url(card["id"], path)
        sa_logo = settings.STATIC_URL + SA_LOGO
    drawn = dict(
        card,
        sa_logo_src=sa_logo,
        project=dict(card["project"], sponsor_logo_src=media(card["project"]["sponsor_logo"])),
        deliverables=[dict(item, icon_src=media(item["icon"])) for item in card["deliverables"]],
        beneficiaries=[dict(item, icon_src=media(item["icon"])) for item in card["beneficiaries"]],
        photos=[dict(item, src=photo(item["image"])) for item in card["photos"]],
    )
    shape = page_shape(card)
    people, photos = drawn["beneficiaries"], drawn["photos"]
    photo_width = PHOTO_WIDTH_OF_SIX if len(photos) == 6 else PHOTO_WIDTHS[max(len(in_rows(photos)[0]), 1)]
    return render_to_string(CARD_TEMPLATE, {
        "card": drawn,
        "page": shape,
        "slums": slum_rows(card["work"]) if shape["by_slum"] else None,
        "goal_rows": in_rows(drawn["deliverables"]) if shape["new_look"] else [drawn["deliverables"]],
        "people_rows": even_rows(people, PEOPLE_WIDTHS[len(in_rows(people)[0])]) if shape["many_people"]
        else [{"boxes": people}],
        "photo_rows": even_rows(photos, photo_width) if shape["new_look"] and photos else [{"boxes": photos}],
    })


def card_image_path(monthly_report, path):
    """Full path of one of this project's photo files, or None: only sponsor_projects/<project>/ is served."""
    prefix = "sponsor_projects/%d/" % monthly_report.project_report.sponsor_project_id
    if not path or posixpath.normpath(path) != path or not path.startswith(prefix):
        return None
    full_path = media_file(path)
    return full_path if full_path and os.path.isfile(full_path) else None


def whole_number(value):
    """The value as a whole number from 0 to NUMBER_LIMIT, or None when it is not one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= NUMBER_LIMIT else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{2,3})+", text):
            text = text.replace(",", "")  # 12,345 or 1,23,456
        if re.fullmatch(r"[0-9]{1,20}", text) and int(text) <= NUMBER_LIMIT:
            return int(text)
    return None


def number_from_a_card(value):
    """A number a finished version or an earlier month shows, however large it was allowed to be then, or None."""
    number = whole_number(value)
    if number is None and isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= STORED_LIMIT:
        return value
    return number


def id_list(raw):
    """A list of ids as typed by a client: whole numbers only, each once, order kept."""
    ids = []
    for value in raw if isinstance(raw, list) else []:
        if isinstance(value, int) and not isinstance(value, bool) and value not in ids:
            ids.append(value)
    return ids


def text_problem(what, text, limit):
    if contains_markup(text):
        return MARKUP_PROBLEM % what
    if len(text.strip()) > limit:
        return LENGTH_PROBLEM % (what, limit, len(text.strip()))
    return ""


def clean_remarks(text):
    """Remarks as they are stored: line ends as one character, however the browser or the admin screens send them, and
    no empty lines around them, which would only push the page longer."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def remarks_problem(remarks):
    """Why remarks do not fit on the card, or ""."""
    remarks = clean_remarks(remarks)
    lines = len(remarks.split("\n"))
    if len(remarks) > REMARKS_LIMIT:
        return LENGTH_PROBLEM % ("Remarks", REMARKS_LIMIT, len(remarks))
    return LINES_PROBLEM % ("Remarks", REMARKS_LINES, lines) if lines > REMARKS_LINES else ""


def name_box(key):
    """(what the message calls it, its limit) for a name on the card, "location:12"."""
    kind = str(key).partition(":")[0]
    return NAME_WORDS[kind] + " name on the card", NAME_LIMITS[kind]


def wording_box(key):
    return "Heading “%s”" % DEFAULT_WORDING[key], WORDING_LIMITS[key]


def stored_settings(row):
    return dict(row.card_settings) if isinstance(row.card_settings, dict) else {}


def active_lists():
    """(ids of the active work progress parameters by name, ids of the active beneficiary indicators)."""
    return (list(WorkProgressParameter.objects.filter(is_active=True).order_by("name").values_list("id", flat=True)),
            list(BeneficiaryIndicator.objects.filter(is_active=True).order_by("id").values_list("id", flat=True)))


def project_settings(project_report, active=None):
    """What this project's cards show; ids that are gone or inactive are left out.

    A project that has never chosen shows every active parameter and the first INDICATORS_AT_FIRST indicators. Once it has
    chosen, only its choice shows, even when that is nothing: an unchosen row must never reach a donor's card.
    """
    stored = stored_settings(project_report)
    active_parameters, active_indicators = active or active_lists()
    parameters = id_list(stored.get("parameters"))
    indicators = id_list(stored.get("indicators"))
    wording = dict(DEFAULT_WORDING)
    typed = stored.get("wording") if isinstance(stored.get("wording"), dict) else {}
    for key in DEFAULT_WORDING:
        if isinstance(typed.get(key), str) and typed[key].strip():
            wording[key] = typed[key]
    names = stored.get("names") if isinstance(stored.get("names"), dict) else {}
    return {
        "parameters": [i for i in parameters if i in active_parameters] if "parameters" in stored else active_parameters,
        "indicators": ([i for i in indicators if i in active_indicators][:INDICATOR_SLOTS]
                       if "indicators" in stored else active_indicators[:INDICATORS_AT_FIRST]),
        "wording": wording,
        "names": {key: text for key, text in names.items() if NAME_KEY.match(str(key)) and isinstance(text, str) and text},
        "layout": stored.get("layout") if isinstance(stored.get("layout"), dict) else {},
    }


def save_texts(typed, kept, allowed, label, problems, box):
    """Copies allowed, clean texts from typed into kept; an empty text removes the entry.

    `box` gives (its name in words, its limit) of a key. A text that is already stored is not looked at again."""
    for key, text in typed.items() if isinstance(typed, dict) else []:
        if not allowed(str(key)) or not isinstance(text, str) or (text.strip() and text.strip() == kept.get(key)):
            continue
        problem = text_problem(box(key)[0], text, box(key)[1])
        if problem:
            problems["%s.%s" % (label, key)] = problem
        elif text.strip():
            kept[key] = text.strip()
        else:
            kept.pop(key, None)


def save_targets(project_report, typed, problems, user=None):
    rows = {str(row.id): row for row in project_report.project_deliverables.select_related("deliverable")}
    for key, entry in typed.items() if isinstance(typed, dict) else []:
        row = rows.get(str(key))
        if row is None or not isinstance(entry, dict):
            continue
        before = target_text(row)
        if "target_value" in entry:
            target = entry["target_value"]
            if target in ("", None):
                row.target_value = None
            elif str(target).strip() == str(row.target_value):
                pass
            elif whole_number(target) is None:
                problems["targets.%s" % key] = NUMBER_PROBLEM % ("Target of %s" % row.deliverable.name)
                continue
            else:
                row.target_value = whole_number(target)
        unit = entry.get("unit")
        if isinstance(unit, str) and unit.strip() != (row.unit or ""):
            problem = text_problem("Unit of %s" % row.deliverable.name, unit, UNIT_LIMIT)
            if problem:
                problems["targets.%s" % key] = problem
                continue
            row.unit = unit.strip()
        row.save()
        if target_text(row) != before:
            donor_history.log(project_report, "setting", user, label="Target · %s" % row.deliverable.name,
                              before=before, after=target_text(row))


def target_text(row):
    return ("%s %s" % ("" if row.target_value is None else row.target_value, row.unit or "")).strip()


def log_setting_changes(project_report, before, after, user):
    """One history line per setting that is not what it was."""
    def log(label, old, new):
        if old != new:
            donor_history.log(project_report, "setting", user, label=label, before=old, after=new)

    for key, model in (("parameters", WorkProgressParameter), ("indicators", BeneficiaryIndicator)):
        if before[key] != after[key]:
            names = {row.id: row.name for row in model.objects.filter(id__in=before[key] + after[key])}
            log(SETTING_NAMES[key], "; ".join(names.get(i, "?") for i in before[key]),
                "; ".join(names.get(i, "?") for i in after[key]))
    for key in DEFAULT_WORDING:
        log("Wording · %s" % DEFAULT_WORDING[key], before["wording"][key], after["wording"][key])
    for key in sorted(set(before["names"]) | set(after["names"])):
        kind, _, number = key.partition(":")
        model = {"deliverable": Deliverable, "parameter": WorkProgressParameter, "indicator": BeneficiaryIndicator,
                 "location": Slum}[kind]
        name = model.objects.filter(id=number).values_list("name", flat=True).first() or key
        log("Name on the card · %s" % name, before["names"].get(key, ""), after["names"].get(key, ""))


@transaction.atomic
def save_project_settings(project_report, payload, user=None):
    """Saves the clean parts of the payload; returns {field: message} for the parts refused."""
    if not isinstance(payload, dict):
        return {}
    was = project_settings(project_report)
    stored = stored_settings(project_report)
    problems = {}
    if isinstance(payload.get("parameters"), list):
        ids = id_list(payload["parameters"])
        existing = set(WorkProgressParameter.objects.filter(id__in=ids).values_list("id", flat=True))
        ids = [i for i in ids if i in existing]
        if (len(ids) > MOST_COLUMNS and ids != id_list(stored.get("parameters"))
                and project_report.project_locations.count() >= SLUM_ROWS_FROM):
            problems["parameters"] = COLUMNS_PROBLEM % len(ids)
        else:
            stored["parameters"] = ids
    if isinstance(payload.get("indicators"), list):
        ids = id_list(payload["indicators"])
        existing = set(BeneficiaryIndicator.objects.filter(id__in=ids).values_list("id", flat=True))
        if len(ids) > INDICATOR_SLOTS:
            problems["indicators"] = INDICATOR_PROBLEM
        else:
            stored["indicators"] = [i for i in ids if i in existing]
    wording = dict(stored["wording"]) if isinstance(stored.get("wording"), dict) else {}
    save_texts(payload.get("wording"), wording, DEFAULT_WORDING.__contains__, "wording", problems, wording_box)
    stored["wording"] = wording
    names = dict(stored["names"]) if isinstance(stored.get("names"), dict) else {}
    save_texts(payload.get("names"), names, NAME_KEY.match, "names", problems, name_box)
    stored["names"] = names
    save_targets(project_report, payload.get("targets"), problems, user)
    project_report.card_settings = stored
    project_report.save()
    log_setting_changes(project_report, was, project_settings(project_report), user)
    return problems


class StaleDraft(Exception):
    """The month was saved by someone else after this editor last read it."""


def seen_mark(monthly_report):
    return monthly_report.updated_at.isoformat()


def row_label(kind, row):
    return " · ".join(str(getattr(row, name)) for name in ROW_NAMES[kind])


def save_values(monthly_report, typed, problems, user=None, source="editor", reason=""):
    """Writes the clean numbers that differ from what is stored, each with its history line.

    Returns {field key: line} of the numbers changed. Call it inside a transaction."""
    rows = {kind: {str(row.id): row for row in getattr(monthly_report, related).select_related(*ROW_NAMES[kind])}
            for kind, related in VALUE_ROWS.items()}
    changed, events = {}, []
    by_person = source in donor_figures.BY_PEOPLE
    missing = may_be_empty = ()
    if by_person:
        with donor_history.reading(monthly_report):
            missing, may_be_empty = donor_figures.missing_boxes(monthly_report), donor_figures.may_be_empty(monthly_report)
    as_number = number_from_a_card if source in FROM_A_CARD else whole_number
    for key, value in typed.items() if isinstance(typed, dict) else []:
        kind, colon, row_id = str(key).partition(":")
        row = rows.get(kind, {}).get(row_id)
        if row is None:
            continue
        number = as_number(value)
        if number is None and value == "" and key in may_be_empty:
            if key not in missing:
                # Emptied again: it waits for a number, and the records may fill it once they have one.
                events.append(donor_history.build(
                    monthly_report.project_report, "number", user, monthly_report, source=source, field=key,
                    label=row_label(kind, row), before=row.value, after=donor_history.EMPTIED, reason=reason))
                row.value = 0
                row.save(update_fields=["value"])
                changed[key] = donor_figures.line_of(kind, row)
        elif number is None:
            if source in FROM_A_CARD:
                continue
            if str(value).strip() != str(row.value):  # a number saved before the limit stays as it is
                problems[key] = NUMBER_PROBLEM % row_label(kind, row)
        elif row.value != number or key in missing:
            # A 0 typed where the records have nothing is a person's answer, not a gap: it gets its line too.
            events.append(donor_history.build(
                monthly_report.project_report, "number", user, monthly_report, source=source, field=key,
                label=row_label(kind, row), before=donor_history.EMPTIED if key in missing else row.value,
                after=number, reason=reason))
            row.value = number
            row.save(update_fields=["value"])
            changed[key] = donor_figures.line_of(kind, row)
    donor_history.save_all(events)
    return changed


def save_captions(monthly_report, photos, typed, problems, user=None, source="editor"):
    """Writes the captions that changed; returns how many did."""
    changed = 0
    for key, text in typed.items() if isinstance(typed, dict) else []:
        photo = photos.get(str(key))
        if photo is None or not isinstance(text, str):
            continue
        text = text.strip()
        if text == (photo.caption or ""):
            continue
        if len(text) > CAPTION_LIMIT and source not in FROM_A_CARD:
            problems["caption:%s" % key] = LENGTH_PROBLEM % ("Photo caption", CAPTION_LIMIT, len(text))
        else:
            donor_history.log_month(monthly_report, "caption", user, field="caption:%s" % key, label="Photo caption",
                                    before=photo.caption, after=text)
            photo.caption = text
            photo.save(update_fields=["caption"])
            changed += 1
    return changed


def photo_names(photos, order):
    return "; ".join(photos[str(i)].caption or "No caption" for i in order if str(i) in photos)


def save_photo_places(monthly_report, stored, photos, payload, user=None):
    """Photo order and positions from an editor payload, put into `stored`; returns whether either changed."""
    changed = False
    if isinstance(payload.get("photo_order"), list):
        order = [i for i in id_list(payload["photo_order"]) if str(i) in photos]
        now = [photo.id for photo in ordered_photos(monthly_report)]
        if order + [i for i in now if i not in order] != now:
            changed = True
            donor_history.log_month(
                monthly_report, "photo", user, label="Photos put in another order",
                before=photo_names(photos, now), after=photo_names(photos, order + [i for i in now if i not in order]))
        stored["photo_order"] = order
    if isinstance(payload.get("photo_positions"), dict):
        kept = stored.get("photo_positions") if isinstance(stored.get("photo_positions"), dict) else {}
        kept = {key: place for key, place in kept.items() if key in photos and photo_position(place) != CENTRE}
        positions = dict(kept)
        for key, place in payload["photo_positions"].items():
            if str(key) in photos and photo_position(place) != CENTRE:
                positions[str(key)] = place
            else:
                positions.pop(str(key), None)
        if positions != kept:
            changed = True
            shown_at = [str(photo.id) for photo in ordered_photos(monthly_report)]
            for key in sorted(set(kept) | set(positions), key=shown_at.index):
                before, after = kept.get(key, CENTRE), positions.get(key, CENTRE)
                if before != after:
                    donor_history.log_month(
                        monthly_report, "photo", user, field="photo_position:%s" % key,
                        label="Part of photo %d that shows, moved" % (shown_at.index(key) + 1),
                        before="%d%% across, %d%% down" % tuple(before), after="%d%% across, %d%% down" % tuple(after))
        stored["photo_positions"] = positions
    return changed


BLOCK_NAMES = {
    "sa_logo": "Shelter logo", "title": "Title", "month": "Month", "project_bar": "Project bar",
    "donor_details": "Donor details", "donor_logo": "Donor logo", "work_table": "Work table", "remarks": "Remarks",
    "footer": "Footer", "deliverable_name": "Deliverable name", "deliverable_icon": "Deliverable icon",
    "deliverable_value": "Deliverable number", "deliverable_bar": "Deliverable bar",
    "deliverable_percent": "Deliverable per cent", "beneficiary_icon": "Beneficiary icon",
    "beneficiary_text": "Beneficiary text", "photo": "Photo", "caption": "Caption",
}


def block_name(key):
    """A block of the card in words: "Beneficiary text, Individuals Benefited"."""
    block, _, number = key.partition(":")
    name = BLOCK_NAMES.get(block, block)
    if not number:
        return name
    if block in ("photo", "caption"):
        return "%s %s" % (name, number)
    model = Deliverable if block.startswith("deliverable") else BeneficiaryIndicator
    return "%s, %s" % (name, model.objects.filter(id=number).values_list("name", flat=True).first() or number)


def layout_text(layout):
    return "; ".join("%s: %d across, %d down%s" % (block_name(key), place["dx"], place["dy"],
                                                  ", %d%%" % round(place["scale"] * 100) if "scale" in place else "")
                     for key, place in sorted(layout.items())) or "As designed"


def save_layout(monthly_report, stored, raw, user=None):
    """The month's layout, put into `stored`; returns whether it changed what the card shows."""
    before = card_layout(monthly_report, stored)
    stored["layout"] = clean_layout(raw)
    after = card_layout(monthly_report, stored)
    if before == after:
        return False
    donor_history.log_month(monthly_report, "layout", user, field="layout", label="Card layout",
                            before=layout_text(before), after=layout_text(after))
    return True


def card_layout(monthly_report, stored):
    """The month's own layout, else the project's."""
    project = stored_settings(monthly_report.project_report)
    return clean_layout(stored.get("layout")) or clean_layout(project.get("layout"))


def save_draft(monthly_report, payload, seen, user=None, source="editor", reason=""):
    """Saves the clean parts of an editor payload; returns {field: message} for the parts refused.

    A finished month becomes a draft again only when something on it really changed: a save that repeats what is
    stored leaves its status, and the time others compare with, as they were.
    """
    problems = {}
    with transaction.atomic():
        fresh = SponsorProjectMonthlyReportDetails.objects.select_for_update().get(pk=monthly_report.pk)
        if seen != seen_mark(fresh):
            raise StaleDraft
        if isinstance(payload, dict):
            photos = {str(photo.id): photo for photo in fresh.photos.all()}
            stored = stored_settings(fresh)
            numbers = save_values(fresh, payload.get("values"), problems, user, source, reason)
            changed = bool(numbers)
            if numbers:
                donor_figures.untick(fresh, set(numbers.values()), user, "The number on the card was changed")
            changed |= bool(save_captions(fresh, photos, payload.get("captions"), problems, user, source))
            remarks = clean_remarks(payload["remarks"]) if isinstance(payload.get("remarks"), str) else None
            if remarks is not None and remarks != clean_remarks(fresh.remarks):
                problem = "" if source in FROM_A_CARD else remarks_problem(remarks)
                if problem:
                    problems["remarks"] = problem
                else:
                    donor_history.log_month(fresh, "remarks", user, source=source, field="remarks", label="Remarks",
                                            before=fresh.remarks, after=remarks)
                    fresh.remarks = remarks
                    changed = True
            changed |= save_photo_places(fresh, stored, photos, payload, user)
            if isinstance(payload.get("layout"), dict):
                changed |= save_layout(fresh, stored, payload["layout"], user)
            if payload.get("layout_for_project") is True:
                project = fresh.project_report
                old = clean_layout(stored_settings(project).get("layout"))
                new = clean_layout(stored.get("layout"))
                if old != new:
                    project.card_settings = dict(stored_settings(project), layout=new)
                    project.save()
                    donor_history.log(project, "setting", user, label="Layout for every month",
                                      before=layout_text(old), after=layout_text(new))
            if changed:
                if fresh.status == "completed":
                    donor_figures.untick_moved(fresh, user)
                fresh.card_settings = stored
                fresh.status = "draft"
                fresh.save()
    monthly_report.refresh_from_db()
    return problems


def previous_month(monthly_report):
    day = monthly_report.month
    before = date(day.year - 1, 12, 1) if day.month == 1 else date(day.year, day.month - 1, 1)
    return SponsorProjectMonthlyReportDetails.objects.filter(
        project_report=monthly_report.project_report_id, month=before).first()


@donor_history.once
def previous_values(monthly_report):
    """{field key of this month: the same row's value last month}, the hints beside each number."""
    return values_from(monthly_report, previous_month(monthly_report))


def values_from(monthly_report, before):
    """{field key of monthly_report: the value of the matching row in the month `before`}. A number that is missing
    there is no 0 here."""
    if before is None:
        return {}
    with donor_history.reading(before):
        missing = donor_figures.missing_boxes(before)
    goals = {row.deliverable_id: row.value for row in before.deliverable_achievements.all()
             if "deliverable:%d" % row.id not in missing}
    cells = {(row.location_id, row.parameter_id): row.value for row in before.work_progress.all()
             if "work:%d" % row.id not in missing}
    people = {row.indicator_id: row.value for row in before.beneficiary_values.all()
              if "beneficiary:%d" % row.id not in missing}
    hints = {}
    for row in monthly_report.deliverable_achievements.all():
        if row.deliverable_id in goals:
            hints["deliverable:%d" % row.id] = goals[row.deliverable_id]
    for row in monthly_report.work_progress.all():
        if (row.location_id, row.parameter_id) in cells:
            hints["work:%d" % row.id] = cells[(row.location_id, row.parameter_id)]
    for row in monthly_report.beneficiary_values.all():
        if row.indicator_id in people:
            hints["beneficiary:%d" % row.id] = people[row.indicator_id]
    return hints


def editor_data(monthly_report):
    """What the editor page needs: the card, the rows kept off the card, last month's values."""
    project = monthly_report.project_report
    chosen = project_settings(project)
    internal = list(WorkProgressParameter.objects.filter(is_active=True).exclude(id__in=chosen["parameters"])
                    .order_by("name").values_list("id", flat=True))
    slums = card_locations(project, chosen["names"])
    card = card_data(monthly_report)
    internal_rows = card_work(monthly_report, slums, internal, chosen["names"],
                              donor_figures.missing_boxes(monthly_report))["rows"]
    previous = previous_values(monthly_report)
    for item in card["deliverables"]:
        item["previous"] = previous.get("deliverable:%d" % item["id"])
    for item in card["beneficiaries"]:
        item["previous"] = previous.get("beneficiary:%d" % item["id"])
    for row in card["work"]["rows"] + internal_rows:
        for cell in row["cells"]:
            cell["previous"] = previous.get("work:%s" % cell["id"])
    changed_by = donor_history.changed_by(monthly_report)
    gaps = donor_figures.gap_words(monthly_report)
    late = donor_readings_late(monthly_report)
    for item, kind in [(item, "deliverable") for item in card["deliverables"]] + [
            (item, "beneficiary") for item in card["beneficiaries"]] + [
            (cell, "work") for row in card["work"]["rows"] + internal_rows for cell in row["cells"]]:
        item["changed_by"] = changed_by.get("%s:%s" % (kind, item["id"]), "")
        item["gap"] = gaps.get("%s:%s" % (kind, item["id"]), "")
        item["late"] = late.get("%s:%s" % (kind, item["id"]))
        item["key"] = "%s:%s" % (kind, item["id"])
    return {
        "card": card,
        "internal_rows": internal_rows,
        "previous": previous,
        "photos": editor_photos(card),
        "seen": seen_mark(monthly_report),
    }


def editor_slums(places, rows):
    """The editor's work numbers slum by slum, from SLUM_ROWS_FROM slums; below that the parameters are the rows.

    Each box also gets its slum's and parameter's name, so it can be told apart when read out."""
    for row in rows:
        for place, cell in zip(places, row["cells"]):
            cell["place"], cell["row"] = place["name"], row["name"]
    if len(places) < SLUM_ROWS_FROM:
        return []
    return [{"name": place["name"], "cells": [row["cells"][index] for row in rows]}
            for index, place in enumerate(places)]


def editor_photos(card):
    return [{"id": photo["id"], "caption": photo["caption"], "src": photo_url(card["id"], photo["image"])}
            for photo in card["photos"]]


def has_numbers(monthly_report):
    return any(getattr(monthly_report, related).filter(value__gt=0).exists() for related in VALUE_ROWS.values())


def untouched(monthly_report):
    """True while nothing has been entered for the month."""
    if monthly_report.remarks or monthly_report.photos.exists():
        return False
    return not has_numbers(monthly_report)


def source_month(monthly_report):
    """The latest earlier month that has any numbers, or None: where a new month's totals start from."""
    earlier = SponsorProjectMonthlyReportDetails.objects.filter(
        project_report=monthly_report.project_report_id, month__lt=monthly_report.month).order_by("-month")
    return next((before for before in earlier if has_numbers(before)), None)


@transaction.atomic
def carry_forward(monthly_report, user=None):
    """The card's numbers are totals so far, so a month nobody has worked on starts from the latest earlier month that
    has any. This happens once: a second time would mix the totals of two months. The nightly job may have filled some
    boxes from the records already; those stay. Returns that month's label, or "" when nothing was brought forward."""
    if monthly_report.versions.exists():
        return ""
    last = donor_history.last_number_events(monthly_report)
    on_card = donor_figures.fields_of(monthly_report)
    if any(event.source != "records" for event in last.values()):
        return ""
    if last and donor_figures.enabled():
        if any(value and key not in last for cells in on_card.values() for key, value in cells.items()):
            return ""
    elif last or not untouched(monthly_report):
        return ""
    filled = {key for figure in donor_figures.figures_of(monthly_report).values()
              for key in donor_figures.cells_of(figure)}
    before = source_month(monthly_report)
    if before is None:
        return ""
    values = {key: value for key, value in values_from(monthly_report, before).items()
              if key not in filled and key not in last}
    return month_label(before.month) if save_values(monthly_report, values, {}, user, source="earlier") else ""


def state_label(status, number, nothing_entered, to_check=False, changed=0):
    """The words the Donor Report tab and the editor show for a month.

    to_check: the records filled it and the data team still has lines to tick. changed: how many numbers the records
    moved that the data team has not seen yet (donor_readings.late_changes).
    """
    if status == "completed":
        label = "Completed v%d" % number if number else "Completed · no saved version"
        return label + (" · %d number%s changed since" % (changed, "" if changed == 1 else "s") if changed else "")
    if number:
        label = "Draft · v%d in progress" % (number + 1)
    elif to_check:
        label = "Ready to check"
    else:
        label = "Not started" if nothing_entered else "Draft"
    return label + (" · %d change%s to see" % (changed, "" if changed == 1 else "s") if changed else "")


def month_state(monthly_report):
    """(latest version number or None, the words shown for the month)."""
    latest = monthly_report.versions.first()
    number = latest.number if latest else None
    figures = donor_figures.figures_of(monthly_report)
    shown = donor_figures.shown_line_ids(monthly_report.project_report) if figures else ()
    return number, state_label(
        monthly_report.status, number, number is None and untouched(monthly_report),
        any(line in shown and not figure.is_checked and donor_figures.cells_of(figure)
            for line, figure in figures.items()),
        donor_readings_to_see(monthly_report))


def donor_readings_to_see(monthly_report):
    from reports.services import donor_readings

    return donor_readings.to_see(monthly_report)


def donor_readings_late(monthly_report):
    from reports.services import donor_readings

    return donor_readings.late_changes(monthly_report)


def mark_draft(monthly_report, user=None):
    """A change to a finished month starts its next draft, and moves the seen mark."""
    if monthly_report.status == "completed":
        donor_figures.untick_moved(monthly_report, user)
    set_status(monthly_report, "draft")


def set_status(monthly_report, status):
    """Writes only the status and the time: this copy of the month may be older than what others have saved."""
    SponsorProjectMonthlyReportDetails.objects.filter(pk=monthly_report.pk).update(
        status=status, updated_at=timezone.now())
    monthly_report.refresh_from_db()


def upright(upload):
    """The uploaded JPEG or PNG, fully read, turned the way its EXIF says it was taken.

    Raises ValidationError for an image that cannot be decoded or has more than MOST_PIXELS pixels.
    """
    name = getattr(upload, "name", "") or "file"
    try:
        upload.seek(0)
        image = Image.open(upload)
        if image.width * image.height > MOST_PIXELS:
            raise ValidationError("%s: this image is too large (more than %d megapixels)." % (name, MOST_PIXELS // 1000000))
        image.load()
        return ImageOps.exif_transpose(image)
    except ValidationError:
        raise
    except Exception:
        raise ValidationError("%s: this image is damaged and cannot be read." % name)


def lock_seen(monthly_report, seen):
    """The month, locked for this transaction. Raises StaleDraft when it moved since the page that asks last read it;
    `seen` None skips that check."""
    fresh = SponsorProjectMonthlyReportDetails.objects.select_for_update().get(pk=monthly_report.pk)
    if seen is not None and seen != seen_mark(fresh):
        raise StaleDraft
    return fresh


@transaction.atomic
def add_photo(monthly_report, upload, user=None, seen=None):
    """Stores one card photo as an RGB JPEG no larger than PHOTO_SIDE; raises ValidationError when refused."""
    inspect_photo(upload)
    lock_seen(monthly_report, seen)
    count = monthly_report.photos.count()
    if count >= PHOTO_SLOTS:
        raise ValidationError(PHOTO_PROBLEM)
    image = upright(upload)
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        paper = Image.new("RGB", image.size, PHOTO_PAPER)
        paper.paste(image, mask=image.split()[-1])
        image = paper
    else:
        image = image.convert("RGB")
    image.thumbnail((PHOTO_SIDE, PHOTO_SIDE))
    stored = io.BytesIO()
    image.save(stored, "JPEG", quality=85)
    photo = SponsorProjectMonthlyPhoto(monthly_report=monthly_report)
    photo.image.save("photo.jpg", ContentFile(stored.getvalue()))
    donor_history.log_month(monthly_report, "photo", user, label="Photo added",
                            before="%d on the card" % count, after="%d on the card" % (count + 1))
    mark_draft(monthly_report, user)
    return photo


@transaction.atomic
def remove_photo(monthly_report, photo_id, user=None, seen=None):
    """Takes a photo off the month; its file stays, because a finished version may still show it."""
    lock_seen(monthly_report, seen)
    order = [photo.id for photo in ordered_photos(monthly_report)]
    photo_id = int(photo_id)
    caption = monthly_report.photos.filter(id=photo_id).values_list("caption", flat=True).first()
    deleted, by_model = monthly_report.photos.filter(id=photo_id).delete()
    if deleted:
        donor_history.log_month(monthly_report, "photo", user, label="Photo %d removed" % (order.index(photo_id) + 1),
                                before=caption or "No caption")
        mark_draft(monthly_report, user)
    return bool(deleted)


def save_donor_logo(sponsor, upload):
    """Stores the sponsor's logo in its own format (PNG keeps transparency), no larger than LOGO_SIDE."""
    image_format = inspect_photo(upload)
    image = upright(upload)
    if image_format == "JPEG":
        image = image.convert("RGB")
    image.thumbnail((LOGO_SIDE, LOGO_SIDE))
    stored = io.BytesIO()
    image.save(stored, image_format)
    sponsor.logo.save("logo.%s" % ("jpg" if image_format == "JPEG" else "png"), ContentFile(stored.getvalue()))


def bounded(value, low, high, default):
    """value as a number within low…high; the default when it is not a number."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if isinstance(value, bool) or number != number:
        return default
    return max(low, min(high, number))


def clean_layout(raw):
    """Only known blocks, whole-pixel moves within MOVE_LIMIT, sizes within SCALE_LIMITS and only on images."""
    layout = {}
    for key, entry in raw.items() if isinstance(raw, dict) else []:
        if not isinstance(key, str) or not LAYOUT_KEY.match(key) or not isinstance(entry, dict):
            continue
        aside, down = MOVE_LIMITS.get(key.partition(":")[0], (MOVE_LIMIT, MOVE_LIMIT))
        place = {
            "dx": int(round(bounded(entry.get("dx"), -aside, aside, 0))),
            "dy": int(round(bounded(entry.get("dy"), -MOVE_LIMIT, down, 0))),
        }
        scale = round(bounded(entry.get("scale"), SCALE_LIMITS[0], SCALE_LIMITS[1], 1), 2) if SCALED_KEY.match(key) else 1
        if scale != 1:
            place["scale"] = scale
        if place["dx"] or place["dy"] or scale != 1:
            layout[key] = place
    return layout


class NotReady(Exception):
    """The month cannot be finished yet; `problems` lists what is missing."""

    def __init__(self, problems):
        super().__init__("not ready")
        self.problems = problems


def ready_check(monthly_report):
    """What is missing before the month can be finished: [{"message", "open"}], empty when ready.

    `open` says where it is fixed: "settings" (project settings), "admin" (master lists), "photos" or "check" (the
    data team's check).
    """
    card = card_data(monthly_report)
    problems = []
    if not card["project"]["sponsor_name"]:
        problems.append({"message": "This project has no sponsor.", "open": "admin"})
    elif not card["project"]["sponsor_logo"]:
        problems.append({"message": "Add the donor logo.", "open": "settings"})
    for item in card["deliverables"]:
        if not item["target"]:
            problems.append({"message": "%s has no target." % item["name"], "open": "settings"})
        if not item["icon"]:
            problems.append({"message": "%s has no icon." % item["name"], "open": "settings"})
    problems += too_much_on(card)
    if not card["photos"]:
        problems.append({"message": "Add at least one photo.", "open": "photos"})
    for photo in card["photos"]:
        if not photo["caption"].strip():
            problems.append({"message": "Photo %d has no caption." % photo["slot"], "open": "photos"})
    for line, name in donor_figures.unchecked(monthly_report, card):
        problems.append({"message": "%s is not checked yet." % name, "open": "check", "line": line})
    for line, sentence in donor_figures.disagreements(monthly_report, card):
        problems.append({"message": sentence, "open": "check", "line": line})
    return problems


def too_much_on(card):
    """What the card has no room for, however large its page: more rows than fit, and names of the project, the donor
    or the lists that are longer than any box."""
    problems = []
    rows = card["work"]["rows"]
    if len(card["work"]["locations"]) >= SLUM_ROWS_FROM and len(rows) > MOST_COLUMNS:
        problems.append({"message": COLUMNS_PROBLEM % len(rows), "open": "settings", "part": "work"})
    if len(card["deliverables"]) > MOST_DELIVERABLES:
        problems.append({"message": "The card shows at most %d deliverables. This has %d."
                                    % (MOST_DELIVERABLES, len(card["deliverables"])), "open": "settings"})
    for what, name in [("Project", card["project"]["name"]), ("Donor", card["project"]["sponsor_name"])]:
        if len(name) > LONGEST_PROJECT:
            problems.append({"message": "The %s name is too long for the card: at most %d characters. This has %d."
                                        % (what.lower(), LONGEST_PROJECT, len(name)), "open": "admin"})
    for what, items, part in (("Deliverable", card["deliverables"], "deliverables"), ("Work progress row", rows, "work"),
                              ("Beneficiary card", card["beneficiaries"], "beneficiaries"),
                              ("Slum", card["work"]["locations"], "places")):
        for item in items:
            if len(item["name"]) > LONGEST_NAME:
                problems.append({"message": "%s “%s…” is too long for the card. Give it a shorter name on the card."
                                            % (what, item["name"][:30]), "open": "settings", "part": part})
    return problems


def same_card(version, card):
    """True when the month's card shows what the finished version shows. How it is drawn does not count."""
    old = version.snapshot if isinstance(version.snapshot, dict) else {}
    now = json.loads(json.dumps(card))
    return all(old.get(key) == value for key, value in now.items() if key not in ("status", "look", "page"))


def nothing_changed(monthly_report):
    """The latest version when the month is finished and its card is still the same, else None."""
    latest = monthly_report.versions.first()
    if latest is None or monthly_report.status != "completed":
        return None
    return latest if same_card(latest, card_data(monthly_report)) else None


def finish_warnings(monthly_report):
    """What the finish box says without stopping anyone: the numbers that are missing, only partly known, or brought
    forward from a month that changed since."""
    with donor_history.reading(monthly_report):
        return donor_figures.gap_warnings(monthly_report, card_data(monthly_report))


def finish_problems(monthly_report):
    """What the finish box lists when it opens: [] when the month can be finished."""
    with donor_history.reading(monthly_report):
        latest = nothing_changed(monthly_report)
        if latest:
            return [{"message": "Nothing has changed since v%d." % latest.number, "open": "card"}]
        return ready_check(monthly_report)


def version_report_id(monthly_report, number):
    return "%d-v%d" % (monthly_report.id, number)


def finish(monthly_report, user, note, page, drawn=None):
    """Freezes the card as the month's next version and marks the month completed.

    `drawn` is the drawn_mark of the card the person has on screen; StaleDraft when the card is another by now. A
    draft that was changed back to exactly what its last version shows is that version again, not a new one.

    The PDF is made afterwards, by make_version_pdf: the numbers are finished even when the PDF service is down.
    `page` is the page size the editor measured, in per cent of A4; None when the card fits no allowed size.
    """
    problems = []
    with transaction.atomic():
        month = SponsorProjectMonthlyReportDetails.objects.select_for_update().get(pk=monthly_report.pk)
        card = card_data(month)
        if drawn is not None and drawn != drawn_mark(card):
            raise StaleDraft
        problems = finish_problems(month)
        if page_percent(page) is None and not nothing_changed(month):
            problems.append({"message": PAGE_PROBLEM, "open": "card"})
        if not problems:
            latest = month.versions.first()
            if latest and same_card(latest, card) and version_card(latest)["look"] == CARD_LOOK:
                version = latest
                donor_history.log_month(month, "finish", user, version=version.number,
                                        label="Finished as version %d again: nothing differs from it" % version.number)
            else:
                version = SponsorProjectMonthlyReportVersion.objects.create(
                    monthly_report=monthly_report, number=latest.number + 1 if latest else 1,
                    snapshot=dict(card, page=page_percent(page)),
                    note=(note or "").strip()[:255], created_by=user)
                donor_history.log_month(month, "finish", user, version=version.number,
                                        label="Finished as version %d" % version.number, reason=version.note,
                                        after="; ".join(item["message"] for item in finish_warnings(month)))
            set_status(month, "completed")
    if problems:
        donor_history.log_month(monthly_report, "refused", user, label="Finish refused",
                                after="; ".join(problem["message"] for problem in problems))
        raise NotReady(problems)
    monthly_report.refresh_from_db()
    return version


def make_version_pdf(version, user=None):
    """Has the PDF service make a finished version's PDF: donor_pdf.OK, or why there is none."""
    card = version_card(version)
    report_id = version_report_id(version.monthly_report, version.number)
    answer = donor_pdf.make_pdf(
        card_html(card, for_pdf=True), report_id, donor_pdf.file_name(card, "v%d" % version.number))
    donor_history.log_month(
        version.monthly_report, "pdf", user, version=version.number, label="PDF of version %d" % version.number,
        after="Made" if answer == donor_pdf.OK else donor_pdf.MESSAGES[answer])
    return answer


def version_pdf(version, user=None):
    """The version's PDF from the service, made again from the snapshot when the service has none; else None."""
    report_id = version_report_id(version.monthly_report, version.number)
    pdf = donor_pdf.fetch_pdf(report_id)
    if pdf is None and make_version_pdf(version, user) == donor_pdf.OK:
        pdf = donor_pdf.fetch_pdf(report_id)
    return pdf


def versions_without_pdf(monthly_report):
    """Numbers of the versions whose last try at a PDF failed. Versions older than the history count as made."""
    last = {}
    for number, after in monthly_report.card_events.filter(kind="pdf").exclude(version=None).order_by("id").values_list(
            "version", "after"):
        last[number] = after
    return {number for number, after in last.items() if after != "Made"}


def version_card(version):
    """The frozen card of a version; keys an older snapshot lacks are filled so it still draws."""
    snapshot = version.snapshot if isinstance(version.snapshot, dict) else {}
    project = snapshot.get("project") if isinstance(snapshot.get("project"), dict) else {}
    wording = snapshot.get("wording") if isinstance(snapshot.get("wording"), dict) else {}
    work = snapshot.get("work") if isinstance(snapshot.get("work"), dict) else {}
    return {
        "id": version.monthly_report_id,
        "month": snapshot.get("month", ""),
        "status": "completed",
        "look": 2 if snapshot.get("look") == 2 else 1,
        "page": page_percent(snapshot.get("page")) or PAGE_SIZES[0],
        "wording": dict(DEFAULT_WORDING, **wording),
        "project": dict({"id": None, "sponsor_project_id": None, "name": "", "sponsor_name": "", "sponsor_logo": "",
                         "start_month": "", "end_month": ""}, **project),
        "locations": snapshot.get("locations", []),
        "deliverables": snapshot.get("deliverables", []),
        "work": {"locations": work.get("locations", []), "rows": work.get("rows", [])},
        "beneficiaries": snapshot.get("beneficiaries", []),
        "photos": snapshot.get("photos", []),
        "remarks": snapshot.get("remarks", ""),
        "layout": clean_layout(snapshot.get("layout")),
    }


@transaction.atomic
def copy_into_draft(version, user=None):
    """Puts a version's numbers, remarks, captions and layout back into the month's draft. A number the version shows as
    missing is missing again, or keeps what the records have put there since.

    Rows and photos that no longer exist are skipped; photos themselves are not restored.
    """
    card = version_card(version)
    monthly_report = version.monthly_report

    def value_of(item):
        return "" if item.get("missing") else item["value"]

    values = {"deliverable:%s" % item["id"]: value_of(item) for item in card["deliverables"]}
    values.update({"beneficiary:%s" % item["id"]: value_of(item) for item in card["beneficiaries"]})
    for row in card["work"]["rows"]:
        values.update({"work:%s" % cell["id"]: value_of(cell) for cell in row["cells"] if cell.get("id")})
    problems = save_draft(monthly_report, {
        "values": values,
        "captions": {str(photo["id"]): photo["caption"] for photo in card["photos"]},
        "remarks": card["remarks"],
        "layout": card["layout"],
        "photo_order": [photo["id"] for photo in card["photos"]],
    }, seen_mark(monthly_report), user, source="version")
    donor_history.log_month(monthly_report, "copy", user, version=version.number,
                            label="Version %d copied into the draft" % version.number)
    return problems
