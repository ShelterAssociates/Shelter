from datetime import datetime

import threading

import requests
from collections import OrderedDict, Counter
from concurrent.futures import ThreadPoolExecutor
from master.models import Slum
from graphs.models import SlumData
from avni.client import client as avni_client
from master.models import Slum, Rapid_Slum_Appraisal
from django.utils.dateparse import parse_datetime

from survey import versioning
from utils.dated import without_dates
import logging

logger = logging.getLogger(__name__)

_avni_token = None
_token_expiry = 0  # epoch timestamp

AVNI_SIGNED_URL_API = "https://app.avniproject.org/media/signedUrl?url="
SHELTER_MEDIA_PREFIX = "https://app.shelter-associates.org/media/"

# =====================================================
# Mapping of RIM Factsheet fields to display names
# =====================================================

RIM_FIELD_DISPLAY_NAMES = {
    "meta_data": {
        "submission_date": "submission_date",
        "modified_on": "last_modified_on",
        "city_name": "city_name",
        "admin_ward": "admin_ward",
        "electoral_ward": "electoral_ward",
        "slum_name": "slum_name",
        "_exists": "_exists",
    },
    "sections": {
        "General": {
            "general_info_left_image": "general_info_map",
            "general_image_bottomdown1": "general_image_1_bottom1",
            "general_image_bottomdown2": "general_image_2_bottom2",
            "year_established_according_to": "Year Established",
            "legal_status": "Legal Status of Slum",
            "Date_of_declaration": "Date of Declaration",
            "land_owner": "Land Ownership",
            "development_plan_reservation": "Development Plan Reservation",
            "approximate_area_of_the_settle": "Approximate Area of Settlement",
            "number_of_huts_in_settlement": "Number of Huts in Settlement",
            "approximate_population": "Approximate Population",
            "location": "Location",
            "topography": "Topography",
            "landmark": "Nearby Landmark",
            "describe_the_slum": "General Observation_observations",
        },
        "Toilet": {
            "toilet_info_left_image": "toilet_info_map",
            "toilet_image_bottomdown1": "toilet_image_1_bottom1",
            "toilet_image_bottomdown2": "toilet_image_2_bottom2",
            "number_of_community_toilet_blo": "Number of Community Toilet Blocks",
            "number_of_seats_allotted_to_wo": "Seats for Women",
            "number_of_seats_allotted_to_me": "Seats for Men",
            "total_number_of_mixed_seats_al": "Mixed Seats",
            "toilet_cost": "Cost (per use/per family per month)",
            "ctb_maintenance_provided_by": "Toilet maintenance provided by",
            "condition_of_ctb_structure": "Condition of Toilet Structure",
            "cleanliness_of_the_ctb": "Cleanliness of Toilet Block",
            "type_of_water_supply_in_ctb": "Water Supply in Toilet Block",
            "facility_in_the_toilet_block_f": "Facilities in Toilet Block",
            "sewage_disposal_system": "Sewage Disposal System",
            "percentage_with_individual_toilet": "Households with Individual Toilets (%)",
            "toilet_seat_to_persons_ratio": "Toilet Seat to Person Ratio",
            "location_of_defecation": "Location of Open Defecation",
            "toilet_comment": "Toilet Observation_observations",
        },
        "Water": {
            "water_info_left_image": "general_water_supply_map",
            "water_image_bottomdown1": "water_image_bottom1",
            "water_image_bottomdown2": "water_image_bottom2",
            "Water_Photo1": "water_image_bottom1",
            "Water_Photo2": "water_image_bottom2",
            "Total_number_of_standposts_in_": "Total Number of Standposts",
            "Total_number_of_standposts_NOT": "Non-Functional Standposts",
            "total_number_of_handpumps_in_u": "Total Number of Handpumps",
            "total_number_of_handpumps_in_u_001": "Total Number of Handpumps(Not in use)",
            "alternative_source_of_water": "Alternative Source of Water",
            "availability_of_water": "Availability of Water",
            "pressure_of_water_in_the_syste": "Water Pressure",
            "coverage_of_wateracross_settle": "Coverage of Water Across Settlement",
            "quality_of_water_in_the_system": "Quality of Water",
            "percentage_with_an_individual_water_connection": "Households with Individual Water Connection (%)",
            "water_supply_comment": "Water Supply Observation_observations",
        },
        "Road": {
            "roads_and_access_info_left_image": "roads_and_access_map",
            "roads_image_bottomdown1": "roads_image_bottom1",
            "road_image_bottomdown2": "roads_image_bottom2",
            "Road_Photo1": "roads_image_bottom1",
            "Road_Photo2": "roads_image_bottom2",
            "presence_of_roads_within_the_s": "Presence of Roads",
            "type_of_roads_within_the_settl": "Type of Roads",
            "coverage_of_pucca_road_across": "Pucca Road Coverage (%)",
            "finish_of_the_road": "Road Surface Finish",
            "average_width_of_internal_road": "Average Width of Internal Roads",
            "average_width_of_arterial_road": "Average Width of Arterial Road",
            "point_of_vehicular_access_to_t": "Point of Vehicular Access",
            "is_the_settlement_below_or_abo": "Settlement Level (Above/Below Road)",
            "are_the_huts_below_or_above_th": "Hut Level (Above/Below Road)",
            "road_and_access_comment": "Road & Access Observation_observations",
        },
        "Drainage": {
            "drainage_info_left_image": "drainage_info_map",
            "drainage_image_bottomdown1": "drainage_image_bottom1",
            "drainage_image_bottomdown2": "drainage_image_bottom2",
            "Drainage_Photo1": "drainage_image_bottom1",
            "Drainage_Photo2": "drainage_image_bottom2",
            "presence_of_drains_within_the": "Presence of Drains",
            "coverage_of_drains_across_the": "Coverage of Drains",
            "do_the_drains_get_blocked": "Do Drains Get Blocked?",
            "is_the_drainage_gradient_adequ": "Drainage Gradient Adequate?",
            "diameter_of_ulb_sewer_line_acr": "Diameter of ULB Sewer Line",
            "drainage_comment": "Drainage Observation_observations",
        },
        "Gutter": {
            "gutter_info_left_image": "general_gutter_map",
            "gutter_image_bottomdown1": "gutter_image_bottom1",
            "gutter_image_bottomdown2": "gutter_image_bottom2",
            "Presence_of_gutter": "Presence of Gutter",
            "type_of_gutter_within_the_sett": "Type of Gutter",
            "coverage_of_gutter": "Coverage of Gutter",
            "are_gutter_covered": "Are Gutters Covered?",
            "do_gutters_flood": "Do Gutters Flood?",
            "do_gutter_get_choked": "Do Gutters Get Choked?",
            "is_gutter_gradient_adequate": "Gutter Gradient Adequate?",
            "comments_on_gutter": "Gutter Observation_observations",
            "Gutter_Photo1": "Gutter Photo",
        },
        "Waste": {
            "waste_management_info_left_image": "Waste Management Map",
            "waste_management_image_bottomdown1": "waste_image_bottom1",
            "waste_management_image_bottomdown2": "waste_image_bottom2",
            "Waste_Management_Photo1": "waste_image_bottom1",
            "Waste_Management_Photo2": "waste_image_bottom2",
            "total_number_of_waste_containe": "Total Number of Waste Containers",
            "frequency_of_waste_collection_": "Waste Container Clearance Frequency",
            "facility_of_waste_collection": "Facility of Waste Collection",
            "frequency_of_waste_collection_": "Frequency of Waste Collection",
            "coverage_of_waste_collection_a_003": "Coverage of Waste Collection Across the Settlement",
            "where_are_the_communty_open_du": "Location of Community Open Dumping",
            "do_the_member_of_community_dep": "Community Dependent on Waste Facility",
            "Is wet and dry garbage collected seperately ?": "Wet & Dry Waste Collected Separately?",
            "Waste_management_comments": "Waste Management Observation_observations",
        },
        "Electricity": {
            "electricity_info_left_image": "electricity_infrastructure_map",
            "electricity_image_bottomdown1": "electricity_image_bottom1",
            "electricity_image_bottomdown2": "electricity_image_bottom2",
            "Electricity_Photo1": "electricity_image_bottom1",
            "Electricity_Photo2": "electricity_image_bottom2",
            "main_source_of_electricity_in_the_settlement": "Main Source of Electricity",
            "if_other_specify_main_source": "If Other, Specify (Main Source)",
            "alternative_source_of_electricity": "Alternative Source of Electricity",
            "if_other_specify_alternative_source": "If Other, Specify (Alternative Source)",
            "coverage_of_electricity_across_the_settlement": "Coverage of Electricity Across Settlement",
            "average_daily_duration_of_electricity_supply": "Average Daily Duration of Electricity Supply (Hours)",
            "percentage_of_households_with_individual_electricity_connection": "Households with Individual Electricity Connection (%)",
            "total_number_of_streetlights": "Total Number of Streetlights",
            "total_number_of_electricity_distribution_poles": "Total Number of Electricity Distribution Poles",
            "number_of_electricity_poles_with_streetlights": "Electricity Poles Equipped with Streetlights",
            "total_number_of_solar_powered_streetlights": "Total Number of Solar-Powered Streetlights",
            "major_electricity_issues_in_the_settlement": "Major Electricity Issues",
            "if_other_specify_electricity_issue": "If Other, Specify (Issue)",
            "comments_on_electricity_infrastructure": "Electricity Infrastructure Observation_observations"
        },
    },
}


