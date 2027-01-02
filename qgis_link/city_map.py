"""One city for the plugin's city map: its slums and wards with the figures that the website's own city pages show."""

from django.db.models import Count, F, Func, Max, TextField, Value
from django.db.models.functions import Cast

from component.area_summary import area_hectares, survey_day
from graphs.models import DashboardData, HouseholdData, QOLScoreData, SlumDataSplit
from master.models import AdministrativeWard, ElectoralWard, Slum
from mastersheet.models import ToiletConstruction
from qgis_link import codes, gaps, shapes

COMPLETED = "6"
SECTIONS = ("general", "toilet", "drainage", "water", "waste", "road")
# {figure: columns of DashboardData that are added up}. They hold counts, whatever they are called. See score_cards().
CARDS = {
    "own_toilet": ("individual_toilet_coverage",),
    "toilet_block": ("ctb_coverage",),
    "toilet_all": ("individual_toilet_coverage", "ctb_coverage", "shared_group_toilet_coverage", "other_services_toilet_coverage"),
    "own_tap": ("water_individual_connection_percentile",),
    "tap_all": ("water_individual_connection_percentile", "water_shared_service_percentile", "waterstandpost_percentile",
                "water_other_services"),
    "waste_door": ("waste_door_to_door_collection_facility_percentile",),
    "waste_open": ("waste_dump_in_open_percent",),
    "waste_all": ("waste_no_collection_facility_percentile", "waste_door_to_door_collection_facility_percentile",
                  "waste_dump_in_open_percent", "drains_coverage", "waste_other_services"),
    "kutcha": ("kutcha_household_cnt",),
    "pucca": ("puccha_household_cnt",),
    "type_all": ("kutcha_household_cnt", "puccha_household_cnt", "semi_puccha_household_cnt"),
    "owners": ("household_owners_count",),
    "occupied": ("occupied_household_count",),
    "road_paved": ("pucca_road_coverage",),
    "road_all": ("total_road_area",),
}
# Read in the database, as in gaps.py: the answers of a whole city are large. `submission_date` is only the last change in the field app.
SURVEY_DAY = Func(Cast(F("rhs_data"), TextField()), Value(r'"Date(?:_of_survey| of Survey)"\s*:\s*"(\d{4}-\d{2}-\d{2})'),
                  function="substring", output_field=TextField())
CITY = "electoral_ward__administrative_ward__city"


def state_of(associated, current_status):
    """The four kinds of the website's city map (master_map_boundaries.js)."""
    if current_status in ("in_redevelopment", "sra"):
        return current_status
    return "data" if associated else "no_data"


def one_of(text):
    """A survey answer, or "Several" where more than one was ticked."""
    parts = [part.strip() for part in (text or "").split(",") if part.strip()]
    return "Several" if len(parts) > 1 else parts[0] if parts else ""


def by_slum(model, slum_ids, *names):
    """{slum id: its newest row}, one query."""
    return {row["slum_id"]: row for row in model.objects.filter(slum_id__in=slum_ids).order_by("id").values("slum_id", *names)}


def survey_years(slum_ids, code):
    """{slum id: year of its newest survey}, by the rule of the website's area page. Kept with the gaps, which change with the same things."""
    name = "years-{}".format(code)
    found = gaps.kept(name)
    if found is None:
        found = {}
        for pk, day, submitted in HouseholdData.objects.filter(slum_id__in=slum_ids).order_by().values_list("slum_id", SURVEY_DAY, "submission_date").iterator():
            found[pk] = max(found.get(pk, 0), survey_day({"Date_of_survey": day}, submitted).year)
        gaps.keep(name, found)
    return found


def figures(city, slum_ids, sees):
    """{slum id: {figure: number or text}}; what is not known is left out. `sees`: whether the person may see counts of households."""
    every = list(Slum.objects.filter(**{CITY: city}).values_list("pk", flat=True))       # as routes_data.Slums, so that one count serves both
    code = codes.gap_code(every, codes.synced(every), codes.shape_codes(every))
    counted, surveyed = gaps.kept_city_gaps(every, code), survey_years(every, code)
    toilets = codes.newest(ToiletConstruction.objects.filter(status=COMPLETED), slum_ids, times=Count("id"))
    hectares = area_hectares("master_slum", slum_ids)
    ours = list(Slum.objects.filter(pk__in=slum_ids, associated_with_SA=True).values_list("pk", flat=True))      # the website adds up only these
    cards = by_slum(DashboardData, ours, *{name for names in CARDS.values() for name in names})
    scores = by_slum(QOLScoreData, slum_ids, *[section + "_percentile" for section in SECTIONS])
    facts = by_slum(SlumDataSplit, slum_ids, "land_status", "land_ownership", "land_topography")
    found = {}
    for pk in slum_ids:
        card, fact = cards.get(pk, {}), facts.get(pk, {})
        one = {"structures": counted[pk]["houses"], "toilets": toilets.get(pk, (0,))[0], "hectares": round(hectares.get(pk, 0), 3),
               "survey_year": surveyed.get(pk), "legal": one_of(fact.get("land_status")),
               "owner": one_of(fact.get("land_ownership")), "ground": one_of(fact.get("land_topography"))}
        if sees:
            one["households"] = counted[pk]["households"]
        one.update({name: sum(max(card.get(column) or 0, 0) for column in columns) for name, columns in CARDS.items()} if card else {})
        one.update({"score_" + section: scores.get(pk, {}).get(section + "_percentile") for section in SECTIONS})
        found[pk] = {name: value for name, value in one.items() if value not in (None, "")}
    return found


def slums_of(city, sees):
    """The slums that the website draws on its city map."""
    rows = Slum.objects.filter(status=True, **{CITY: city}).order_by("name", "id")
    found = figures(city, list(rows.values_list("pk", flat=True)), sees)
    features = []
    for shape, pk, name, code, associated, current, ward, parent in rows.values_list(
            "shape", "pk", "name", "shelter_slum_code", "associated_with_SA", "current_status", "electoral_ward_id",
            "electoral_ward__administrative_ward_id").iterator():
        about = dict(found.get(pk, {}), id=pk, name=name.strip(), code=code or "", state=state_of(associated, current),
                     electoral_ward=ward, admin_ward=parent)
        features += [shapes.feature(part, about) for part in shapes.polygons(shape)]
    return shapes.collection(features, without_outline=len(found) - len({one["properties"]["id"] for one in features}))


def wards_of(rows, parent):
    return shapes.outlines(rows.order_by("name", "id").values_list("shape", "pk", "name", "background_color", "border_color", parent),
                           "id", "name", "fill", "line", "parent")


def scored_on(city):
    """The day on which the newest score of the city was worked out."""
    last = QOLScoreData.objects.filter(slum__status=True, **{"slum__" + CITY: city}).aggregate(last=Max("modified_date"))["last"]
    return last.date().isoformat() if last else None


def city_map(city, sees):
    return {"slums": slums_of(city, sees), "admin_wards": wards_of(AdministrativeWard.objects.filter(city=city), "city_id"),
            "electoral_wards": wards_of(ElectoralWard.objects.filter(administrative_ward__city=city), "administrative_ward_id"),
            "scores_on": scored_on(city), "households": sees}
