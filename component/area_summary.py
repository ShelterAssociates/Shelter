"""Area summary for the public map's right panel: the city, an admin ward or an electoral ward.

Every figure is a total of what the public slum panel shows to a signed-out visitor
(`views.get_component`), so an area always equals the sum of its slums. Slums are grouped by
their ward when the summary is asked for, so a redrawn or renamed ward shows up at once; only
each slum's own figures are cached (`SLUM_TTL`, refreshed in the background when stale).
"""

import datetime
import hashlib
import json
import logging
import threading
from collections import OrderedDict, defaultdict

from django.contrib.auth.models import AnonymousUser
from django.db import close_old_connections, connection
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.test import RequestFactory
from django.utils import timezone
from django.views.decorators.http import require_GET

from graphs.models import HouseholdData
from master.models import AdministrativeWard, City, ElectoralWard, Slum

from . import heat_map, views
from .get_component_api import _is_expired, _read_cache, _write_cache
from .models import AreaSummarySetting, HeatMapLayer, Metadata, Section

logger = logging.getLogger(__name__)

SLUM_TTL = datetime.timedelta(hours=24)
CACHE_VERSION = 1
SKIP_STATUSES = ("inactive", "sra", "road_widening")
MIN_ANSWERED = 0.5
STANDS_OUT = 1.5
MIN_AFFECTED = {"households": 50, "m": 500, "ha": 2}
MIN_CHILDREN = 4
MAX_INSIGHTS = 3
RANK_ROWS = 5
OLD_YEARS = 5
HOT_CLASSES = 2

SANITATION = "Status of sanitation (pre SBM)"
WATER_USE = "Households Using Water Sources"
WASTE = "Facility of solid waste collection"
HOUSE_TYPE = "Type of structure of the house"
OWNERSHIP = "Ownership status of structure"
OCCUPANCY = "Type of structure occupancy"
CONSENT_NOT_GIVEN = "Occupied house (Consent not given for data collection)"  # lived in, but nothing was asked
ELECTRICITY = "Electricity information"
GENERAL = "General information"

OWN_TOILET = ("Own toilet", "SBM Toilets", "Individual Toilet  Available")
BLOCK_USERS = ("Use CTB", "Non-functional, hence CTB", "Use CTB of neighbouring slum", "Houses using public toilet outside slum")
SANITATION_NOT_ANSWERS = ("Data Not Available Sanitation", "All defecate in open")
OWN_TAP = ("HH's using Individual connection", "HH's using  Pipeline - Household tap")
OPEN_DUMPING = ("HH's using  Open space", "Along/Inside canal", "Inside gutter", "Roadside", "Along/Inside lake")
DOOR_TO_DOOR = ("HH's using Door to door waste collection",)
TOILET_BLOCKS = ("Community toilet block", "Group Toilet", "Public toilet outside slum")
WATER_POINTS = (
    "Location of the Water standposts", "Location of the Hand Pumps", "Location of the Wells",
    "Location of the Water tanks", "Location of the Borewells", "Location of Hand Pump Govt",
    "Location of the Borewell Govt",
)
PUCCA_ROADS = ("Coba road", "Farshi", "Paving block", "Concrete road", "Dambar road", "Cement/Concrete", "Interlocking")
KUTCHA_ROADS = ("Kutcha road", "Kharanja")
CLOSED_DRAINS = (
    "Existing Drainage Line", "New drainage line under SBM", "Closed gutter", "Drainage line 6inch",
    "Drainage line 8inch", "Drainage line 10inch", "Drainage line 12inch", "Drainage line 18inch",
    "Drainage line 24inch", "Drainage line 36inch", "Location of Pucca Closed Nali (Gutter)",
)
OPEN_DRAINS = ("Open Gutter", "Location of Kutcha Open Nali (Gutter)", "Location of Pucca Open Nali (Gutter)")
GARBAGE_BINS = ("Location of the Garbage bins",)
LIGHT_POLES = ("Location of the Light pole", "Location of the Supply Cum Light Pole")
SHOPS = ("Shops",)
CLASSIFICATION = "Classification of the structure"