def is_image_reachable(url):
    """Whether the URL really serves an image.

    A ranged GET, not a HEAD: AVNI presigns its media for GET alone, so S3
    refuses the HEAD with 403 and every AVNI-hosted map would read as missing.
    The Range header keeps it to the first bytes rather than the whole file.
    """
    try:
        r = requests.get(
            url, timeout=5, allow_redirects=True, stream=True,
            headers={"Range": "bytes=0-512"},
        )
        try:
            ok = r.status_code in (200, 206)
            return ok and r.headers.get("Content-Type", "").startswith("image/")
        finally:
            r.close()
    except Exception:
        return False


MAP_FIELDS = (
    "general_info_left_image", "toilet_info_left_image", "waste_management_info_left_image", "water_info_left_image",
    "roads_and_access_info_left_image", "drainage_info_left_image", "gutter_info_left_image",
    "electricity_info_left_image", "drainage_report_image",
)
reachable_maps = threading.local()


def check_maps(rim_record):
    """Checks every map picture at once; map_rim_data then reads the answers instead of waiting on each in turn."""
    urls = {str(rim_record[f]) for f in MAP_FIELDS if str(rim_record.get(f) or "").startswith("http")}
    if not urls:
        return
    with ThreadPoolExecutor(max_workers=len(urls)) as executor:
        reachable_maps.answers = dict(zip(urls, executor.map(is_image_reachable, urls)))


