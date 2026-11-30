"""The donor report card: what it shows and how it is drawn."""

import base64
import io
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

from reports.models import (
    BeneficiaryIndicator,
    SponsorProjectMonthlyPhoto,
    SponsorProjectMonthlyReportDetails,
    SponsorProjectMonthlyReportVersion,
    WorkProgressParameter,
)
from reports.services import donor_pdf
from reports.services.monthly_report_service import format_location
from utils.uploads import inspect_photo
from utils.validators import contains_markup

CARD_TEMPLATE = "reports/donor_report/monthly_report_pdf.html"
SA_LOGO = "images/shelter.png"
PHOTO_SLOTS = 4
INDICATOR_SLOTS = 4
DEFAULT_WORDING = {
    "title": "Monthly Progress Updates",
    "deliverables": "Deliverables Progress",
    "work": "Work Progress",
    "beneficiaries": "Beneficiary Details",
    "locations": "Project Locations",
}


NAME_KEY = re.compile(r"^(deliverable|indicator|parameter|location):[0-9]+$")
TEXT_LIMIT = 80
UNIT_LIMIT = 100
NUMBER_LIMIT = 9999999
MARKUP_PROBLEM = "Text cannot contain < or >."
LENGTH_PROBLEM = "At most %d characters."
NUMBER_PROBLEM = "Whole numbers only."
INDICATOR_PROBLEM = "The card shows at most four."
CAPTION_LIMIT = 60
REMARKS_LIMIT = 1000
CENTRE = [50, 50]
LAYOUT_KEY = re.compile(
    r"^(?:sa_logo|title|month|project_bar|donor_details|donor_logo|work_table|remarks|footer"
    r"|(?:deliverable_name|deliverable_icon|deliverable_value|deliverable_bar|deliverable_percent"
    r"|beneficiary_icon|beneficiary_text):[0-9]+|(?:photo|caption):[1-4])$")
SCALED_KEY = re.compile(r"^(?:sa_logo|donor_logo|(?:deliverable_icon|beneficiary_icon):[0-9]+)$")
MOVE_LIMIT = 40
SCALE_LIMITS = (0.7, 1.3)
PHOTO_SIDE = 1600
MOST_PIXELS = 40000000
LOGO_SIDE = 600
PHOTO_PAPER = (246, 247, 244)
PHOTO_PROBLEM = "The card shows four photos. Remove one first."
VALUE_ROWS = {"deliverable": "deliverable_achievements", "work": "work_progress", "beneficiary": "beneficiary_values"}


def month_label(day):
    return day.strftime("%b %Y") if day else ""


def file_path(field):
    return field.name if field else ""


def percent_of(value, target):
    return round(value * 100 / target) if target else None


def card_data(monthly_report):
    """Everything one month's card shows, as plain data."""
    project = monthly_report.project_report
    sponsor_project = project.sponsor_project
    sponsor = sponsor_project.sponsor
    chosen = project_settings(project)
    names = chosen["names"]
    slums = card_locations(project, names)
    return {
        "id": monthly_report.id,
        "month": month_label(monthly_report.month),
        "status": monthly_report.status,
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
        "deliverables": card_deliverables(monthly_report, names),
        "work": card_work(monthly_report, slums, chosen["parameters"], names),
        "beneficiaries": card_beneficiaries(monthly_report, chosen["indicators"], names),
        "photos": card_photos(monthly_report),
        "remarks": monthly_report.remarks or "",
        "layout": clean_layout(stored_settings(monthly_report).get("layout")) or clean_layout(chosen["layout"]),
    }


def card_locations(project_report, names):
    return [
        {"id": slum.id, "name": names.get("location:%d" % slum.id) or format_location(slum.name)}
        for slum in project_report.project_locations.order_by("id")
    ]