class Layers(object):
    """One slum's public panel layers: {section: {name: [value, unit, type]}}."""

    def __init__(self, layers):
        self.layers = layers

    def get(self, section, names):
        items = self.layers.get(section, {})
        return sum(items[name][0] for name in names if name in items)

    def total(self, section, exclude=()):
        """Household answers in a section; map layers filed under the same section are left out."""
        return sum(v[0] for name, v in self.layers.get(section, {}).items() if v[1] == "households" and name not in exclude)

    def named(self, names):
        return sum(items[name][0] for items in self.layers.values() for name in names if name in items)


def sanitation_answers(l):
    return l.total(SANITATION, SANITATION_NOT_ANSWERS)


def waste_answers(l):
    return l.total(WASTE, ("Data Not Available Waste",))


# key: (label shown, unit of the count, source, numerator, denominator). Denominators are answers,
# so a slum only enters a rate when at least MIN_ANSWERED of its occupied houses answered.
MEASURES = OrderedDict([
    ("no_own_toilet", ("Households without their own toilet", "households", "survey",
                       lambda l: sanitation_answers(l) - l.get(SANITATION, OWN_TOILET), sanitation_answers)),
    ("toilet_block", ("Households using a toilet block", "households", "survey",
                      lambda l: l.get(SANITATION, BLOCK_USERS), sanitation_answers)),
    ("open_defecation", ("Households where everyone defecates in the open", "households", "survey",
                         lambda l: l.get(SANITATION, ("All defecate in open",)), sanitation_answers)),
    ("no_tap", ("Households without their own tap", "households", "survey",
                lambda l: l.total(WATER_USE) - l.get(WATER_USE, OWN_TAP), lambda l: l.total(WATER_USE))),
    ("open_dumping", ("Households dumping waste in the open, a gutter or a canal", "households", "survey",
                      lambda l: l.get(WASTE, OPEN_DUMPING), waste_answers)),
    ("kutcha_house", ("Households in kutcha houses", "households", "survey",
                      lambda l: l.get(HOUSE_TYPE, ("Kutcha",)), lambda l: l.total(HOUSE_TYPE))),
    ("no_electricity", ("Houses without an electricity connection", "households", "survey",
                        lambda l: l.get(ELECTRICITY, ("Houses with no electricity connection",)), lambda l: l.total(ELECTRICITY))),
    ("unpaved", ("Road length that is unpaved", "m", "map",
                 lambda l: l.named(KUTCHA_ROADS), lambda l: l.named(KUTCHA_ROADS + PUCCA_ROADS))),
    ("open_drain", ("Drain length that is an open gutter", "m", "map",
                    lambda l: l.named(OPEN_DRAINS), lambda l: l.named(OPEN_DRAINS + CLOSED_DRAINS))),
])
HOT_LAND = "hot_land"


def occupied(l):
    return l.get(OCCUPANCY, ("Occupied house",))


def counts_toward_rate(l, unit, den):
    if den <= 0:
        return False
    if unit != "households":
        return True
    houses = occupied(l)
    return houses == 0 or den >= MIN_ANSWERED * houses