def map_reachable(url):
    answers = getattr(reachable_maps, "answers", None) or {}
    return answers[url] if url in answers else is_image_reachable(url)


# =====================================================
# Map Rim Factsheet fields to display names
# ====================================================


def _to_str(val):
    if val in ("", None, [], {}):
        return "NA"
    return str(val)


def map_rim_data(raw_data: dict, check_maps_now=True) -> dict:
    """check_maps_now=False takes every map that has a link as there (the preview checks them afterwards)."""
    result = OrderedDict()

    # ================= META DATA =================
    meta_output = OrderedDict()
    meta_fields = RIM_FIELD_DISPLAY_NAMES.get("meta_data", {})

    for field_key, display_name in meta_fields.items():
        meta_output[display_name] = _to_str(raw_data.get(field_key))

    result["meta_data"] = meta_output

    # ================= SECTIONS =================
    sections_output = OrderedDict()
    section_definitions = RIM_FIELD_DISPLAY_NAMES.get("sections", {})

    for section_name, fields in section_definitions.items():
        section_fields = OrderedDict()

        # ---- map ALL fields compulsorily ----
        for field_key, display_name in fields.items():
            if display_name not in section_fields:
                section_fields[display_name] = _to_str(raw_data.get(field_key))

        # ================= RATIO TRANSFORMS =================
        if section_name == "General":
            date = section_fields.get("Date of Declaration")

            if date not in (None, "", "NA"):
                try:
                    dt = datetime.strptime(date, "%Y-%m-%dT%H:%M:%S.%fZ")
                    section_fields["Date of Declaration"] = dt.strftime("%b %Y")
                except Exception:
                    pass
                
        # ================= RATIO TRANSFORMS =================
        # ---- TOILET SEATS ----
        if section_name == "Toilet":
            male = section_fields.pop("Seats for Men")
            female = section_fields.pop("Seats for Women")
            mixed = section_fields.pop("Mixed Seats")

            section_fields["Number of Seats (male / female / mixed)"] = (
                f"{male if male != 'NA' else '0'} / {female if female != 'NA' else '0'} / {mixed if mixed != 'NA' else '0'}"
            )

        # ---- WATER: STANDPOSTS ----
        if section_name == "Water":
            in_use = section_fields.pop("Total Number of Standposts")
            not_in_use = section_fields.pop("Non-Functional Standposts")

            section_fields["Total Number of Stand-Posts (in use / NOT in use)"] = (
                f"{in_use if in_use != 'NA' else '0'} / {not_in_use if not_in_use != 'NA' else '0'}"
            )

        # ---- WATER: HANDPUMPS ----
        if section_name == "Water":
            in_use = section_fields.pop("Total Number of Handpumps")
            not_in_use = section_fields.pop("Total Number of Handpumps(Not in use)")

            section_fields["Total Number of Hand-pumps (in use / NOT in use)"] = (
                f"{in_use if in_use != 'NA' else '0'} / {not_in_use if not_in_use != 'NA' else '0'}"
            )
            
        if section_name == "Electricity":
        
            # -------- Main Source --------
            main_source = section_fields.get("Main Source of Electricity", "")

            if isinstance(main_source, str) and main_source.startswith("["):
                main_source = main_source[1:-1].replace("'", "")
                main_source = [x.strip() for x in main_source.split(",")]

            if isinstance(main_source, list):
                if "Other" in main_source:
                    other = section_fields.get("If Other, Specify (Main Source)", "")
                    main_source = [
                        f"Other: {other}" if x == "Other" else x
                        for x in main_source
                    ]
                section_fields["Main Source of Electricity"] = ", ".join(main_source)

            elif main_source == "Other":
                section_fields["Main Source of Electricity"] = (
                    "Other: " + section_fields.get("If Other, Specify (Main Source)", "")
                )

            section_fields.pop("If Other, Specify (Main Source)", None)


            # -------- Alternative Source --------
            alt_source = section_fields.get("Alternative Source of Electricity", "")

            if isinstance(alt_source, str) and alt_source.startswith("["):
                alt_source = alt_source[1:-1].replace("'", "")
                alt_source = [x.strip() for x in alt_source.split(",")]

            if isinstance(alt_source, list):
                if "Other" in alt_source:
                    other = section_fields.get("If Other, Specify (Alternative Source)", "")
                    alt_source = [
                        f"Other: {other}" if x == "Other" else x
                        for x in alt_source
                    ]
                section_fields["Alternative Source of Electricity"] = ", ".join(alt_source)

            elif alt_source == "Other":
                section_fields["Alternative Source of Electricity"] = (
                    "Other: " + section_fields.get("If Other, Specify (Alternative Source)", "")
                )

            section_fields.pop("If Other, Specify (Alternative Source)", None)


            # -------- Major Electricity Issues --------
            issues = section_fields.get("Major Electricity Issues", "")

            if isinstance(issues, str) and issues.startswith("["):
                issues = issues[1:-1].replace("'", "")
                issues = [x.strip() for x in issues.split(",")]

            if isinstance(issues, list):
                if "Other" in issues:
                    other = section_fields.get("If Other, Specify (Issue)", "")
                    issues = [
                        f"Other: {other}" if x == "Other" else x
                        for x in issues
                    ]
                section_fields["Major Electricity Issues"] = ", ".join(issues)

            elif issues == "Other":
                section_fields["Major Electricity Issues"] = (
                    "Other: " + section_fields.get("If Other, Specify (Issue)", "")
                )

            section_fields.pop("If Other, Specify (Issue)", None)
                # ================= IMAGE META =================
        keys = list(section_fields.keys())

        # ---- MAP (slot 0 always exists) ----
        map_key = keys[0]
        map_url = section_fields[map_key]

        map_ok = map_url != "NA" and (not check_maps_now or map_reachable(map_url))

        if not map_ok:
            section_fields[map_key] = "NA"

        # ---- IMAGE SLOTS ----
        img1_key = next((k for k in keys if "_bottom1" in k or "Photo1" in k), None)
        img2_key = next((k for k in keys if "_bottom2" in k or "Photo2" in k), None)

        img1_val = section_fields.get(img1_key) if img1_key else None
        img2_val = section_fields.get(img2_key) if img2_key else None

        img1_ok = bool(img1_key and img1_val != "NA")
        img2_ok = bool(img2_key and img2_val != "NA")

        has_all = bool(map_ok and img1_ok and img2_ok)

        sections_output[section_name] = {
            "fields": section_fields,
            "meta": {
                "map_ok": map_ok,
                "img1_ok": img1_ok,
                "img2_ok": img2_ok,
                "has_all_required": has_all,
            },
        }

        result["sections"] = sections_output

    return result


