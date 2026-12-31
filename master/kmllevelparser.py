from pdb import pm
from django.apps import apps
from utils.kml import UnsafeKMLError, parse_kml
from utils.validators import MARKUP_MESSAGE, contains_markup
from django.contrib.gis.geos import GEOSGeometry
from django.db import transaction
from django.utils import timezone
from component import boundaries
from .models import *

base_filter_data = {
    "City": ("id", "city"),
    "AdministrativeWard": ("city__id", "administrative_ward"),
    "ElectoralWard": ("administrative_ward__city__id", "electoral_ward"),
    "Slum": ("electoral_ward__administrative_ward__city__id", "slum"),
}
parse_link = {"AdministrativeWard": "ElectoralWard", "ElectoralWard": "Slum"}


class KMLLevelParser(object):
    def __init__(self, docFile, city_id, chk_delete, action_title, update_both=False, confirmed=False):
        root = parse_kml(docFile)
        self.city_id = int(city_id)
        self.chk_delete = chk_delete
        self.update_both = update_both
        self.confirmed = confirmed
        self.boundary_note = ""
        self.old_outlines = []
        self.folders = []
        self.action_title = action_title
        try:
            self.folders = root.Document.Folder
        except:
            self.folders = root.Folder.Document.Folder

        self.parent_model = apps.get_model("master", action_title)

    def parse_placemark(self, placemark):
        """Get latlong and data from the placemark object"""
        # Get household number
        name = str(placemark.name)

        # Get lat long coordinates as per the type of shape(polygon, point and linestring)
        POLYGON = "Polygon"
        geometry_data = []
        if hasattr(placemark, POLYGON):
            geometry_data.append(
                str(placemark[POLYGON].outerBoundaryIs.LinearRing.coordinates)
            )
        else:
            if hasattr(placemark, "MultiGeometry"):
                for coord in placemark["MultiGeometry"][POLYGON]:
                    geometry_data.append(
                        str(coord.outerBoundaryIs.LinearRing.coordinates)
                    )

        pnt = []

        for geometry in geometry_data:
            coordinates = geometry.strip()
            coordinates = coordinates.split(",0")
            lst_coordinates = []

            for coordinate in coordinates[:-1]:
                lst_coordinates.append(list(map(float, coordinate.split(","))))

            lst_coordinates = [lst_coordinates]

            # Create geometry object as per type
            pnt.append(
                GEOSGeometry(
                    '{ "type": "'
                    + POLYGON
                    + '" , "coordinates": '
                    + str(lst_coordinates)
                    + "  }"
                )
            )

        return name, pnt

    def delete_history(self):
        """
        Delete all the level records. Before deleting make the reference fields empty.
        :return:
        """
        parent_filter = {}
        parent_filter[base_filter_data[self.action_title][0]] = self.city_id
        parent_model_data = self.parent_model.objects.filter(**parent_filter)
        if self.action_title in parse_link.keys():
            child_model = apps.get_model("master", parse_link[self.action_title])
            child_filter = {}
            child_filter[base_filter_data[self.action_title][1]] = parent_model_data
            child_update = {}
            child_update[base_filter_data[self.action_title][1]] = None
            child_model.objects.filter(**child_filter).update(**child_update)
            parent_model_data.delete()

    def named_ward(self, placemark):
        """(electoral ward or None, True when the placemark names one) from its Admin and Electoral attributes."""
        schema_data = getattr(getattr(placemark, "ExtendedData", None), "SchemaData", None)
        named = {
            simple_data.get("name", "").lower(): str(simple_data).strip()
            for simple_data in getattr(schema_data, "SimpleData", None) or []
        }
        if not named.get("admin") or not named.get("electoral"):
            return None, False
        return ElectoralWard.objects.filter(
            name__iexact=named["electoral"],
            administrative_ward__name__iexact=named["admin"],
            administrative_ward__city__id=self.city_id,
        ).first(), True

    def read_slums(self):
        """(name, outline, existing slum or None, ward, ward named) per outline; refuses the file on any problem."""
        rows, errors, warnings = [], [], []
        for folder in self.folders:
            for pm in folder.Placemark:
                name, outlines = self.parse_placemark(pm)
                ward, ward_named = self.named_ward(pm)
                for number, outline in enumerate(outlines, 1):
                    slum_name = ("Part {} {}".format(number, name) if len(outlines) > 1 else name).strip()
                    if not outline.valid:
                        errors.append("{}: the boundary is broken ({})".format(slum_name, outline.valid_reason))
                        continue
                    found = list(Slum.objects.filter(
                        name=slum_name, electoral_ward__administrative_ward__city__id=self.city_id))
                    if len(found) > 1:
                        errors.append("{}: {} slums in this city have this name".format(slum_name, len(found)))
                        continue
                    slum = found[0] if found else None
                    if slum:
                        old = [[slum.shape] if slum.shape else []]
                        if self.update_both:
                            old.append(boundaries.layer_shapes(slum))
                        lines = [boundaries.far_apart(slum_name, shapes, [outline]) for shapes in old]
                        warnings.extend([line for line in lines if line][:1])
                    rows.append((slum_name, outline, slum, ward, ward_named))
        if errors:
            raise boundaries.BoundaryRejected(errors)
        if warnings and not self.confirmed:
            raise boundaries.BoundaryNeedsConfirmation(warnings)
        return rows

    def save_slums(self):
        """A slum already in the city keeps its ward unless the file names one that exists."""
        cnt = {"updated": 0, "created": 0}
        rows = self.read_slums()
        first_ward = ElectoralWard.objects.filter(administrative_ward__city__id=self.city_id).first()
        for name, outline, slum, ward, ward_named in rows:
            if slum:
                self.old_outlines.append(boundaries.old_outlines(slum))
                changes = {"shape": outline, "updated_on": timezone.now()}
                if ward:
                    changes["electoral_ward"] = ward
                Slum.objects.filter(id=slum.id).update(**changes)
                cnt["updated"] += 1
            else:
                slum = Slum.objects.create(
                    name=name, shape=outline, electoral_ward=ward if ward_named else first_ward)
                self.old_outlines.append({"slum": slum.id, "overall": None, "slum_wise": []})
                cnt["created"] += 1
            if self.update_both:
                boundaries.save_layer(slum, outline)
        if rows:
            self.boundary_note = (
                "Boundary updated on the overall map and in the slum-wise layer." if self.update_both
                else "Boundary updated on the overall map only."
            )
        return cnt

    @transaction.atomic
    def parse_kml(self):
        for folder in self.folders:
            for pm in folder.Placemark:
                if contains_markup(getattr(pm, "name", "")):
                    raise UnsafeKMLError("%s Found: %s" % (MARKUP_MESSAGE, str(pm.name)[:80]))
        if self.action_title == "Slum":
            return self.save_slums()
        if self.chk_delete == "true":
            self.delete_history()
        cnt = {"updated": 0, "created": 0}
        parent_filter = {"defaults": {}}
        parent_filter[base_filter_data[self.action_title][0]] = self.city_id
        if self.action_title == "AdministrativeWard":
            parent_filter["defaults"][base_filter_data["City"][1]] = (
                City.objects.filter(id=self.city_id).first()
            )

        if self.action_title == "ElectoralWard":
            parent_filter["defaults"][base_filter_data["AdministrativeWard"][1]] = (
                AdministrativeWard.objects.filter(city__id=self.city_id).first()
            )

        for folder in self.folders:
            for pm in folder.Placemark:
                admin_name = None
                # Refactored ExtendedData processing for ElectoralWard
                if getattr(pm, "ExtendedData", None) and self.action_title == "ElectoralWard":
                    schema_data = getattr(pm.ExtendedData, "SchemaData", None)
                    if schema_data and getattr(schema_data, "SimpleData", None):
                        for simple_data in schema_data.SimpleData:
                            name_attr = simple_data.get("name")
                            value = str(simple_data)
                            if name_attr and name_attr.lower() == "admin":
                                admin_name = value
                                admin_obj = AdministrativeWard.objects.filter(
                                    name__iexact=admin_name, city__id=self.city_id
                                ).first()
                                parent_filter["defaults"][
                                    base_filter_data["AdministrativeWard"][1]
                                ] = admin_obj
                name, coordinates = self.parse_placemark(pm)
                for count_c, coordinate in enumerate(coordinates):
                    if self.action_title == "ElectoralWard":
                        name += (
                            " "
                            + base_filter_data[self.action_title][1]
                            .replace("_", " ")
                            .title()
                        )
                    if len(coordinates) > 1:
                        level_name = "Part " + str(count_c + 1) + " " + name
                    else:
                        level_name = name
                    if self.action_title != "City":
                        parent_filter["name"] = level_name.strip()
                    parent_filter["defaults"]["shape"] = coordinate
                    obj, created = self.parent_model.objects.update_or_create(
                        **parent_filter
                    )
                    if created == True:
                        cnt["created"] += 1
                    else:
                        cnt["updated"] += 1
        # if self.action_title in parse_link.values():
        #     linking = LinkingLevels(self.city_id)
        #     linking.linking()
        return cnt


class LinkingLevels(object):
    def __init__(self, city_id):
        self.city_id = city_id

    def linking(self):
        try:
            for parent_level, child_level in parse_link.items():
                child_level_model = apps.get_model("master", child_level)
                filter_level = {}
                filter_level[base_filter_data[child_level][0]] = self.city_id
                update_level = {}
                update_level[base_filter_data[parent_level][1]] = None
                child_level_model.objects.filter(**filter_level).update(**update_level)

                parent_level_model = apps.get_model("master", parent_level)
                parent_level_filter = {}
                parent_level_filter[base_filter_data[parent_level][0]] = self.city_id
                parent_level_objects = parent_level_model.objects.filter(
                    **parent_level_filter
                )

                for parent_level_object in parent_level_objects:
                    child_level_objects = child_level_model.objects.filter(
                        **update_level
                    )
                    for child_level_object in child_level_objects:
                        if parent_level_object.shape.intersects(
                            child_level_object.shape
                        ):
                            filter_data_child = {}
                            filter_data_child[base_filter_data[parent_level][1]] = (
                                parent_level_object
                            )
                            child_level_model.objects.filter(
                                id=child_level_object.id
                            ).update(**filter_data_child)
        except Exception as e:
            return False
        return True
