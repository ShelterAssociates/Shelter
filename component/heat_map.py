"""Heat map layers: pin an exported map image to the city and read its classes back per area.

A heat map arrives as a classified map image (one flat colour per class, white outside the
city) plus a copy of it with a dot drawn on each control point, and a spreadsheet giving each
point's latitude and longitude. `build_overlay` finds the dots, fits the image to the points,
warps it onto a north-up latitude/longitude grid, and keeps only pixels of the legend colours,
so the map can show it as a Leaflet image overlay and `class_counts` can read which class
covers any slum or ward.
"""

import itertools
import math
import os
import re

import numpy as np
from PIL import Image, ImageDraw

OVERLAY_MAX_WIDTH = 2400
MARK_SCALE = 4
MARK_MIN_DIFFERENCE = 120
MARK_MIN_PIXELS = 40
MAX_FIT_ERROR_M = 30.0
CLASS_MAX_DISTANCE = 90
BACKGROUND = 255
METRES_PER_DEGREE = 111320.0

DMS = re.compile(r"(-?\d+(?:\.\d+)?)\D+(\d+(?:\.\d+)?)\D+(\d+(?:\.\d+)?)[^0-9NSEW]*([NSEW])?", re.IGNORECASE)


class HeatMapError(Exception):
    """A heat map upload that cannot be pinned or read; the message is shown to staff."""


def parse_coordinate(value):
    """16°43'23.56"N, 74.4493 or -74.4493 -> decimal degrees."""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    try:
        return float(text)
    except ValueError:
        pass
    match = DMS.search(text)
    if not match:
        raise HeatMapError("Could not read the coordinate '{}'.".format(text))
    degrees, minutes, seconds, hemisphere = match.groups()
    result = abs(float(degrees)) + float(minutes) / 60 + float(seconds) / 3600
    if float(degrees) < 0 or (hemisphere or "").upper() in ("S", "W"):
        result = -result
    return result


def read_points(upload):
    """Rows of (lat, lng) from the first sheet: the header row names a Lat and a Long column."""
    from openpyxl import load_workbook

    upload.seek(0)
    sheet = load_workbook(upload, read_only=True, data_only=True).worksheets[0]
    points, lat_col, lng_col = [], None, None
    for row in sheet.iter_rows(values_only=True):
        cells = [str(cell or "").strip().lower() for cell in row]
        if lat_col is None:
            lat_col = next((i for i, c in enumerate(cells) if c.startswith("lat")), None)
            lng_col = next((i for i, c in enumerate(cells) if c.startswith(("lon", "lng"))), None)
            if lat_col is None or lng_col is None:
                lat_col = None
            continue
        if row[lat_col] in (None, "") or row[lng_col] in (None, ""):
            continue
        points.append((parse_coordinate(row[lat_col]), parse_coordinate(row[lng_col])))
    upload.seek(0)
    if lat_col is None:
        raise HeatMapError("The points sheet needs a header row with Lat and Long columns.")
    if len(points) < 3:
        raise HeatMapError("The points sheet needs at least 3 points; it has {}.".format(len(points)))
    return points


def open_image(source):
    image = Image.open(source)
    image.load()
    return image.convert("RGB")


