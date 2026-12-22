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
GREY_MORE = 11.8                # cm: the grey block on a continued page
OBSERVATION_GAP = 0.1 * PT_PER_CM
SAFETY = 0.98                   # share of the width a line may fill, so rounding never pushes it past the edge

# Text size in pt by section, and how far the grey block may grow before it meets the footer (cm).
SIZES = {"Waste": 7, "Road": 7, "Gutter": 7, "Drainage": 8}
OBSERVATION_SIZES = {"Drainage": 8}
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


def section_sheets(name, section):
    """The page of a section, and the pages it continues on when its answers do not fit the grey block."""
    map_url, photos, answers, title, observation = section_parts(section)
    line = OBSERVATION_SIZES.get(name, 6) * OBSERVATION_LINE
    rows = [table_row(label, value, SIZES.get(name, 6)) for label, value in answers]
    text = break_lines(observation, OBSERVATION_SIZES.get(name, 6), TABLE_WIDTH) if observation else []
    unanswered = sum(1 for _, value in answers if value == "NA")
    sheets = []
    while rows or text or not sheets:
        first = not sheets
        room = ((GREY_LIMITS.get(name, GREY) if first else GREY_MORE) - GREY_PADDING) * PT_PER_CM
        taken, used = [], 0
        # A continued page takes at least one row, or a row taller than a page would never be printed.
        while rows and (used + rows[0][2] <= room or not (first or taken)):
            used += rows[0][2]
            taken.append(rows.pop(0))
        shown = []
        if text and not rows:
            gap = OBSERVATION_GAP if taken else 0
            fits = max(int((room - used - gap) // line) - 1, 0)    # one line is its title
            if fits >= min(len(text), 2):
                shown, text = text[:fits], text[fits:]
                used += gap + line * (1 + len(shown))
        needed = used / PT_PER_CM + GREY_PADDING
        sheets.append({
            "section": name, "first": first, "map": map_url, "photos": photos, "rows": taken,
            "title": title, "observation": shown, "unanswered": unanswered,
            "grey": "%.2f" % (max(GREY, needed) if first else needed),
        })
    return sheets


def factsheet_context(context, for_pdf):
    """What rim_factsheet/factsheet.html needs. for_pdf embeds the font, so the PDF service needs no access to it."""
    return {
        "sheets": [sheet for name, section in context.get("sections", {}).items()
                   for sheet in section_sheets(name, section)],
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