def card_deliverables(monthly_report, names):
    targets = {row.deliverable_id: row for row in monthly_report.project_report.project_deliverables.order_by("id")}
    achieved = {row.deliverable_id: row for row in monthly_report.deliverable_achievements.select_related("deliverable")}
    deliverables = []
    for deliverable_id, target in targets.items():
        row = achieved.get(deliverable_id)
        if row is None:
            continue
        percent = percent_of(row.value, target.target_value)
        deliverables.append({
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
        })
    return deliverables


def card_work(monthly_report, slums, parameter_ids, names):
    cells = {(row.location_id, row.parameter_id): row for row in monthly_report.work_progress.all()}
    parameters = WorkProgressParameter.objects.in_bulk(parameter_ids)
    rows = []
    for parameter_id in parameter_ids:
        found = [cells.get((slum["id"], parameter_id)) for slum in slums]
        if any(found):
            rows.append({
                "parameter_id": parameter_id,
                "name": names.get("parameter:%d" % parameter_id) or parameters[parameter_id].name,
                "cells": [{"id": row.id if row else None, "value": row.value if row else ""} for row in found],
            })
    return {"locations": slums, "rows": rows}


def card_beneficiaries(monthly_report, indicator_ids, names):
    values = {row.indicator_id: row for row in monthly_report.beneficiary_values.select_related("indicator")}
    return [
        {
            "id": values[indicator_id].id,
            "indicator_id": indicator_id,
            "name": names.get("indicator:%d" % indicator_id) or values[indicator_id].indicator.name,
            "icon": file_path(values[indicator_id].indicator.icon),
            "value": values[indicator_id].value,
        }
        for indicator_id in indicator_ids if indicator_id in values
    ]


def card_photos(monthly_report):
    """The first four photos in the order chosen in the editor; photos never ordered follow by id."""
    stored = stored_settings(monthly_report)
    order = id_list(stored.get("photo_order"))
    positions = stored.get("photo_positions") if isinstance(stored.get("photo_positions"), dict) else {}
    photos = sorted(monthly_report.photos.all(),
                    key=lambda photo: (order.index(photo.id) if photo.id in order else len(order), photo.id))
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


def card_html(card, for_pdf=False):
    """The card as one HTML document: images embedded for the PDF, linked for the page."""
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
    return render_to_string(CARD_TEMPLATE, {"card": drawn})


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
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,7}", value.strip()):
        return int(value.strip())
    return None


def id_list(raw):
    """A list of ids as typed by a client: whole numbers only, each once, order kept."""
    ids = []
    for value in raw if isinstance(raw, list) else []:
        if isinstance(value, int) and not isinstance(value, bool) and value not in ids:
            ids.append(value)
    return ids


def text_problem(text, limit=TEXT_LIMIT):
    if contains_markup(text):
        return MARKUP_PROBLEM
    if len(text.strip()) > limit:
        return LENGTH_PROBLEM % limit
    return ""


def stored_settings(row):
    return dict(row.card_settings) if isinstance(row.card_settings, dict) else {}


def project_settings(project_report):
    """What this project's cards show; ids that are gone or inactive are left out.

    A project that has never chosen shows every active parameter and the first four indicators. Once it has
    chosen, only its choice shows, even when that is nothing: an unchosen row must never reach a donor's card.
    """
    stored = stored_settings(project_report)
    active_parameters = list(
        WorkProgressParameter.objects.filter(is_active=True).order_by("name").values_list("id", flat=True))
    active_indicators = list(
        BeneficiaryIndicator.objects.filter(is_active=True).order_by("id").values_list("id", flat=True))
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
        "indicators": ([i for i in indicators if i in active_indicators]
                       if "indicators" in stored else active_indicators)[:INDICATOR_SLOTS],
        "wording": wording,
        "names": {key: text for key, text in names.items() if NAME_KEY.match(str(key)) and isinstance(text, str) and text},
        "layout": stored.get("layout") if isinstance(stored.get("layout"), dict) else {},
    }


