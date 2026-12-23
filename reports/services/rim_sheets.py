"""The slum factsheet laid out as pages, once, for both the preview on screen and the PDF.

Every size is fixed here and in partials/sheet_styles.html (cm and pt, line heights included), both sides use the same
font, and the lines are broken here and printed as they are, so a browser and the PDF service cannot wrap differently.
"""

import base64
import functools
import hashlib
import re

from django.contrib.staticfiles import finders
from django.core.cache import caches
from django.templatetags.static import static
from PIL import ImageFont

FONTS = {"regular": "admin/fonts/Roboto-Regular-webfont.woff", "bold": "admin/fonts/Roboto-Bold-webfont.woff"}

PT_PER_CM = 72 / 2.54
LINE = 1.17                     # line-height of the sheet; observations use OBSERVATION_LINE
OBSERVATION_LINE = 1.2
ROW_EXTRA = 2.25                # pt: 1px padding above and below a row, and its 1px border
TABLE_WIDTH = 13.3 * PT_PER_CM
LABEL_SHARE = 0.45
CELL_SIDES = 2.25               # pt: 1px padding on both sides, and a border
GREY = 5.5                      # cm: the grey block as designed
GREY_PADDING = 0.2              # cm, above and below together
OBSERVATION_GAP = 0.1 * PT_PER_CM
SAFETY = 0.98                   # share of the width a line may fill, so rounding never pushes it past the edge

# Text size in pt by section as designed, the smallest a full section is brought down to, and how far the grey block may grow before it meets the footer (cm).
SIZES = {"Waste": 7, "Road": 7, "Gutter": 7, "Drainage": 8}
OBSERVATION_SIZES = {"Drainage": 8}
SMALLEST = 6
GREY_LIMITS = {"General": 5.9, "Toilet": 5.9}


@functools.lru_cache(maxsize=None)
def font(weight):
    return ImageFont.truetype(finders.find(FONTS[weight]), 1000)


@functools.lru_cache(maxsize=None)
def embedded_font(weight):
    with open(finders.find(FONTS[weight]), "rb") as handle:
        return "data:font/woff;base64," + base64.b64encode(handle.read()).decode("ascii")


@functools.lru_cache(maxsize=20000)
def text_width(text, weight):
    """Width of the text at size 1. A letter the font lacks is drawn by another font and counted at the average width."""
    return font(weight).getlength(text) / 1000


def cut_word(word, room, weight):
    """A word wider than a line, in pieces that fit."""
    pieces = [""]
    for letter in word:
        if pieces[-1] and text_width(pieces[-1] + letter, weight) > room:
            pieces.append("")
        pieces[-1] += letter
    return pieces


def break_lines(text, size, width, weight="regular"):
    """The text as the lines it takes in a box of that width (pt)."""
    room = width * SAFETY / size
    space = text_width(" ", weight)
    lines, used = [""], 0
    for word in str(text).split():
        for piece in [word] if text_width(word, weight) <= room else cut_word(word, room, weight):
            wide = text_width(piece, weight)
            if lines[-1] and used + space + wide > room:
                lines.append("")
            used = used + space + wide if lines[-1] else wide
            lines[-1] = "%s %s" % (lines[-1], piece) if lines[-1] else piece
    return lines


def table_row(label, value, size):
    """(lines of the label, lines of the value, height in pt)"""
    left = break_lines(label, size, TABLE_WIDTH * LABEL_SHARE - CELL_SIDES, "bold")
    right = break_lines(value, size, TABLE_WIDTH * (1 - LABEL_SHARE) - CELL_SIDES)
    return left, right, max(len(left), len(right)) * size * LINE + ROW_EXTRA


def is_picture(label):
    return "_bottom" in label or "Photo1" in label or "Photo2" in label


