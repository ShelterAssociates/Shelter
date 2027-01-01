"""The household rows of the Progress tracking grid, shared by the old page and the new sheet.

Behaviour is the one `mastersheet.views.masterSheet` always had; only the request handling moved out.
"""

import datetime
import logging

from django.conf import settings
from django.db import connection

from graphs.models import FollowupData, HouseholdData
from mastersheet.models import (
    CommunityMobilization,
    CommunityMobilizationActivityAttendance,
    InvoiceItems,
    SBMUpload,
    ToiletConstruction,
    household_list,
)
from mastersheet.writeoff import WRITTEN_OFF, frozen_q, has_column
from master.models import Slum
from photos.views import protected_media_url
from sponsor.models import SponsorProjectDetails

logger = logging.getLogger(__name__)

NO_RHS = "#eba6fc"

FACTSHEET_KEYS = [
    "group_vq77l17/Household_number",
    "group_ne3ao98/Have_you_upgraded_yo_ng_individual_toilet",
    "group_ne3ao98/Cost_of_upgradation_in_Rs",
    "group_ne3ao98/Where_the_individual_ilet_is_connected_to",
    "group_ne3ao98/Use_of_toilet",
    "_attachments",
    "ff_uuid",
    "Family_Photo",
    "Toilet_Photo",
]

OCCUPIED_KEYS = [
    "rhs_uuid",
    "Date_of_survey",
    "Name_s_of_the_surveyor_s",
    "Functioning of the structure",
    "Are you willing to share the household information ?",
    "Type_of_structure_occupancy",
    "Type_of_unoccupied_house",
    "Parent_household_number",
    "group_og5bx85/Full_name_of_the_head_of_the_household",
    "group_el9cl08/Enter_the_10_digit_mobile_number",
    "group_el9cl08/Aadhar_number",
    "group_el9cl08/Number_of_household_members",
    "group_el9cl08/Do_you_have_any_girl_child_chi",
    "group_el9cl08/How_many",
    "group_el9cl08/Type_of_structure_of_the_house",
    "group_el9cl08/Ownership_status_of_the_house",
    "group_el9cl08/House_area_in_sq_ft",
    "group_el9cl08/Type_of_water_connection",
    "group_el9cl08/Facility_of_solid_waste_collection",
    "Plus code of the house",
    "Plus Code Part",
]

UNOCCUPIED_KEYS = [
    "rhs_uuid",
    "Date_of_survey",
    "Name_s_of_the_surveyor_s",
    "Type_of_structure_occupancy",
    "group_og5bx85/Type_of_survey",
    "Plus code of the house",
    "Plus Code Part",
    "Functioning of the structure",
    "Are you willing to share the household information ?",
]

TOILET_FIELDS = [
    "slum",
    "slum__name",
    "household_number",
    "agreement_date_str",
    "agreement_cancelled",
    "septic_tank_date_str",
    "phase_one_material_date_str",
    "phase_two_material_date_str",
    "phase_three_material_date_str",
    "completion_date_str",
    "status",
    "comment",
    "pocket",
    "p1_material_shifted_to",
    "p2_material_shifted_to",
    "p3_material_shifted_to",
    "st_material_shifted_to",
    "id",
]

TOILET_DATES = {
    "phase_one_material_date_str": "to_char(phase_one_material_date, 'YYYY-MM-DD ')",
    "phase_two_material_date_str": "to_char(phase_two_material_date, 'YYYY-MM-DD ')",
    "phase_three_material_date_str": "to_char(phase_three_material_date, 'YYYY-MM-DD ')",
    "septic_tank_date_str": "to_char(septic_tank_date, 'YYYY-MM-DD ')",
    "agreement_date_str": "to_char(agreement_date, 'YYYY-MM-DD ')",
    "completion_date_str": "to_char(completion_date, 'YYYY-MM-DD ')",
}

SBM_FIELDS = [
    "slum",
    "slum__name",
    "household_number",
    "name",
    "application_id",
    "photo_uploaded",
    "created_date_str",
    "id",
    "phone_number",
    "aadhar_number",
    "photo_verified",
    "photo_approved",
    "application_verified",
    "application_approved",
    "sbm_comment",
]


def normalize_household_number(value):
    """Household number as a comparison key: leading zeros stripped, letters kept ('0749A' -> '749A')."""
    if value is None:
        return None
    s = str(value).strip()
    stripped = s.lstrip("0")
    return stripped if stripped else "0"


def factsheet_by_household(household_data):
    """{normalised household number: factsheet columns} keyed by the row the
    ff_data is stored on, not by the number typed inside the form."""
    rows = {}
    for record in household_data:
        if not record.ff_data:
            continue
        rows[normalize_household_number(record.household_number)] = {
            key: record.ff_data[key] for key in FACTSHEET_KEYS if key in record.ff_data
        }
    return rows