def save_texts(typed, kept, allowed, label, problems):
    """Copies allowed, clean texts from typed into kept; an empty text removes the entry."""
    for key, text in typed.items() if isinstance(typed, dict) else []:
        if not allowed(str(key)) or not isinstance(text, str):
            continue
        problem = text_problem(text)
        if problem:
            problems["%s.%s" % (label, key)] = problem
        elif text.strip():
            kept[key] = text.strip()
        else:
            kept.pop(key, None)


def save_targets(project_report, typed, problems):
    rows = {str(row.id): row for row in project_report.project_deliverables.all()}
    for key, entry in typed.items() if isinstance(typed, dict) else []:
        row = rows.get(str(key))
        if row is None or not isinstance(entry, dict):
            continue
        if "target_value" in entry:
            target = entry["target_value"]
            if target in ("", None):
                row.target_value = None
            elif whole_number(target) is None:
                problems["targets.%s" % key] = NUMBER_PROBLEM
                continue
            else:
                row.target_value = whole_number(target)
        unit = entry.get("unit")
        if isinstance(unit, str):
            problem = text_problem(unit, UNIT_LIMIT)
            if problem:
                problems["targets.%s" % key] = problem
                continue
            row.unit = unit.strip()
        row.save()


def save_project_settings(project_report, payload):
    """Saves the clean parts of the payload; returns {field: message} for the parts refused."""
    if not isinstance(payload, dict):
        return {}
    stored = stored_settings(project_report)
    problems = {}
    if isinstance(payload.get("parameters"), list):
        ids = id_list(payload["parameters"])
        existing = set(WorkProgressParameter.objects.filter(id__in=ids).values_list("id", flat=True))
        stored["parameters"] = [i for i in ids if i in existing]
    if isinstance(payload.get("indicators"), list):
        ids = id_list(payload["indicators"])
        existing = set(BeneficiaryIndicator.objects.filter(id__in=ids).values_list("id", flat=True))
        if len(ids) > INDICATOR_SLOTS:
            problems["indicators"] = INDICATOR_PROBLEM
        else:
            stored["indicators"] = [i for i in ids if i in existing]
    wording = stored.get("wording") if isinstance(stored.get("wording"), dict) else {}
    save_texts(payload.get("wording"), wording, DEFAULT_WORDING.__contains__, "wording", problems)
    stored["wording"] = wording
    names = stored.get("names") if isinstance(stored.get("names"), dict) else {}
    save_texts(payload.get("names"), names, NAME_KEY.match, "names", problems)
    stored["names"] = names
    save_targets(project_report, payload.get("targets"), problems)
    project_report.card_settings = stored
    project_report.save()
    return problems


class StaleDraft(Exception):
    """The month was saved by someone else after this editor last read it."""


def seen_mark(monthly_report):
    return monthly_report.updated_at.isoformat()


def save_values(monthly_report, typed, problems):
    rows = {kind: {str(row.id): row for row in getattr(monthly_report, related).all()}
            for kind, related in VALUE_ROWS.items()}
    for key, value in typed.items() if isinstance(typed, dict) else []:
        kind, colon, row_id = str(key).partition(":")
        row = rows.get(kind, {}).get(row_id)
        if row is None:
            continue
        number = whole_number(value)
        if number is None:
            problems[key] = NUMBER_PROBLEM
        elif row.value != number:
            row.value = number
            row.save(update_fields=["value"])


def save_captions(photos, typed, problems):
    for key, text in typed.items() if isinstance(typed, dict) else []:
        photo = photos.get(str(key))
        if photo is None or not isinstance(text, str):
            continue
        if len(text.strip()) > CAPTION_LIMIT:
            problems["caption:%s" % key] = LENGTH_PROBLEM % CAPTION_LIMIT
        else:
            photo.caption = text.strip()
            photo.save(update_fields=["caption"])