def section_parts(section):
    """(map, photos, table rows, observation title, observation) of one section of map_rim_data."""
    fields = list(section["fields"].items())
    meta = section["meta"]
    photos = [
        next((value for label, value in fields[1:] if slot in label or photo in label), None) if ok else None
        for ok, slot, photo in ((meta.get("img1_ok"), "_bottom1", "Photo1"), (meta.get("img2_ok"), "_bottom2", "Photo2"))
    ]
    rows, title, observation = [], "", ""
    for label, value in fields[1:]:
        if "_observation" in label:
            title, observation = label.replace("_observation", "").upper(), value
        elif not is_picture(label):
            rows.append((label, value))
    return (fields[0][1] if meta.get("map_ok") else None), [p for p in photos if p], rows, title, observation


def laid_out(name, parts, size, small):
    """The page of a section with its table at `size` and its observation at `small` (pt).

    Text that does not fit the grey block is not printed: it is returned as "over", for the viewer to show staff,
    and the printed text ends in "...".
    """
    map_url, photos, answers, title, observation = parts
    line = small * OBSERVATION_LINE
    room = (GREY_LIMITS.get(name, GREY) - GREY_PADDING) * PT_PER_CM
    rows, used, over = [], 0, []
    for label, value in answers:
        row = table_row(label, value, size)
        if used + row[2] <= room and not over:
            rows.append(row)
            used += row[2]
        else:
            over.append("%s: %s" % (label, value))

    text = break_lines(observation, small, TABLE_WIDTH) if observation else []
    fits = 0 if over else max(int((room - used - OBSERVATION_GAP) // line) - 1, 0)      # one line is its title
    shown, cut = text[:fits], text[fits:]
    if cut:
        over.append(" ".join(cut))
        if shown:
            shown[-1] += "\u2026"
    if shown:
        used += OBSERVATION_GAP + line * (1 + len(shown))
    return {
        "section": name, "map": map_url, "photos": photos, "rows": rows, "title": title, "observation": shown,
        "over": "\n".join(over), "unanswered": sum(1 for _, value in answers if value == "NA"),
        "grey": "%.2f" % max(GREY, used / PT_PER_CM + GREY_PADDING),
        "size": "%g" % size, "small": "%g" % small,
    }


def section_sheet(name, section):
    """The one page of a section. When it is too full its text gets smaller, half a point at a time, down to SMALLEST."""
    parts = section_parts(section)
    size, small = SIZES.get(name, SMALLEST), OBSERVATION_SIZES.get(name, SMALLEST)
    sheet = laid_out(name, parts, size, small)
    while sheet["over"] and max(size, small) > SMALLEST:
        size, small = max(size - 0.5, SMALLEST), max(small - 0.5, SMALLEST)
        sheet = laid_out(name, parts, size, small)
    return sheet


AVNI_PICTURES = "https://s3.ap-south-1.amazonaws.com/"


def factsheet_context(context, for_pdf, images_url=None):
    """What rim_factsheet/factsheet.html needs. for_pdf embeds the font, so the PDF service needs no access to it.

    images_url is the preview's: the AVNI pictures are drawn as empty boxes (data-raw) and viewer.js fills them from it.
    """
    sheets = [section_sheet(name, section) for name, section in context.get("sections", {}).items()]
    return {
        "images_url": images_url,
        "pending": {url for sheet in sheets for url in [sheet["map"]] + sheet["photos"]
                    if images_url and url and url.startswith(AVNI_PICTURES)},
        "sheets": sheets,
        "meta_data": context.get("meta_data", {}),
        "version": context.get("version"),
        "on_screen": not for_pdf,
        "fonts": {weight: embedded_font(weight) if for_pdf else static(path) for weight, path in FONTS.items()},
    }


# ---------------------------------------------------------------- is the stored PDF still the one on screen?

def fingerprint(html):
    """Changes when the factsheet does; picture links are signed afresh on every fetch, so their query is left out."""
    return hashlib.sha1(re.sub(r'(src="https?://[^"?]+)\?[^"]*', r"\1", html).encode("utf-8")).hexdigest()


def pdf_is_current(report_id, html):
    return caches["rim_pdf"].get(report_id) == fingerprint(html)


def remember_pdf(report_id, html):
    caches["rim_pdf"].set(report_id, fingerprint(html))