# Key numbers: (label, kind, numerator, denominator, which slums count). kind "share" is a %,
# "per" a ratio, "per100" a ratio x 100, "count" a plain total over every slum.
KEY_NUMBERS = OrderedDict([
    ("own_toilet", ("Own toilet", "share", lambda l: l.get(SANITATION, OWN_TOILET), sanitation_answers, None)),
    ("per_block", ("Households per toilet block", "per", lambda l: l.get(SANITATION, BLOCK_USERS),
                   lambda l: l.named(TOILET_BLOCKS), lambda l: l.named(TOILET_BLOCKS) > 0 and sanitation_answers(l) > 0)),
    ("own_tap", ("Own tap", "share", lambda l: l.get(WATER_USE, OWN_TAP), lambda l: l.total(WATER_USE), None)),
    ("per_point", ("No-tap households per water point", "per", lambda l: l.total(WATER_USE) - l.get(WATER_USE, OWN_TAP),
                   lambda l: l.named(WATER_POINTS), lambda l: l.named(WATER_POINTS) > 0 and l.total(WATER_USE) > 0)),
    ("d2d", ("Door-to-door waste pickup", "share", lambda l: l.get(WASTE, DOOR_TO_DOOR), waste_answers, None)),
    ("per_bin", ("Houses per garbage bin", "per", lambda l: l.named(("Structure",)), lambda l: l.named(GARBAGE_BINS),
                 lambda l: l.named(GARBAGE_BINS) > 0 and l.named(("Structure",)) > 0)),
    ("tenants", ("Tenants", "share", lambda l: l.get(OWNERSHIP, ("Tenant",)), lambda l: l.get(OWNERSHIP, ("Own house", "Tenant")), None)),
    ("locked", ("Locked or empty houses", "share", lambda l: l.get(OCCUPANCY, ("Locked house", "Unoccupied house")),
                lambda l: l.get(OCCUPANCY, ("Locked house", "Unoccupied house", "Occupied house", CONSENT_NOT_GIVEN)), None)),
    ("electricity", ("Electricity connection", "share", lambda l: l.get(ELECTRICITY, ("Houses with electricity connection",)),
                     lambda l: l.total(ELECTRICITY), None)),
    ("poles", ("Light poles per 100 houses", "per100", lambda l: l.named(LIGHT_POLES), lambda l: l.named(("Structure",)),
               lambda l: l.named(LIGHT_POLES) > 0 and l.named(("Structure",)) > 0)),
    ("shops", ("Shops on the map", "count", lambda l: l.named(SHOPS) + l.get(CLASSIFICATION, ("Shop",)), None, None)),
])


# ── one slum's figures ─────────────────────────────────────────────────────

def hidden_layers():
    """(section, name) of login-only layers, never counted even when the panel serves them."""
    return set(Metadata.objects.filter(authenticate=True).values_list("section__name", "name"))


def layer_value(item):
    if item.get("type") == "F":
        return len(item.get("child") or []), "households"
    metric = item.get("metric") or {}
    if metric.get("unit") in ("m", "km"):
        try:
            return float(metric["value"]) * (1000 if metric["unit"] == "km" else 1), "m"
        except (TypeError, ValueError):
            pass
    return item.get("child_count", len(item.get("child") or [])), "count"


def panel_layers(slum_id, hidden):
    request = RequestFactory().get("/component/get_component/{}".format(slum_id), {"geom": "panel"})
    request.user = AnonymousUser()
    payload = json.loads(views.get_component(request, slum_id).content)
    layers = {}
    for section, items in payload.items():
        if not isinstance(items, dict):
            continue
        for name, item in items.items():
            if isinstance(item, dict) and item.get("type") in ("C", "F") and (section, name) not in hidden:
                value, unit = layer_value(item)
                layers.setdefault(section, {})[name] = [value, unit, item["type"]]
    return layers


def survey_day(data, submitted):
    data = data if isinstance(data, dict) else {}
    answer = str(data.get("Date_of_survey") or data.get("Date of Survey") or "")[:10]
    try:
        day = datetime.datetime.strptime(answer, "%Y-%m-%d").date()
        if datetime.date(2010, 1, 1) <= day <= submitted.date() + datetime.timedelta(days=1):
            return day
    except ValueError:
        pass
    return submitted.date()


def survey_dates(slum_id):
    days = sorted(
        survey_day(data, submitted)
        for data, submitted in HouseholdData.objects.filter(slum_id=slum_id).values_list("rhs_data", "submission_date")
    )
    if not days:
        return None
    years = defaultdict(int)
    for day in days:
        years[day.year] += 1
    return {"first": days[0].isoformat(), "last": days[-1].isoformat(), "years": dict(years)}