def to_date(s):
    if s is not None:
        return datetime.datetime.strptime(s.strip(), "%Y-%m-%d").date()
    return None


def is_delayed(s):
    if s and len(s) != 0:
        return (datetime.date.today() - to_date(s)).days > 8
    return False


def registration_row(record):
    """RHS columns of one HouseholdData row; occupied houses carry the full set."""
    rhs = record.rhs_data or {}
    if rhs.get("Type_of_structure_occupancy") == "Occupied house":
        data = {key: rhs[key] for key in OCCUPIED_KEYS if key in rhs}
        data["group_og5bx85/Type_of_survey"] = "RHS"
    else:
        data = {key: rhs[key] for key in UNOCCUPIED_KEYS if key in rhs}
    data["Household_number"] = record.household_number
    data["Household_id"] = record.id
    return data


def latest_followups(slum_id):
    """{household: newest FollowupData values} for a slum."""
    latest = {}
    for row in FollowupData.objects.filter(slum=slum_id).values("household_number", "followup_data", "submission_date"):
        key = normalize_household_number(row["household_number"])
        if key not in latest or latest[key]["submission_date"] < row["submission_date"]:
            latest[key] = {"submission_date": row["submission_date"], "followup_data": row["followup_data"]}
    return latest


def delay_flag(row):
    """The colour of the first late phase (more than 8 days since the previous one), as the old grid shows it."""
    flag = ""
    if row["agreement_date_str"] is None or row["status"] == "Agreement cancel":
        return flag
    if row["phase_one_material_date_str"] is None and is_delayed(row["agreement_date_str"]):
        flag = "#f9a4a4"
    if row["phase_two_material_date_str"] is None and is_delayed(row["phase_one_material_date_str"]):
        flag = "#f2f29f"
    if row["phase_one_material_date_str"] != row["phase_three_material_date_str"]:
        if row["phase_three_material_date_str"] is None and is_delayed(row["phase_two_material_date_str"]):
            flag = "#aaf9a4"
        if row["completion_date_str"] is None and is_delayed(row["phase_three_material_date_str"]):
            flag = "#aaa4f4"
    elif row["completion_date_str"] is None and is_delayed(row["phase_two_material_date_str"]):
        flag = "#aaa4f4"
    return flag


def avni_write_offs(slum_id):
    """Ids of the houses written off in Avni: never late. Old write-offs keep the colour they always had on the old page."""
    if not has_column(connection):      # the code is there before the migration ran
        return set()
    return set(ToiletConstruction.objects.filter(slum_id=slum_id, status=WRITTEN_OFF).exclude(frozen_q()).values_list("id", flat=True))


def toilet_rows(slum_id):
    rows = ToiletConstruction.objects.extra(select=TOILET_DATES).filter(slum__id=slum_id).values(*TOILET_FIELDS)
    from_avni = avni_write_offs(slum_id) if any(row["status"] == WRITTEN_OFF for row in rows) else ()
    found = {}
    for row in rows:
        if row["status"] is not None and row["status"].strip() != "":
            row["status"] = ToiletConstruction.get_status_display(row["status"])
            row["delay_flag"] = ""
        flag = delay_flag(row) if row["id"] not in from_avni else ""
        if flag:
            row["delay_flag"] = flag
        found[normalize_household_number(row["household_number"])] = row
    return found


def placeholder(number):
    return {"Household_number": number, "_id": "", "ff_id": "", "no_rhs_flag": NO_RHS}


def factsheet_links(row):
    """Photo and factsheet links: Kobo attachments through photos:protected_media, else the AVNI visit."""
    if "_attachments" in row and len(row["_attachments"]) != 0:
        folder = "shelter/attachments/" + "/".join(row["_attachments"][0]["filename"].split("/")[2:-1])
        if "Toilet_Photo" in row:
            row["toilet_photo_url"] = protected_media_url(folder + "/" + row["Toilet_Photo"])
        if "Family_Photo" in row:
            row["family_photo_url"] = protected_media_url(folder + "/" + row["Family_Photo"])
    elif "ff_uuid" in row:
        visit = settings.AVNI_URL + "#/app/subject/viewProgramEncounter?uuid=" + str(row["ff_uuid"])
        row["toilet_photo_url"] = visit
        row["family_photo_url"] = visit
    if "ff_uuid" in row:
        row["ff_url"] = settings.AVNI_URL + "/#/app/subject/viewProgramEncounter?uuid=" + str(row["ff_uuid"])


