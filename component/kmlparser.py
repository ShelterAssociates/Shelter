from utils.kml import parse_kml
from .models import Component, Metadata
from django.contrib.gis.geos import GEOSGeometry
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone

POINT = "Point"
POLYGON = "Polygon"
LINESTRING = "LineString"

# The house-footprint layer, by Metadata.code (its display name is "Structure").
# Only this layer identifies features by HouseNo; every other layer must not.
HOUSE_BASE_LAYER_CODE = "HousesBaseLayer"
HOUSE_NO_ATTRIBUTE = "houseno"
# Component.housenumber was max_length=5 before migration 0004 widened it;
# 5 is still the house number the field team writes on the door.
HOUSE_NO_MAX_LENGTH = 5


class KMLValidationError(Exception):
    """Raised when one or more placemarks fail geometry/topology validation.

    `errors` holds every issue found across the whole file (not just the
    first one), so the caller can show the uploader a complete list instead
    of making them fix and re-upload one error at a time.
    """

    def __init__(self, errors):
        self.errors = errors
        super().__init__("; ".join(errors))


def _is_degenerate(geom):
    """True for zero-length/duplicate-point/empty line geometry."""
    if geom.empty:
        return True
    if geom.geom_type == "LineString":
        coords = geom.coords
        if len(coords) < 2:
            return True
        deduped = [coords[0]]
        for coord in coords[1:]:
            if coord != deduped[-1]:
                deduped.append(coord)
        return len(deduped) < 2
    if geom.geom_type == "MultiLineString":
        return any(_is_degenerate(line) for line in geom)
    return False


def _validate_geometry(geom, label):
    """Return validation error strings for one geometry (empty list if OK)."""
    if _is_degenerate(geom):
        return [f"{label}: degenerate geometry (zero-length or duplicate points)"]
    if not geom.valid:
        return [f"{label}: invalid/self-intersecting geometry ({geom.valid_reason})"]
    return []


def placemark_attributes(placemark):
    """Lower-cased ExtendedData/SchemaData attribute names -> stripped values.

    Never raises: a placemark without SchemaData already fails inside
    component_latlong and is reported there, so returning an empty dict keeps
    it at one error instead of two.
    """
    extended = getattr(placemark, "ExtendedData", None)
    schema_data = getattr(extended, "SchemaData", None) if extended is not None else None
    if schema_data is None:
        return {}
    return {
        child.get("name").lower(): str(child).strip()
        for child in schema_data.iterchildren()
        if child.get("name")
    }


def usable_house_no(value):
    """A HouseNo has to be there and fit on a door plate."""
    return bool(value) and len(value) <= HOUSE_NO_MAX_LENGTH


def quoted_examples(values, limit=5):
    """Up to `limit` distinct values, quoted, so they can be found in QGIS."""
    distinct = []
    for value in values:
        if value not in distinct:
            distinct.append(value)
    shown = ['"{}"'.format(value) for value in distinct[:limit]]
    if len(distinct) > limit:
        shown.append("and {} more".format(len(distinct) - limit))
    return ", ".join(shown)


def house_no_errors(folder_name, total, missing, invalid=()):
    """The HouseNo rule for one folder, as a list of error strings.

    On the house base layer every placemark needs a HouseNo carrying a value
    of at most HOUSE_NO_MAX_LENGTH characters; every other layer must not
    carry a HouseNo at all. So a house layer exported without the field the
    field team identifies a house by, a blank or building-name HouseNo, and
    house footprints exported into the wrong folder are all caught before
    anything is written. An ID attribute is deliberately not a substitute,
    even though component_latlong would happily fall back to it.

    One line per folder, not per placemark: a missing attribute is normally
    missing from every placemark, and a slum's house layer runs to hundreds
    of them. Bad values are usually a handful, so those are quoted.
    """
    if not total:
        return []

    if folder_name != HOUSE_BASE_LAYER_CODE:
        present = total - missing
        if not present:
            return []
        return [
            '"{}": {} of {} placemark(s) carry a HouseNo attribute - only the house '
            "base layer may use HouseNo".format(folder_name, present, total)
        ]

    errors = []
    if missing:
        errors.append(
            '"{}": {} of {} placemark(s) have no HouseNo attribute - the house '
            "base layer requires HouseNo on every placemark".format(
                folder_name, missing, total
            )
        )
    if invalid:
        errors.append(
            '"{}": {} of {} placemark(s) have an unusable HouseNo (blank, or longer '
            "than {} characters): {} - HouseNo must be 1 to {} characters".format(
                folder_name,
                len(invalid),
                total,
                HOUSE_NO_MAX_LENGTH,
                quoted_examples(invalid),
                HOUSE_NO_MAX_LENGTH,
            )
        )
    return errors