def build_slum_figures(slum_id, hidden=None):
    return {
        "layers": panel_layers(slum_id, hidden_layers() if hidden is None else hidden),
        "survey": survey_dates(slum_id),
        "built_at": timezone.now().isoformat(),
    }


def cache_key(slum_id):
    return hashlib.sha256("area_summary_slum:{}:v{}".format(slum_id, CACHE_VERSION).encode("utf-8")).hexdigest()


def store_slum_figures(slum_id, hidden=None):
    figures = build_slum_figures(slum_id, hidden)
    _write_cache(cache_key(slum_id), json.dumps(figures, separators=(",", ":")), timezone.now() + SLUM_TTL)
    return figures


refreshing = set()
refreshing_lock = threading.Lock()


def refresh_in_background(slum_ids):
    with refreshing_lock:
        slum_ids = [i for i in slum_ids if i not in refreshing]
        refreshing.update(slum_ids)
    if not slum_ids:
        return

    def work():
        close_old_connections()
        try:
            hidden = hidden_layers()
            for slum_id in slum_ids:
                try:
                    store_slum_figures(slum_id, hidden)
                except Exception:
                    logger.exception("Area summary: refreshing slum %s failed", slum_id)
        finally:
            with refreshing_lock:
                refreshing.difference_update(slum_ids)
            close_old_connections()

    thread = threading.Thread(target=work)
    thread.daemon = True
    thread.start()


def slum_figures(slum_ids):
    """{slum_id: figures}; cached rows are served even when stale (and refreshed behind)."""
    result, stale, hidden = {}, [], None
    for slum_id in slum_ids:
        row = _read_cache(cache_key(slum_id))
        if row is not None:
            result[slum_id] = json.loads(row[0])
            if _is_expired(row[1]):
                stale.append(slum_id)
            continue
        if hidden is None:
            hidden = hidden_layers()
        try:
            result[slum_id] = store_slum_figures(slum_id, hidden)
        except Exception:
            logger.exception("Area summary: building slum %s failed", slum_id)
    refresh_in_background(stale)
    return result


# ── adding slums up ────────────────────────────────────────────────────────

def area_hectares(table, ids):
    if not ids:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, ST_Area(shape::geography) / 10000.0 FROM {} WHERE id IN %s".format(table), [tuple(ids)]
        )
        return {row[0]: float(row[1] or 0) for row in cursor.fetchall()}


def rate(num, den):
    return round(num / den, 4) if den else None


def measure_totals(slums):
    """{key: {count, rate, slums_used}} over a list of Layers."""
    result = {}
    for key, (label, unit, source, num_of, den_of) in MEASURES.items():
        count = num = den = used = 0
        for layers in slums:
            n, d = num_of(layers), den_of(layers)
            count += max(n, 0)
            if counts_toward_rate(layers, unit, d):
                num, den, used = num + max(n, 0), den + d, used + 1
        if count or den:
            result[key] = {"count": round(count), "rate": rate(num, den), "slums_used": used}
    return result


def key_number_totals(slums, hectares):
    result = {}
    for key, (label, kind, num_of, den_of, qualifies) in KEY_NUMBERS.items():
        if kind == "count":
            total = sum(num_of(l) for l in slums)
            if total:
                result[key] = round(total)
            continue
        num = den = 0
        for layers in slums:
            d = den_of(layers)
            ok = qualifies(layers) if qualifies else counts_toward_rate(layers, "households", d)
            if ok and d > 0:
                num, den = num + num_of(layers), den + d
        if den:
            value = num / den
            result[key] = round(value, 4) if kind == "share" else round(value * (100 if kind == "per100" else 1), 1)
    houses = sum(l.named(("Structure",)) for l, ha in hectares if l.named(("Structure",)) > 0)
    land = sum(ha for l, ha in hectares if l.named(("Structure",)) > 0)
    if land:
        result["density"] = round(houses / land, 1)
    return result