def save_draft(monthly_report, payload, seen):
    """Saves the clean parts of an editor payload; returns {field: message} for the parts refused."""
    problems = {}
    with transaction.atomic():
        fresh = SponsorProjectMonthlyReportDetails.objects.select_for_update().get(pk=monthly_report.pk)
        if seen != seen_mark(fresh):
            raise StaleDraft
        if isinstance(payload, dict):
            photos = {str(photo.id): photo for photo in fresh.photos.all()}
            stored = stored_settings(fresh)
            save_values(fresh, payload.get("values"), problems)
            save_captions(photos, payload.get("captions"), problems)
            remarks = payload.get("remarks")
            if isinstance(remarks, str):
                if len(remarks) > REMARKS_LIMIT:
                    problems["remarks"] = LENGTH_PROBLEM % REMARKS_LIMIT
                else:
                    fresh.remarks = remarks
            if isinstance(payload.get("photo_order"), list):
                stored["photo_order"] = [i for i in id_list(payload["photo_order"]) if str(i) in photos]
            if isinstance(payload.get("photo_positions"), dict):
                positions = stored.get("photo_positions") if isinstance(stored.get("photo_positions"), dict) else {}
                positions = {key: place for key, place in positions.items() if key in photos}
                for key, place in payload["photo_positions"].items():
                    if str(key) in photos and photo_position(place) is not CENTRE:
                        positions[str(key)] = place
                    else:
                        positions.pop(str(key), None)
                stored["photo_positions"] = positions
            if isinstance(payload.get("layout"), dict):
                stored["layout"] = clean_layout(payload["layout"])
            if payload.get("layout_for_project") is True:
                project = fresh.project_report
                project.card_settings = dict(stored_settings(project), layout=clean_layout(stored.get("layout")))
                project.save()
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


def previous_values(monthly_report):
    """{field key of this month: the same row's value last month}, the hints beside each number."""
    return values_from(monthly_report, previous_month(monthly_report))


def values_from(monthly_report, before):
    """{field key of monthly_report: the value of the matching row in the month `before`}."""
    if before is None:
        return {}
    goals = {row.deliverable_id: row.value for row in before.deliverable_achievements.all()}
    cells = {(row.location_id, row.parameter_id): row.value for row in before.work_progress.all()}
    people = {row.indicator_id: row.value for row in before.beneficiary_values.all()}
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
    internal_rows = card_work(monthly_report, slums, internal, chosen["names"])["rows"]
    previous = previous_values(monthly_report)
    for item in card["deliverables"]:
        item["previous"] = previous.get("deliverable:%d" % item["id"])
    for item in card["beneficiaries"]:
        item["previous"] = previous.get("beneficiary:%d" % item["id"])
    for row in card["work"]["rows"] + internal_rows:
        for cell in row["cells"]:
            cell["previous"] = previous.get("work:%s" % cell["id"])
    return {
        "card": card,
        "internal_rows": internal_rows,
        "previous": previous,
        "photos": editor_photos(card),
        "seen": seen_mark(monthly_report),
    }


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


def carry_forward(monthly_report):
    """The card's numbers are totals so far, so an untouched month starts from the latest earlier month
    that has any. Returns that month's label, or "" when nothing was brought forward."""
    if monthly_report.versions.exists() or not untouched(monthly_report):
        return ""
    earlier = SponsorProjectMonthlyReportDetails.objects.filter(
        project_report=monthly_report.project_report_id, month__lt=monthly_report.month).order_by("-month")
    for before in earlier:
        if has_numbers(before):
            save_values(monthly_report, values_from(monthly_report, before), {})
            return month_label(before.month)
    return ""


def state_label(status, number, nothing_entered):
    """The words the Donor Report tab and the editor show for a month."""
    if status == "completed":
        return "Completed v%d" % number if number else "Completed · no saved version"
    if number:
        return "Draft · v%d in progress" % (number + 1)
    return "Not started" if nothing_entered else "Draft"