class KMLParser(object):
    """KML file parser to fetch component data and shape"""

    component_data = []

    def __init__(self, docFile, object_type, delete_flag):
        self.object_type = object_type
        self.delete_flag = delete_flag
        self.root = parse_kml(docFile)
        self.checked = None

    def component_latlong(self, placemark):
        """Get latlong and data from the placemark object"""
        # Get household number
        household_no = ""
        extendeddata = {
            marker_place.get("name").lower(): marker_place
            for marker_place in placemark.ExtendedData.SchemaData.iterchildren()
        }
        if "id" in extendeddata.keys():
            household_no = extendeddata["id"]
        if "houseno" in extendeddata.keys():
            household_no = extendeddata["houseno"]
        if household_no == "" and len(extendeddata.keys()) > 0:
            household_no = extendeddata[list(extendeddata.keys())[0]]

        # Get lat long coordinates as per the type of shape(polygon, point and linestring)
        key = LINESTRING
        geometry_data = []
        if hasattr(placemark, POLYGON):
            geometry_data.append(
                str(placemark[POLYGON].outerBoundaryIs.LinearRing.coordinates)
            )
            key = POLYGON
        elif hasattr(placemark, POINT):
            geometry_data.append(str(placemark[POINT].coordinates))
            key = POINT
        else:
            if hasattr(placemark, "MultiGeometry"):
                multi = placemark["MultiGeometry"]
                # Only MultiGeometry of LineString is read. Bundled polygons
                # are rejected by name so the uploader isn't left guessing.
                if hasattr(multi, POLYGON):
                    count = len(multi[POLYGON])
                    raise ValueError(
                        "MultiGeometry polygon not supported: this placemark "
                        "bundles {} polygon{} into one feature".format(
                            count, "" if count == 1 else "s"
                        )
                    )
                if not hasattr(multi, LINESTRING):
                    found = ", ".join(
                        sorted(
                            {child.tag.split("}")[-1] for child in multi.iterchildren()}
                        )
                    )
                    raise ValueError(
                        "MultiGeometry has no LineString (found: {})".format(
                            found or "nothing"
                        )
                    )
                for coord in multi[LINESTRING]:
                    geometry_data.append(str(coord.coordinates))
            else:
                geometry_data.append(str(placemark[LINESTRING].coordinates))
        pnt = []

        for geometry in geometry_data:
            coordinates = geometry.strip()
            coordinates = coordinates.split(" ")
            lst_coordinates = []

            for coordinate in coordinates:
                if coordinate:
                    lst_coordinates.append(list(map(float, coordinate.split(",")[:2])))
            # print(lst_coordinates, key)
            if key == POLYGON:
                lst_coordinates = [lst_coordinates]
            elif key == POINT:
                lst_coordinates = lst_coordinates[0]

            # Create geometry object as per type
            pnt.append(
                GEOSGeometry(
                    '{ "type": "'
                    + key
                    + '" , "coordinates": '
                    + str(lst_coordinates)
                    + "  }"
                )
            )

        return household_no, pnt

    def bulk_update_or_create(self, metadata_code):
        """update or create records in the table accordingly"""
        metadata = Metadata.objects.get(code=metadata_code, type="C")
        temp_component = self.object_type.components.filter(metadata=metadata).values(
            "id", "housenumber"
        )
        temp_component = {x["housenumber"]: x["id"] for x in temp_component}
        content_type = ContentType.objects.filter(
            model=self.object_type.__class__.__name__.lower()
        )[0]
        create_bulk = []
        for component in self.component_data:
            coordinates = component["coordinates"]
            key = key_no = str(component["house_no"])
            for index, pnt in enumerate(coordinates):
                val = {"shape": pnt, "updated_on": timezone.now()}
                # Create or update in component
                # obj, created = self.object_type.components.update_or_create(housenumber=key_no, metadata = metadata, defaults=val)
                # Below code is the replacement for above code as it takes time to execute
                if key_no in temp_component.keys():
                    updated = Component.objects.filter(
                        id=temp_component[key_no]
                    ).update(**val)
                else:
                    create_bulk.append(
                        Component(
                            housenumber=key_no,
                            object_id=self.object_type.id,
                            content_type=content_type,
                            metadata=metadata,
                            shape=pnt,
                        )
                    )
                key_no = key + "." + str(index + 1)
        if len(create_bulk) > 0:
            Component.objects.bulk_create(create_bulk)

    def shapes_of(self, metadata_code):
        """Every geometry the file holds for one layer; [] when the layer is not in it."""
        folder_plan, _ = self.validate()
        return [
            geometry
            for code, component_data in folder_plan if code == metadata_code
            for component in component_data
            for geometry in component["coordinates"]
        ]

    def validate(self):
        """Pass 1: read and check the whole file, write nothing. Returns (folder_plan, kml_folder)."""
        if self.checked is None:
            self.checked = self.read_folders()
        return self.checked

    def read_folders(self):
        folders = []
        kml_folder = {}
        try:
            folders = self.root.Document.Folder
        except:
            folders = self.root.Folder.Document.Folder
        metadata_component = Metadata.objects.filter(type="C").values_list(
            "code", flat=True
        )

        folder_plan = []
        validation_errors = []
        for folder in folders:
            kml_name = str(folder.name).split("(")[0]
            kml_name = kml_name.replace(" ", "")
            kml_folder[kml_name] = False
            if kml_name not in metadata_component:
                continue

            component_data = []
            seen_housenumbers = set()
            counted = 0
            missing_house_no = 0
            invalid_house_no = []
            for pm in folder.Placemark:
                placemark_label = '"{}" -> {}'.format(kml_name, str(pm.name))
                try:
                    household_no, coordinates = self.component_latlong(pm)
                except Exception as ex:
                    validation_errors.append("{}: {}".format(placemark_label, ex))
                    continue

                # Counted only once the placemark parsed, so an unreadable one
                # is reported by the branch above and not again by the rule.
                counted += 1
                attributes = placemark_attributes(pm)
                if HOUSE_NO_ATTRIBUTE not in attributes:
                    missing_house_no += 1
                elif not usable_house_no(attributes[HOUSE_NO_ATTRIBUTE]):
                    invalid_house_no.append(attributes[HOUSE_NO_ATTRIBUTE])

                # <name> is often a running serial; the field team identifies
                # the house by its HouseNo/ID attribute, so show both.
                if str(household_no) != str(pm.name):
                    placemark_label += " (house no. {})".format(household_no)

                if household_no in seen_housenumbers:
                    validation_errors.append(
                        '{}: duplicate placemark id "{}" within this folder'.format(
                            placemark_label, household_no
                        )
                    )
                seen_housenumbers.add(household_no)

                for geom in coordinates:
                    validation_errors.extend(_validate_geometry(geom, placemark_label))

                component_data.append(
                    {"house_no": household_no, "coordinates": coordinates}
                )

            validation_errors.extend(
                house_no_errors(kml_name, counted, missing_house_no, invalid_house_no)
            )
            folder_plan.append((kml_name, component_data))

        if validation_errors:
            raise KMLValidationError(validation_errors)
        return folder_plan, kml_folder

    def other_components(self):
        """Save the file, layer by layer, once the whole of it has passed validate().

        This is a two-pass process specifically so a bad placemark late in
        the file can't leave earlier folders' deletes/creates applied and
        later ones untouched: nothing is written to the database until
        every folder and placemark in the file has been parsed and
        validated.
        """
        folder_plan, kml_folder = self.validate()
        with transaction.atomic():
            if self.delete_flag:
                self.object_type.components.all().delete()
            for kml_name, component_data in folder_plan:
                if not self.delete_flag:
                    metadata = Metadata.objects.get(code=kml_name, type="C")
                    self.object_type.components.filter(
                        metadata=metadata, object_id=self.object_type.id
                    ).delete()
                self.component_data = component_data
                self.bulk_update_or_create(kml_name)
                kml_folder[kml_name] = True

        return kml_folder