def survey_summary(surveys, today):
    years = defaultdict(int)
    first = last = None
    for survey in surveys:
        if not survey:
            continue
        for year, count in survey["years"].items():
            years[int(year)] += count
        first = min(first or survey["first"], survey["first"])
        last = max(last or survey["last"], survey["last"])
    total = sum(years.values())
    if not total:
        return None
    running, main_year = 0, None
    for year in sorted(years):
        running += years[year]
        if running * 2 >= total:
            main_year = year
            break
    old = sum(count for year, count in years.items() if today.year - year > OLD_YEARS)
    return {
        "from": int(first[:4]), "to": int(last[:4]), "first": first, "last": last,
        "main_year": main_year, "answers": total, "old_share": rate(old, total),
    }


def topics(slums):
    """Section -> layer totals and how many slums have each, in the panel's section order."""
    order = dict(Section.objects.values_list("name", "order"))
    totals = defaultdict(lambda: defaultdict(lambda: [0, 0, ""]))
    for layers in slums:
        for section, items in layers.layers.items():
            for name, (value, unit, kind) in items.items():
                if value:
                    entry = totals[section][name]
                    entry[0] += value
                    entry[1] += 1
                    entry[2] = unit
    return [
        {"name": section, "items": [
            {"layer": name, "value": round(v[0], 1) if v[2] == "m" else round(v[0]), "unit": v[2], "slums": v[1]}
            for name, v in sorted(items.items(), key=lambda kv: -kv[1][0])
        ]}
        for section, items in sorted(totals.items(), key=lambda kv: order.get(kv[0], 999))
    ]


# ── heat map ───────────────────────────────────────────────────────────────

class HeatLayer(object):
    """A ready, published heat map of a city, read back as class indices."""

    cache = {}

    def __init__(self, layer):
        self.layer = layer
        self.classes = list(layer.classes.all())
        self.bounds = layer.bounds()
        key = (layer.image.name, layer.updated_at)
        if key not in HeatLayer.cache:
            for old in [k for k in HeatLayer.cache if k[0] == layer.image.name]:
                del HeatLayer.cache[old]
            HeatLayer.cache[key] = heat_map.load_classes(layer.image.path)
        self.pixels = HeatLayer.cache[key]

    @classmethod
    def all_for_city(cls, city_id):
        """Every published layer that can be shown, newest first."""
        result = []
        for layer in HeatMapLayer.objects.filter(city_id=city_id, published=True).prefetch_related("classes"):
            if layer.is_ready():
                try:
                    result.append(cls(layer))
                except (IOError, OSError, ValueError):
                    logger.exception("Heat map layer %s could not be read", layer.pk)
        return result

    @classmethod
    def for_city(cls, city_id):
        """The layer insights use: the newest one shown."""
        layers = cls.all_for_city(city_id)
        return layers[0] if layers else None

    def counts(self, shape):
        return heat_map.class_counts(self.pixels, self.bounds, shape, len(self.classes))

    def legend(self):
        return {
            "id": self.layer.pk,
            "title": self.layer.title,
            "month": "{:%B %Y}".format(self.layer.taken_on),
            "unit": self.layer.unit,
            "source": self.layer.source,
            "classes": [{"colour": c.colour, "label": c.label()} for c in self.classes],
            "hot_from": self.hot_label(),
        }

    def hot_label(self):
        first_hot = self.classes[-HOT_CLASSES] if len(self.classes) > HOT_CLASSES else self.classes[-1]
        return first_hot.low

    def hot_share(self, counts):
        total = sum(counts)
        return rate(sum(counts[-HOT_CLASSES:]), total) if total else None


def main_class(counts):
    """The class covering most of a shape; the hotter one on a tie."""
    if not sum(counts):
        return None
    return max(range(len(counts)), key=lambda i: (counts[i], i))