def month_state(monthly_report):
    """(latest version number or None, the words shown for the month)."""
    latest = monthly_report.versions.first()
    number = latest.number if latest else None
    return number, state_label(monthly_report.status, number, number is None and untouched(monthly_report))


def mark_draft(monthly_report):
    """A change to a finished month starts its next draft, and moves the seen mark."""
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


def add_photo(monthly_report, upload):
    """Stores one card photo as an RGB JPEG no larger than PHOTO_SIDE; raises ValidationError when refused."""
    inspect_photo(upload)
    if monthly_report.photos.count() >= PHOTO_SLOTS:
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
    mark_draft(monthly_report)
    return photo


def remove_photo(monthly_report, photo_id):
    """Takes a photo off the month; its file stays, because a finished version may still show it."""
    deleted, by_model = monthly_report.photos.filter(id=photo_id).delete()
    if deleted:
        mark_draft(monthly_report)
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
        place = {
            "dx": int(round(bounded(entry.get("dx"), -MOVE_LIMIT, MOVE_LIMIT, 0))),
            "dy": int(round(bounded(entry.get("dy"), -MOVE_LIMIT, MOVE_LIMIT, 0))),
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


class PdfServiceDown(Exception):
    """The PDF service did not make the PDF, so nothing was finished."""


def ready_check(monthly_report):
    """What is missing before the month can be finished: [{"message", "open"}], empty when ready.

    `open` says where it is fixed: "settings" (project settings), "admin" (master lists) or "photos".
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
    if not card["photos"]:
        problems.append({"message": "Add at least one photo.", "open": "photos"})
    for photo in card["photos"]:
        if not photo["caption"].strip():
            problems.append({"message": "Photo %d has no caption." % photo["slot"], "open": "photos"})
    return problems


def version_report_id(monthly_report, number):
    return "%d-v%d" % (monthly_report.id, number)


def finish(monthly_report, user, note, fits):
    """Freezes the card as the month's next version and has its PDF made; nothing is saved if either fails."""
    latest = monthly_report.versions.first()
    current = SponsorProjectMonthlyReportDetails.objects.values_list("status", flat=True).get(pk=monthly_report.pk)
    if latest and current == "completed":
        raise NotReady([{"message": "Nothing has changed since v%d." % latest.number, "open": "card"}])
    problems = ready_check(monthly_report)
    if not fits:
        problems.append({"message": "The card is longer than one page.", "open": "card"})
    if problems:
        raise NotReady(problems)
    snapshot = card_data(monthly_report)
    number = latest.number + 1 if latest else 1
    sent = donor_pdf.send_to_pdf_service(
        card_html(snapshot, for_pdf=True), version_report_id(monthly_report, number),
        donor_pdf.file_name(snapshot, "v%d" % number))
    if not sent:
        raise PdfServiceDown
    with transaction.atomic():
        version = SponsorProjectMonthlyReportVersion.objects.create(
            monthly_report=monthly_report, number=number, snapshot=snapshot,
            note=(note or "").strip()[:255], created_by=user)
        set_status(monthly_report, "completed")
    return version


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


def copy_into_draft(version):
    """Puts a version's numbers, remarks, captions and layout back into the month's draft.

    Rows and photos that no longer exist are skipped; photos themselves are not restored.
    """
    card = version_card(version)
    monthly_report = version.monthly_report
    values = {"deliverable:%s" % item["id"]: item["value"] for item in card["deliverables"]}
    values.update({"beneficiary:%s" % item["id"]: item["value"] for item in card["beneficiaries"]})
    for row in card["work"]["rows"]:
        values.update({"work:%s" % cell["id"]: cell["value"] for cell in row["cells"] if cell.get("id")})
    save_draft(monthly_report, {
        "values": values,
        "captions": {str(photo["id"]): photo["caption"] for photo in card["photos"]},
        "remarks": card["remarks"],
        "layout": card["layout"],
        "photo_order": [photo["id"] for photo in card["photos"]],
    }, seen_mark(monthly_report))
