"""A slum boundary lives in two places: Slum.shape (overall map) and the "Slum boundary" layer (slum-wise). This keeps them the same."""

import math

from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.geos import GeometryCollection, GEOSException, GEOSGeometry
from django.utils import timezone

from component.models import Component, Metadata
from master.models import Slum

BOUNDARY_CODE = "SlumBoundary"
FAR_METRES = 100
METRES_PER_DEGREE = 111320


class BoundaryNeedsConfirmation(Exception):
    """The new outline is far from the one it replaces; nothing was saved. `warnings` has one line per slum."""

    def __init__(self, warnings):
        self.warnings = warnings
        super().__init__("; ".join(warnings))


class BoundaryRejected(Exception):
    """The file cannot be saved as it is. `errors` has one line per problem."""

    def __init__(self, errors):
        self.errors = errors
        super().__init__("; ".join(errors))


def same_area_percent(first, second):
    """Shared area as a share of both outlines together; None when an outline is broken."""
    if not first.valid or not second.valid:
        return None
    together = first.union(second).area
    return 100 * first.intersection(second).area / together if together else 0


def is_same(first, second):
    if first is None or second is None:
        return first is second
    if first.equals_exact(second, 1e-7):
        return True
    same = same_area_percent(first, second)
    return same is not None and same > 99.99


def metres_apart(first, second):
    """Distance between the centres; flat-earth arithmetic is exact enough at slum size."""
    a, b = first.centroid, second.centroid
    east = (a.x - b.x) * math.cos(math.radians((a.y + b.y) / 2))
    return math.hypot(east, a.y - b.y) * METRES_PER_DEGREE


def touches(first, second):
    try:
        return first.intersects(second)
    except GEOSException:  # a self-crossing outline; the distance still speaks
        return True


def far_apart(name, old, new):
    """A warning line when the `new` pieces are too far from the `old` ones to be the same slum, else ''."""
    old, new = [shape for shape in old if not shape.empty], [shape for shape in new if not shape.empty]
    if not old or not new:
        return ""
    distance = metres_apart(GeometryCollection(old), GeometryCollection(new))
    if distance <= FAR_METRES and any(touches(a, b) for a in old for b in new):
        return ""
    shown = "{:.1f} km".format(distance / 1000) if distance >= 1000 else "{:.0f} m".format(distance)
    return "{}: the new boundary is {} away from the old one".format(name, shown)


def single_outline(shapes):
    """(outline, '') for shapes the overall map can hold as one area, else (None, reason)."""
    if not shapes or any(shape.geom_type != "Polygon" for shape in shapes):
        return None, "it is not a closed area"
    outline = shapes[0]
    for shape in shapes[1:]:
        outline = outline.union(shape)
    if outline.geom_type != "Polygon":
        return None, "it is in {} separate parts and the overall map holds one".format(len(outline))
    return outline, ""


def layer_of(slum):
    return Component.objects.filter(
        metadata__code=BOUNDARY_CODE, content_type=ContentType.objects.get_for_model(Slum), object_id=slum.id)


def layer_shapes(slum):
    return [component.shape for component in layer_of(slum)]


def old_outlines(slum):
    """Both outlines as text, for the change history."""
    return {
        "slum": slum.id,
        "overall": slum.shape.wkt if slum.shape else None,
        "slum_wise": [shape.wkt for shape in layer_shapes(slum)],
    }


def save_overall(slum, outline):
    Slum.objects.filter(id=slum.id).update(shape=outline, updated_on=timezone.now())


def save_layer(slum, outline):
    """Replace every old piece of the slum-wise boundary with this one outline."""
    metadata = Metadata.objects.get(code=BOUNDARY_CODE, type="C")
    layer_of(slum).delete()
    return Component.objects.create(
        metadata=metadata, housenumber="1", shape=outline,
        content_type=ContentType.objects.get_for_model(Slum), object_id=slum.id)


def as_geometry(value):
    """The boundary typed or drawn in the admin form (text) as a geometry in WGS 84."""
    shape = value if isinstance(value, GEOSGeometry) else GEOSGeometry(value)
    if shape.srid is None:
        shape.srid = 4326
    return shape
