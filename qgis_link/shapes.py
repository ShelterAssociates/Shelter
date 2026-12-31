"""Houses and boundaries as GeoJSON: longitude and latitude (EPSG:4326), flat, about 1 cm exact."""

from component.kmlparser import HOUSE_BASE_LAYER_CODE
from component.models import Component
from master.models import AdministrativeWard, ElectoralWard, Slum
from qgis_link.numbers import drawn_key

HOUSE_LAYER_CODE = HOUSE_BASE_LAYER_CODE
SHOP_LAYER_NAME = "Shops"
DECIMALS = 7


def house_components(slum):
    return Component.objects.filter(component_slum=slum, metadata__code=HOUSE_LAYER_CODE)


def flat_ring(points):
    """The ring without heights and repeated points, closed; None when no area is left."""
    ring = []
    for point in points:
        place = [round(point[0], DECIMALS), round(point[1], DECIMALS)]
        if not ring or ring[-1] != place:
            ring.append(place)
    if ring and ring[0] != ring[-1]:
        ring.append(list(ring[0]))
    return ring if len(ring) >= 4 else None


def turned(ring, outer):
    """GeoJSON's direction: outer rings against the clock, holes with it. KML files come in both."""
    x, y = ring[0]
    twice_area = sum((a[0] - x) * (b[1] - y) - (b[0] - x) * (a[1] - y) for a, b in zip(ring, ring[1:]))
    return ring if (twice_area > 0) == outer else ring[::-1]


def polygon(rings):
    """GeoJSON coordinates of one polygon, or None when its outline has no area."""
    outer = flat_ring(rings[0]) if rings else None
    if outer is None:
        return None
    holes = [ring for ring in (flat_ring(points) for points in rings[1:]) if ring]
    return [turned(outer, True)] + [turned(hole, False) for hole in holes]


def polygons(shape):
    """Every polygon of a shape; a line, a point or a mixed collection gives none."""
    if shape is None or shape.empty:
        return []
    parts = {"Polygon": lambda: [shape.coords], "MultiPolygon": lambda: shape.coords}.get(shape.geom_type)
    return [found for found in (polygon(rings) for rings in parts()) if found] if parts else []


def feature(coordinates, properties):
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": coordinates}, "properties": properties}


def collection(features, **extra):
    return dict(extra, type="FeatureCollection", features=features)


def houses(slum):
    """One feature per outline. A house drawn in two parts gives two features with one number."""
    features, skipped = [], 0
    rows = house_components(slum).order_by("housenumber", "id").values_list("housenumber", "shape")
    for raw, shape in rows.iterator():
        parts = polygons(shape)
        skipped += not parts
        features += [feature(part, {"house_no": drawn_key(raw), "raw": raw}) for part in parts]
    return collection(features, total=len(features), skipped=skipped)


def outlines(rows, *names):
    """Features from (shape, value, ...) rows; the values go under `names`."""
    return collection([
        feature(part, {name: "" if value is None else value for name, value in zip(names, row[1:])})
        for row in rows.iterator() for part in polygons(row[0])
    ])


def boundaries(city):
    return {
        "slums": outlines(Slum.objects.filter(electoral_ward__administrative_ward__city=city).order_by("name", "id")
                          .values_list("shape", "id", "name", "shelter_slum_code"), "id", "name", "code"),
        "admin_wards": outlines(AdministrativeWard.objects.filter(city=city).order_by("name", "id")
                                .values_list("shape", "id", "name"), "id", "name"),
        "electoral_wards": outlines(ElectoralWard.objects.filter(administrative_ward__city=city).order_by("name", "id")
                                    .values_list("shape", "id", "name"), "id", "name"),
    }