def shares(counts):
    total = sum(counts)
    return [round(c / total, 4) for c in counts] if total else []


# ── the area ───────────────────────────────────────────────────────────────

LEVELS = {"city": City, "aw": AdministrativeWard, "ew": ElectoralWard}
LEVEL_NAMES = {"city": "City", "aw": "Admin ward", "ew": "Electoral ward", "slum": "Slum"}


def city_of(level, area):
    if level == "city":
        return area
    if level == "aw":
        return area.city
    return area.administrative_ward.city


def area_name(level, area):
    return area.name.city_name if level == "city" else area.name.strip()


def public_slums(**filters):
    return (
        Slum.objects.filter(status=True, **filters)
        .exclude(current_status__in=SKIP_STATUSES)
        .select_related("electoral_ward__administrative_ward")
        .order_by("name")
    )


def slums_of(level, area):
    if level == "city":
        return list(public_slums(electoral_ward__administrative_ward__city=area))
    if level == "aw":
        return list(public_slums(electoral_ward__administrative_ward=area))
    return list(public_slums(electoral_ward=area))


def child_groups(level, area, slums):
    """[(kind, id, name, shape, [slums])]: the wards below this area, or its slums when wards are too few."""
    if level == "city":
        wards = AdministrativeWard.objects.filter(city=area).order_by("name")
        groups = [("aw", w.id, w.name.strip(), w.shape, [s for s in slums if s.electoral_ward.administrative_ward_id == w.id]) for w in wards]
    elif level == "aw":
        wards = ElectoralWard.objects.filter(administrative_ward=area).order_by("name")
        groups = [("ew", w.id, w.name.strip(), w.shape, [s for s in slums if s.electoral_ward_id == w.id]) for w in wards]
    else:
        groups = []
    if level == "ew" or sum(1 for g in groups if g[4]) < MIN_CHILDREN:
        groups = [("slum", s.id, s.name.strip(), s.shape, [s]) for s in slums]
    return groups


def parent_of(level, area):
    """(level, area) of the area one step up, or None for the city."""
    if level == "aw":
        return "city", area.city
    if level == "ew":
        return "aw", area.administrative_ward
    return None


def insights(children, totals, area_heat_share):
    candidates = []
    for child in children:
        for key, value in child["measures"].items():
            unit = MEASURES[key][1] if key in MEASURES else "ha"
            base = area_heat_share if key == HOT_LAND else (totals.get(key) or {}).get("rate")
            if not value.get("rate") or not base or value["rate"] < STANDS_OUT * base:
                continue
            if value["count"] < MIN_AFFECTED[unit]:
                continue
            weight = value["count"] / 10.0 if unit == "m" else value["count"] * (20 if unit == "ha" else 1)
            candidates.append((weight, key, child, value, base))
    picked, used_children, used_measures = [], set(), set()
    for weight, key, child, value, base in sorted(candidates, key=lambda c: -c[0]):
        if child["id"] in used_children or key in used_measures:
            continue
        picked.append({
            "measure": key, "child": child["name"], "child_id": child["id"], "child_kind": child["kind"],
            "count": value["count"], "rate": value["rate"], "area_rate": base,
            "survey": child.get("survey"),
        })
        used_children.add(child["id"])
        used_measures.add(key)
        if len(picked) == MAX_INSIGHTS:
            break
    return picked


def rankings(children):
    result = {}
    keys = list(MEASURES) + [HOT_LAND]
    for key in keys:
        rows = [c for c in children if (c["measures"].get(key) or {}).get("count")]
        if rows:
            rows.sort(key=lambda c: -c["measures"][key]["count"])
            result[key] = [
                {"id": c["id"], "kind": c["kind"], "name": c["name"], "count": c["measures"][key]["count"],
                 "rate": c["measures"][key].get("rate"), "year": (c.get("survey") or {}).get("main_year")}
                for c in rows[:RANK_ROWS]
            ]
    return result