# ======================================================
# AVNI TOKEN (CACHED FOR PERFORMANCE)
# ======================================================


def get_avni_token():
    return avni_client().token()


def parse_stamp(value):
    """A backed-up datetime comes back as an ISO string."""
    if not value or not isinstance(value, str):
        return value or None
    try:
        return parse_datetime(value)
    except (TypeError, ValueError):
        return None


# ======================================================
# CORE RIM FACTSHEET DATA
# ======================================================
def get_rim_factsheet_detail(slum_code, version=None):
    """
    Prepare RIM factsheet core data for a given slum code.

    `version` reads an older, frozen RIM out of survey.SlumVersionBackup instead
    of the live table, so a re-surveyed slum's earlier factsheet stays readable.
    """
    result = OrderedDict()

    # ---- Fetch slum
    slum = Slum.objects.only("id", "shelter_slum_code").filter(id=slum_code).first()
    if not slum:
        return result

    # ---- Fetch slum data (live, or the frozen copy of an older version)
    if version is None:
        slum_data = (
            SlumData.objects.only("rim_data", "submission_date", "modified_on")
            .filter(slum_id=slum.id)
            .first()
        )
        data = slum_data.rim_data if slum_data else None
        submitted = slum_data.submission_date if slum_data else None
        modified = slum_data.modified_on if slum_data else None
    else:
        frozen = versioning.backup_fields(slum.id, version, versioning.SLUM_DATA_LABEL) or {}
        data = frozen.get("rim_data")
        submitted = parse_stamp(frozen.get("submission_date"))
        modified = parse_stamp(frozen.get("modified_on"))
    if not data:
        result.update(
            {
                "data": "NA",
            }
        )
        return result
    get = data.get
    update = result.update

    # ---- Dates
    result["submission_date"] = submitted.strftime("%B %Y") if submitted else "NA"
    result["modified_on"] = modified.strftime("%B %Y") if modified else "NA"

    # ---- Merge section helper
    def merge_section(section):
        section_data = get(section)
        if isinstance(section_data, dict):
            update(section_data)

    # ---- Merge base sections
    for section in ("General", "Waste", "Water", "Drainage", "Road", "Gutter","Electricity"):
        merge_section(section)

    # ==================================================
    # TOILET SECTION (FULL LOGIC)
    # ==================================================
    def counter_to_string(counter):
        return ", ".join("{}({})".format(k, v) for k, v in counter.items())

    toilet_entries = get("Toilet", [])

    if toilet_entries:
        result["number_of_community_toilet_blo"] = 0
        result["toilet_comment"] = toilet_entries[0].get("toilet_comment", "")

        seats = {"women": 0, "men": 0, "mixed": 0}
        ctb_stats = {
            "ctb_maintenance_provided_by": Counter(),
            "condition_of_ctb_structure": Counter(),
            "cleanliness_of_the_ctb": Counter(),
            "facility_in_the_toilet_block_f": Counter(),
            "sewage_disposal_system": Counter(),
            "type_of_water_supply_in_ctb": Counter(),
        }

        for entry in toilet_entries:
            if "ctb name" in entry:
                result["number_of_community_toilet_blo"] += 1

            if entry.get("is_the_CTB_in_use") != "Yes":
                continue

            seats["women"] += int(entry.get("number_of_seats_allotted_to_wo", 0))
            seats["men"] += int(entry.get("number_of_seats_allotted_to_me", 0))
            seats["mixed"] += int(entry.get("total_number_of_mixed_seats_al", 0))

            for key in (
                "ctb_maintenance_provided_by",
                "condition_of_ctb_structure",
                "cleanliness_of_the_ctb",
                "facility_in_the_toilet_block_f",
                "sewage_disposal_system",
            ):
                val = entry.get(key)
                if val:
                    ctb_stats[key][val] += 1

            for supply in entry.get("type_of_water_supply_in_ctb", "").split(","):
                if supply:
                    ctb_stats["type_of_water_supply_in_ctb"][supply.strip()] += 1

        update(
            {
                "number_of_seats_allotted_to_wo": seats["women"],
                "number_of_seats_allotted_to_me": seats["men"],
                "total_number_of_mixed_seats_al": seats["mixed"],
            }
        )

        for key, counter in ctb_stats.items():
            result[key] = counter_to_string(counter)

    else:
        update(
            {
                "number_of_community_toilet_blo": 1,
                "number_of_seats_allotted_to_wo": 1,
                "number_of_seats_allotted_to_me": 1,
                "total_number_of_mixed_seats_al": 1,
            }
        )
    return result