def household_rows(slum_id, fetch_rhs=True, fetch_ff=True):
    """One dict per household of a slum: registration, follow-up, factsheet, toilet, SBM, mobilisation
    and invoice columns, keyed as the Progress tracking grid's columns expect."""
    slum = Slum.objects.get(pk=slum_id)
    funder_codes = [
        ({normalize_household_number(code) for code in funder.household_code}, funder.sponsor_project.name)
        for funder in SponsorProjectDetails.objects.filter(slum__name=str(slum.name)).exclude(sponsor__id=10)
        .select_related("sponsor_project")
        if funder.household_code is not None
    ]
    household_data = HouseholdData.objects.filter(slum__id=slum.id)
    followups = {}
    if fetch_rhs:
        formdict = [registration_row(record) for record in household_data]
        followups = latest_followups(slum.id)
    else:
        formdict = [
            {"Household_number": x.household_number, "id": x.id, "rhs_uuid": x.rhs_data.get("rhs_uuid")}
            for x in household_data if x.rhs_data is not None
        ]
    factsheets = factsheet_by_household(household_data) if fetch_ff else {}
    toilets = toilet_rows(slum.id)
    sbm = {
        normalize_household_number(row["household_number"]): row
        for row in SBMUpload.objects.extra(select={"created_date_str": "to_char(created_date, 'YYYY-MM-DD ')"})
        .filter(slum__id=slum.id).values(*SBM_FIELDS)
    }
    rows = {normalize_household_number(x["Household_number"]): x for x in formdict}

    if settings.INVOICES_READ_NEW:
        from invoices import billed

        for (number, material), (bill_number, bill_id) in billed.numbers_by_material(slum.id).items():
            row = rows.setdefault(number, placeholder(number))
            row["invoice_number" + material] = bill_number
            row[material + " Invoice Number_id"] = bill_id
    else:
        for item in InvoiceItems.objects.filter(slum__id=slum.id).select_related("invoice", "material_type"):
            for number in household_list(item.household_numbers):
                number = normalize_household_number(number)
                row = rows.setdefault(number, placeholder(number))
                row["invoice_number" + str(item.material_type)] = item.invoice.invoice_number
                row[str(item.material_type) + " Invoice Number_id"] = item.invoice.id

    for item in CommunityMobilizationActivityAttendance.objects.filter(slum_id=slum.id).select_related("activity_type"):
        number = normalize_household_number(item.household_number)
        row = rows.setdefault(number, placeholder(number))
        row[item.activity_type.name] = str(item.date_of_activity)
        row[str(item.activity_type.name) + "_id"] = item.id

    activities = CommunityMobilization.objects.extra(
        select={"activity_date_str": "to_char(activity_date, 'YYYY-MM-DD ')"}
    ).filter(slum__id=slum.id).select_related("activity_type")
    for item in activities:
        for number in [n for n in (item.household_number or []) if n != ""]:
            number = normalize_household_number(number)
            row = rows.setdefault(number, placeholder(number))
            row[item.activity_type.name] = item.activity_date_str
            row[str(item.activity_type.name) + "_id"] = item.id

    for number, values in sbm.items():
        row = rows.setdefault(number, placeholder(number))
        row.update(values)
        row["sbm_id_" + number] = values["id"]

    for number, values in toilets.items():
        row = rows.setdefault(number, placeholder(number))
        row.update(values)
        row["tc_id_" + number] = values["id"]

    for key, row in rows.items():
        shifted = [row.get(field) for field in ("p1_material_shifted_to", "p2_material_shifted_to",
                                                "p3_material_shifted_to", "st_material_shifted_to")]
        row["material_shifts"] = "#f9cb9f" if any(shifted) else None
        kept_id = row.get("_id")
        row["slum__name"] = slum.name
        row["ff_id"] = None
        row["ff_xform_id_string"] = None
        row["Household_number"] = normalize_household_number(row["Household_number"])
        if fetch_ff:
            if key in factsheets:
                row.update(factsheets[key])
                row["OnfieldFactsheet"] = "Yes"
                row["_id"] = kept_id
                row["ff_id"] = factsheets[key]
            factsheet_links(row)
        if fetch_rhs:
            followup = followups.get(key)
            if followup and row.get("Type_of_structure_occupancy") == "Occupied house":
                data = followup["followup_data"]
                if "group_oi8ts04/Current_place_of_defecation" in data:
                    data["current place of defecation"] = data["group_oi8ts04/Current_place_of_defecation"]
                row.update(data)
            if row.get("status") == "Completed":
                row["current place of defecation"] = "Toilet by SA"
                row["group_oi8ts04/Status_of_toilet_under_SBM"] = ""
                row["group_oi8ts04/Which_Community_Toil_r_family_members_use"] = ""
        for codes, name in funder_codes:
            if row["Household_number"] in codes:
                row["Funder"] = name

    result = list(rows.values())
    for row in result:
        agreement = row.get("agreement_date_str")
        if row.get("current place of defecation") in ("SBM (Installment)", "Own toilet") and agreement and len(agreement) > 1:
            row["incorrect_cpod"] = "incorrect_cpod"
    return result