def measure_labels(heat):
    labels = OrderedDict((key, {"label": spec[0], "unit": spec[1], "source": spec[2]}) for key, spec in MEASURES.items())
    if heat:
        hot_from = heat.hot_label()
        labels[HOT_LAND] = {
            "label": "Land above {:g} {} in {:%B %Y}".format(hot_from, heat.layer.unit, heat.layer.taken_on),
            "unit": "ha", "source": "satellite",
        }
    return labels


def build(level, area, today=None):
    """The summary for one area, as returned by the endpoint."""
    today = today or timezone.now().date()
    city = city_of(level, area)
    slums = slums_of(level, area)
    figures = slum_figures([s.id for s in slums])
    hectares = area_hectares("master_slum", [s.id for s in slums])
    layers_of = {s.id: Layers((figures.get(s.id) or {}).get("layers", {})) for s in slums}
    heat = HeatLayer.for_city(city.id)

    all_layers = list(layers_of.values())
    totals = measure_totals(all_layers)
    houses = sum(l.named(("Structure",)) for l in all_layers)
    surveyed = sum(l.get(GENERAL, ("Houses",)) for l in all_layers)
    land = sum(hectares.values())

    area_heat_share = heat.hot_share(heat.counts(area.shape)) if heat else None
    heat_blocks = [heat_block(layer, area.shape, slums) for layer in HeatLayer.all_for_city(city.id)]

    groups = child_groups(level, area, slums)
    group_hectares = {}
    if groups and groups[0][0] != "slum":
        group_hectares = area_hectares("master_administrativeward" if groups[0][0] == "aw" else "master_electoralward", [g[1] for g in groups])
    children = []
    for kind, child_id, name, shape, child_slums in groups:
        child_layers = [layers_of[s.id] for s in child_slums]
        child = {
            "kind": kind, "id": child_id, "name": name, "slums": len(child_slums),
            "measures": measure_totals(child_layers),
            "survey": survey_summary([(figures.get(s.id) or {}).get("survey") for s in child_slums], today),
        }
        if heat:
            counts = heat.counts(shape)
            total = sum(counts)
            if total:
                ha = group_hectares.get(child_id) or hectares.get(child_id) or 0
                share = heat.hot_share(counts)
                child["measures"][HOT_LAND] = {"count": round(share * ha, 1), "rate": share}
        children.append(child)

    parent = parent_of(level, area)
    key_numbers = {"here": key_number_totals(all_layers, [(layers_of[s.id], hectares.get(s.id, 0)) for s in slums])}
    columns = []
    step = parent
    while step:
        step_level, step_area = step
        step_slums = slums_of(step_level, step_area)
        step_figures = slum_figures([s.id for s in step_slums])
        step_hectares = area_hectares("master_slum", [s.id for s in step_slums])
        step_layers = [Layers((step_figures.get(s.id) or {}).get("layers", {})) for s in step_slums]
        columns.append({
            "level": step_level, "name": area_name(step_level, step_area),
            "values": key_number_totals(step_layers, [(Layers((step_figures.get(s.id) or {}).get("layers", {})), step_hectares.get(s.id, 0)) for s in step_slums]),
        })
        step = parent_of(step_level, step_area) if level == "ew" else None
    key_numbers["columns"] = columns
    key_numbers["labels"] = OrderedDict((key, {"label": spec[0], "kind": spec[1]}) for key, spec in KEY_NUMBERS.items())
    key_numbers["labels"]["density"] = {"label": "Houses per hectare", "kind": "per"}

    return {
        "level": level,
        "level_name": LEVEL_NAMES[level],
        "id": area.id,
        "name": area_name(level, area),
        "parent": area_name(parent[0], parent[1]) if parent else None,
        "city": city.name.city_name,
        "slums": len(slums),
        "mapped": sum(1 for l in all_layers if l.named(("Structure",)) > 0),
        "surveyed": sum(1 for l in all_layers if l.get(GENERAL, ("Houses",)) > 0),
        "houses": round(houses),
        "households": round(surveyed),
        "slum_hectares": round(land, 1),
        "density": round(houses / land, 1) if land and houses else None,
        "survey": survey_summary([(figures.get(s.id) or {}).get("survey") for s in slums], today),
        "children_kind": groups[0][0] if groups else None,
        "measures": totals,
        "measure_labels": measure_labels(heat),
        "insights": insights(children, totals, area_heat_share),
        "ranking": rankings(children),
        "key_numbers": key_numbers,
        "topics": topics(all_layers),
        "heat": heat_blocks,
        "status": {"in_progress": in_progress(city.id)},
    }