# ======================================================
# IMAGE URL RESOLUTION
# ======================================================
def _fetch_signed_url(field_name, raw_url, token):
    try:
        resp = requests.get(
            AVNI_SIGNED_URL_API + raw_url, headers={"AUTH-TOKEN": token}, timeout=10
        )
        if resp.status_code == 401:
            # Token might have expired, clear cache and retry once
            global _avni_token, _token_expiry
            _avni_token = None
            _token_expiry = 0
            token = get_avni_token()  # fetch new token

            resp = requests.get(
                AVNI_SIGNED_URL_API + raw_url, headers={"AUTH-TOKEN": token}, timeout=10
            )

        return field_name, resp.text
    except Exception:
        return field_name, raw_url


def resolve_rim_images(rim_record, sign=True):
    """
    Resolve AVNI and Shelter image URLs in RIM image record.

    sign=False leaves the AVNI links as stored: the preview draws the page first and gets them signed afterwards.
    """
    image_fields = [
        "toilet_image_bottomdown1",
        "toilet_image_bottomdown2",
        "water_image_bottomdown1",
        "water_image_bottomdown2",
        "waste_management_image_bottomdown1",
        "waste_management_image_bottomdown2",
        "drainage_image_bottomdown1",
        "drainage_image_bottomdown2",
        "gutter_image_bottomdown1",
        "gutter_image_bottomdown2",
        "roads_image_bottomdown1",
        "road_image_bottomdown2",
        "general_image_bottomdown1",
        "general_image_bottomdown2",
        "general_info_left_image",
        "toilet_info_left_image",
        "waste_management_info_left_image",
        "water_info_left_image",
        "roads_and_access_info_left_image",
        "drainage_info_left_image",
        "gutter_info_left_image",
        "drainage_report_image",
        "electricity_info_left_image",
        "electricity_image_bottomdown1",
        "electricity_image_bottomdown2",
    ]

    avni_images = {}

    for field in image_fields:
        value = str(rim_record.get(field, ""))

        if value.startswith("https://s3.ap-south-1.amazonaws.com/"):
            avni_images[field] = value
        elif "ShelterPhotos" in value:
            rim_record[field] = SHELTER_MEDIA_PREFIX + value

    if not avni_images or not sign:
        return rim_record

    token = get_avni_token()

    with ThreadPoolExecutor(max_workers=6) as executor:
        for key, url in executor.map(
            lambda item: _fetch_signed_url(item[0], item[1], token), avni_images.items()
        ):
            rim_record[key] = url

    return rim_record