def find_marks(marked, count, colours):
    """Centres (col, row) of the `count` largest strongly coloured spots that are not a class colour.

    The points image can be any year's map from the same export: the dots are found by their own
    colour, not by comparing it with the heat map image.
    """
    from scipy import ndimage

    small = (max(1, marked.width // MARK_SCALE), max(1, marked.height // MARK_SCALE))
    pixels = np.asarray(marked.resize(small, Image.NEAREST), dtype=np.int16)
    palette = np.array([rgb_of(c) for c in colours], dtype=np.int16)
    distance = np.abs(pixels[:, :, None, :] - palette[None, None, :, :]).sum(axis=3).min(axis=2)
    saturation = pixels.max(axis=2) - pixels.min(axis=2)
    spots = (distance > MARK_MIN_DIFFERENCE) & (saturation > 100)
    labels, found = ndimage.label(spots)
    if not found:
        raise HeatMapError("No marked points were found on the points image.")
    sizes = ndimage.sum(spots, labels, range(1, found + 1))
    biggest = [i + 1 for i in np.argsort(sizes)[::-1][:count] if sizes[i] >= MARK_MIN_PIXELS]
    if len(biggest) < count:
        raise HeatMapError(
            "Found {} marked points on the points image but the sheet lists {}.".format(len(biggest), count)
        )
    centres = ndimage.center_of_mass(spots, labels, biggest)
    scale_x, scale_y = marked.width / small[0], marked.height / small[1]
    return [((col + 0.5) * scale_x, (row + 0.5) * scale_y) for row, col in centres]


def fit(marks, points):
    """Affine pixel -> (lng, lat) through the points, trying every pairing of marks to points.

    Returns (lng_coefficients, lat_coefficients, worst error in metres).
    """
    lat = np.array([p[0] for p in points])
    lng = np.array([p[1] for p in points])
    metres_x = METRES_PER_DEGREE * math.cos(math.radians(lat.mean()))
    best = None
    for order in itertools.permutations(marks):
        pixels = np.array([[col, row, 1.0] for col, row in order])
        lng_coef = np.linalg.lstsq(pixels, lng, rcond=None)[0]
        lat_coef = np.linalg.lstsq(pixels, lat, rcond=None)[0]
        error = np.hypot((pixels @ lng_coef - lng) * metres_x, (pixels @ lat_coef - lat) * METRES_PER_DEGREE)
        if best is None or error.max() < best[2]:
            best = (lng_coef, lat_coef, float(error.max()))
    if best[2] > MAX_FIT_ERROR_M:
        raise HeatMapError(
            "The points do not line up with the marks on the image (off by {:.0f} m). "
            "Check the sheet's coordinates and that each point is marked.".format(best[2])
        )
    return best


def bounds_of(size, lng_coef, lat_coef):
    """(west, south, east, north) of the image's four corners."""
    corners = np.array([[0, 0, 1], [size[0], 0, 1], [0, size[1], 1], [size[0], size[1], 1]], dtype=float)
    lngs, lats = corners @ lng_coef, corners @ lat_coef
    return float(lngs.min()), float(lats.min()), float(lngs.max()), float(lats.max())


def warp(image, lng_coef, lat_coef, bounds, max_width=OVERLAY_MAX_WIDTH):
    """The image resampled onto a north-up lat/lng grid covering `bounds` (nearest pixel, no blending)."""
    west, south, east, north = bounds
    mid_lat = math.radians((south + north) / 2)
    aspect = ((north - south) * METRES_PER_DEGREE) / ((east - west) * METRES_PER_DEGREE * math.cos(mid_lat))
    width = min(max_width, image.width)
    height = max(1, int(round(width * aspect)))
    step_lng, step_lat = (east - west) / width, (north - south) / height
    forward = np.array([lng_coef, lat_coef])
    inverse = np.linalg.inv(np.vstack([forward, [0, 0, 1]]))[:2]
    # output (u, v) -> (lng, lat) = (west + u*step_lng, north - v*step_lat) -> input pixel
    to_lng_lat = np.array([[step_lng, 0, west], [0, -step_lat, north], [0, 0, 1]])
    data = (inverse @ to_lng_lat).ravel()[:6]
    return image.transform((width, height), Image.AFFINE, tuple(data), resample=Image.NEAREST, fillcolor=(255, 255, 255))


def hex_colour(rgb):
    return "#{:02x}{:02x}{:02x}".format(*[int(round(c)) for c in rgb])


def rgb_of(colour):
    colour = colour.lstrip("#")
    return tuple(int(colour[i:i + 2], 16) for i in (0, 2, 4))


def warmth(rgb):
    """Sort key putting blue first and red last, the order of a cool-to-hot palette."""
    r, g, b = [c / 255.0 for c in rgb]
    high, low = max(r, g, b), min(r, g, b)
    if high == low:
        return 0.0
    if high == r:
        hue = ((g - b) / (high - low)) % 6
    elif high == g:
        hue = (b - r) / (high - low) + 2
    else:
        hue = (r - g) / (high - low) + 4
    hue *= 60
    if hue > 300:
        hue -= 360
    return -hue


def detect_colours(image, min_share=0.004, merge_distance=48):
    """The flat class colours of a classified map, coolest first."""
    pixels = np.asarray(image, dtype=np.int16).reshape(-1, 3)
    high, low = pixels.max(axis=1), pixels.min(axis=1)
    pixels = pixels[(low < 235) & (high > 80) & (high - low > 30)]
    if not len(pixels):
        raise HeatMapError("No coloured classes were found on the heat map image.")
    bins = (pixels // 16).astype(np.int32)
    keys = bins[:, 0] * 256 + bins[:, 1] * 16 + bins[:, 2]
    values, counts = np.unique(keys, return_counts=True)
    colours = []
    for key in values[np.argsort(counts)[::-1]]:
        count = counts[values == key][0]
        if count < min_share * len(pixels):
            break
        mean = pixels[keys == key].mean(axis=0)
        if all(np.abs(mean - np.array(c)).sum() > merge_distance for c in colours):
            colours.append(tuple(mean))
    return [hex_colour(c) for c in sorted(colours, key=warmth)]


def classify(image, colours):
    """Palette image: pixel value = index of the nearest class colour, BACKGROUND where none is close."""
    pixels = np.asarray(image, dtype=np.int16)
    palette = np.array([rgb_of(c) for c in colours], dtype=np.int16)
    index = np.empty(pixels.shape[:2], dtype=np.uint8)
    for top in range(0, pixels.shape[0], 256):
        block = pixels[top:top + 256]
        distance = np.abs(block[:, :, None, :] - palette[None, None, :, :]).sum(axis=3)
        rows = distance.argmin(axis=2).astype(np.uint8)
        white = (block.min(axis=2) > 235) & (block.max(axis=2) - block.min(axis=2) < 25)
        rows[(distance.min(axis=2) > CLASS_MAX_DISTANCE) | white] = BACKGROUND
        index[top:top + 256] = rows
    result = Image.fromarray(index, mode="P")
    flat = [channel for colour in colours for channel in rgb_of(colour)]
    result.putpalette(flat + [255, 255, 255] * (256 - len(colours)))
    result.info["transparency"] = BACKGROUND
    return result


def build_overlay(plain_source, marked_source, points, colours=None):
    """Returns (overlay palette image, bounds, worst fit error in metres, class colours coolest first)."""
    plain = open_image(plain_source)
    marked = open_image(marked_source)
    if plain.size != marked.size:
        raise HeatMapError("The points image must be the same size as the heat map image.")
    colours = colours or detect_colours(plain.resize((plain.width // MARK_SCALE, plain.height // MARK_SCALE), Image.NEAREST))
    marks = find_marks(marked, len(points), colours)
    lng_coef, lat_coef, error = fit(marks, points)
    bounds = bounds_of(plain.size, lng_coef, lat_coef)
    warped = warp(plain, lng_coef, lat_coef, bounds)
    return classify(warped, colours), bounds, error, colours


def save_png(image, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    image.save(path, format="PNG", optimize=True, transparency=BACKGROUND)


def load_classes(path):
    """The overlay as an array of class indices (BACKGROUND outside every class)."""
    return np.asarray(Image.open(path))


def class_counts(classes, bounds, polygon, class_total):
    """Pixels of each class inside a GEOS polygon; the centre pixel's class when the polygon is smaller than a pixel."""
    west, south, east, north = bounds
    height, width = classes.shape
    to_px = lambda lng, lat: ((lng - west) / (east - west) * width, (north - lat) / (north - south) * height)
    counts = [0] * class_total
    parts = [polygon] if polygon.geom_type == "Polygon" else list(polygon)
    for part in parts:
        outline = [to_px(x, y) for x, y in part[0].coords]
        xs, ys = [p[0] for p in outline], [p[1] for p in outline]
        left, top = max(0, int(min(xs))), max(0, int(min(ys)))
        right, bottom = min(width, int(math.ceil(max(xs))) + 1), min(height, int(math.ceil(max(ys))) + 1)
        if right <= left or bottom <= top:
            continue
        mask = Image.new("L", (right - left, bottom - top), 0)
        draw = ImageDraw.Draw(mask)
        draw.polygon([(x - left, y - top) for x, y in outline], fill=1)
        for hole in list(part)[1:]:
            draw.polygon([(x - left, y - top) for x, y in (to_px(*c) for c in hole.coords)], fill=0)
        inside = classes[top:bottom, left:right][np.asarray(mask, dtype=bool)]
        for value, count in zip(*np.unique(inside, return_counts=True)):
            if value < class_total:
                counts[int(value)] += int(count)
    if not sum(counts):
        col, row = to_px(polygon.centroid.x, polygon.centroid.y)
        if 0 <= int(row) < height and 0 <= int(col) < width:
            value = int(classes[int(row), int(col)])
            if value < class_total:
                counts[value] = 1
    return counts