def slum_classes(heat, slums):
    """[{id, name, class, shares}] for every slum the layer covers, hottest first."""
    rows = []
    for s in slums:
        counts = heat.counts(s.shape)
        cls = main_class(counts)
        if cls is not None:
            rows.append({"id": s.id, "name": s.name.strip(), "class": cls, "shares": shares(counts)})
    rows.sort(key=lambda r: (-r["class"], -r["shares"][r["class"]], r["name"]))
    return rows


def heat_block(heat, shape, slums):
    return dict(heat.legend(), land_shares=shares(heat.counts(shape)), slums=slum_classes(heat, slums))


def enabled_levels(city_id):
    setting = AreaSummarySetting.objects.filter(city_id=city_id).first()
    return setting.levels() if setting else []


def in_progress(city_id):
    return AreaSummarySetting.objects.filter(city_id=city_id, survey_in_progress=True).exists()


def heat_layers(city_id):
    """Every ready, published heat map of a city with each slum's class, for the map overlay."""
    slums = list(public_slums(electoral_ward__administrative_ward__city_id=city_id))
    result = []
    for heat in HeatLayer.all_for_city(city_id):
        west, south, east, north = heat.bounds
        result.append(dict(heat.legend(), image=heat.layer.image.url, bounds=[[south, west], [north, east]], slums=slum_classes(heat, slums)))
    return result


def run(recorder, params=None):
    """Job `area_summary`: rebuild the cached slum figures of every city with the summary switched on."""
    from notification.services import reporting

    city_ids = (params or {}).get("city_ids") or list(AreaSummarySetting.objects.values_list("city_id", flat=True))
    slum_ids = (params or {}).get("slum_ids")
    with recorder.step("slum_figures") as step:
        if step.disabled:
            return
        slums = public_slums(electoral_ward__administrative_ward__city_id__in=city_ids)
        if slum_ids:
            slums = slums.filter(id__in=slum_ids)
        slums = list(slums)
        step.expect(len(slums))
        hidden = hidden_layers()
        for slum in slums:
            with reporting.record(slum=slum.name, key=str(slum.id), city_id=slum.electoral_ward.administrative_ward.city_id) as item:
                try:
                    store_slum_figures(slum.id, hidden)
                except Exception as exc:
                    if item is not None:
                        item.mark_failed("{}: {}".format(type(exc).__name__, exc))


# ── endpoints ──────────────────────────────────────────────────────────────

@require_GET
def area_summary_view(request):
    """GET /component/area-summary/?level=city|aw|ew&id=<id>: the right-panel summary, when switched on."""
    level = request.GET.get("level")
    if level not in LEVELS:
        return JsonResponse({"error": "Unknown level"}, status=400)
    try:
        area_id = int(request.GET.get("id", ""))
    except ValueError:
        return JsonResponse({"error": "Unknown area"}, status=400)
    area = get_object_or_404(LEVELS[level], pk=area_id)
    if level not in enabled_levels(city_of(level, area).id):
        return JsonResponse({"error": "The summary is not switched on here"}, status=403)
    return JsonResponse(build(level, area))


@require_GET
def heat_maps_view(request, city_id):
    """GET /component/heat-maps/<city_id>/: published heat map layers with each slum's class."""
    return JsonResponse({"layers": heat_layers(int(city_id))})