def with_version(context, slum_id, version):
    """map_rim_data rebuilds the context, so the version keys are re-attached."""
    context["version"] = version
    context["version_choices"] = versioning.rim_choices_for(slum_id)
    return context


def rim_factsheet_view(slum_id, raw=False, version=None, pictures=True):
    """pictures=False is the quick form for the preview: no AVNI calls, no picture checks."""
    _ = raw

    slum_id = int(slum_id)
    response = {"status": False, "image": False, "_exists": False, "version": version}

    slum = Slum.objects.filter(id=slum_id).first()
    if not slum:
        return response

    response["_exists"] = True
    response.update(get_rim_factsheet_detail(slum_id, version))
    if response.get("data") == "NA":
        return with_version(response, slum_id, version)

    response["status"] = len(response) > 2

    response.update(
        {
            "city_name": slum.electoral_ward.administrative_ward.city.name.city_name,
            "admin_ward": slum.electoral_ward.administrative_ward.name,
            "electoral_ward": slum.electoral_ward.name,
            "slum_name": slum.name,
        }
    )

    if version is None:
        rim_image = without_dates(Rapid_Slum_Appraisal.objects.filter(slum_name=slum).values().first() or {})
    else:
        _, rim_image = versioning.rim_at(slum_id, version)
    if not rim_image:
        response["_exists"] = False
        return with_version(response, slum_id, version)

    if rim_image:
        if response.get("number_of_community_toilet_blo") == 0:
            rim_image.pop("toilet_seat_to_persons_ratio", None)
            rim_image.pop("toilet_cost", None)

        response.update(resolve_rim_images(rim_image, sign=pictures))
        response["image"] = True
        if pictures:
            check_maps(response)

    try:
        return with_version(map_rim_data(response, check_maps_now=pictures), slum_id, version)
    finally:
        reachable_maps.answers = {}
