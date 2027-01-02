"""Which mastersheet columns may leave for a laptop. Whatever is not named here stays on the server."""

import re

from mastersheet.sheet.columns import AMOUNT_KEYS, LINK_KEYS, household_columns, sheet_groups
from qgis_link.models import Profile

PERSONAL_KEYS = (
    "group_og5bx85/Full_name_of_the_head_of_the_household", "group_el9cl08/Enter_the_10_digit_mobile_number",
    "group_el9cl08/Aadhar_number", "name", "phone_number", "aadhar_number",
)
# Which house got a menstrual cup, and when. Off until an administrator ticks it, like a personal detail.
CUP_KEYS = ("mhm_cup_given", "mhm_first_cup")
CUP_GROUP = "mhm"
OWN_TICK_KEYS = PERSONAL_KEYS + CUP_KEYS
# "overview" repeats other groups and holds the name; "mhm" is menstrual hygiene data of one house: only CUP_KEYS may leave it.
NEVER_GROUPS = ("invoices", "deliveries", "overview", "mhm")
NEVER_KEYS = tuple(AMOUNT_KEYS) + (
    "family_photo_url", "toilet_photo_url", "ff_url", "ff_uuid", "rhs_uuid", "Household_id", "tc_id", "sbm_id",
    "check_titles", "members_mhm", "mon_issue",
)
DYNAMIC_GROUPS = ("mobilisation", "visits")
STARTING_GROUPS = ("rhs", "followup", "factsheet", "sbm", "construction", "progress", "monitoring", "summary",
                   "household_programmes", "mobilisation", "visits")
OFFERED_GROUPS = STARTING_GROUPS + ("mobilisation_summary",)
STARTING_HELD_BACK = ("Name_s_of_the_surveyor_s", "comment", "sbm_comment", "application_id", "Funder", "verification",
                      "group_oi8ts04/If_yes_why", "group_oi8ts04/If_no_why", "group_oi8ts04/Reason_for_not_using_toilet")
STARTING_NAME = "GIS standard"

VISIT_PREFIX = "visit:"
# Menstrual hygiene is not shared, so a form or activity about it is not shared by its name either.
HEALTH_WORDS = re.compile(r"menstru|masik|(?<![a-z])(?:m\.?h\.?m|cups?)(?![a-z])|मासिक|पाळी|मेन्स्ट्रु|कप(?!ड)", re.IGNORECASE)

DATE_KEYS = (
    "Date_of_survey", "agreement_date_str", "septic_tank_date_str", "phase_one_material_date_str",
    "phase_two_material_date_str", "phase_three_material_date_str", "completion_date_str",
    "group_oi8ts04/When_did_you_receive_ur_first_installment",
    "group_oi8ts04/When_did_you_receive_r_second_installment",
    "group_oi8ts04/When_did_you_receive_ur_third_installment",
)
NUMBER_KEYS = (
    "group_el9cl08/Number_of_household_members", "group_el9cl08/How_many", "group_el9cl08/House_area_in_sq_ft",
    "group_oi8ts04/What_was_the_cost_in_to_build_the_toilet", "group_ne3ao98/Cost_of_upgradation_in_Rs", "pocket",
)
YES_NO_KEYS = (
    "photo_uploaded", "photo_verified", "photo_approved", "application_verified", "application_approved",
    "agreement_cancelled", "OnfieldFactsheet", "completion_delayed", "in_use", "sa_logo", "both_forms",
    "invoice_phase_1", "invoice_phase_2", "invoice_phase_3",
)


def fixed_groups():
    """The mastersheet's groups with the columns that are the same for every slum."""
    return sheet_groups([], [], [])


def fixed_keys():
    keys = {column["data"] for group in fixed_groups() for column in group["columns"]}
    return keys | {column["data"] for column in household_columns()} | set(LINK_KEYS) | set(NEVER_KEYS)


def kinds():
    found = {column["data"]: column.get("kind") for group in fixed_groups() for column in group["columns"]}
    found = {key: kind if kind in ("date", "number") else "text" for key, kind in found.items()}
    for kind, keys in (("date", DATE_KEYS), ("number", NUMBER_KEYS), ("yes_no", YES_NO_KEYS)):
        found.update({key: kind for key in keys})
    return found


def kind_of(column):
    """The answer's kind of one of chosen_columns()."""
    return kinds().get(column["data"], "date" if column["group"] == "mobilisation" else "text")


def ticked(value):
    """A profile's list as a set; anything else a table could hold there counts as nothing ticked."""
    return {key for key in value if isinstance(key, str)} if isinstance(value, (list, tuple)) else set()


def shared_groups(profile):
    """Group keys this profile shares, in the mastersheet's order."""
    chosen = ticked(profile.groups)
    found = [group["key"] for group in fixed_groups() if group["key"] in chosen and group["key"] in OFFERED_GROUPS]
    return found + ([CUP_GROUP] if ticked(profile.personal) & set(CUP_KEYS) else [])


def dynamic_column_may_leave(group_key, key, known):
    """An activity or form names its own column, so its name must not be the key of a real one ("name", "comment")."""
    if HEALTH_WORDS.search(key):
        return False
    if group_key == "visits":
        return key.startswith(VISIT_PREFIX)
    return key not in known and not key.endswith("_id") and not key.startswith(("invoice_number", "group_", "_"))


def may_leave(key, profile):
    """The last question before a value is sent, asked again whatever was decided before."""
    if key in NEVER_KEYS:
        return False
    return key not in OWN_TICK_KEYS or key in ticked(profile.personal)


def chosen_columns(profile, groups):
    """The mastersheet's column dicts this profile may receive from `groups`, each key once, with "group" added.

    `groups` are the group dicts of build(), or group keys (then a dynamic group has no columns).
    """
    shared, columns_ticked, known = set(shared_groups(profile)), ticked(profile.columns), fixed_keys()
    fixed = {group["key"]: group for group in fixed_groups()}
    found, seen = [], set()
    for group in groups:
        group = fixed.get(group) if isinstance(group, str) else group
        if not group or group["key"] not in shared or (group["key"] in NEVER_GROUPS and group["key"] != CUP_GROUP):
            continue
        for column in group["columns"]:
            key = column["data"]
            if key in OWN_TICK_KEYS:
                allowed = key in ticked(profile.personal)
            elif group["key"] == CUP_GROUP:
                allowed = False
            elif group["key"] in DYNAMIC_GROUPS:
                allowed = dynamic_column_may_leave(group["key"], key, known)
            else:
                allowed = key in columns_ticked
            if allowed and key not in seen and may_leave(key, profile):
                seen.add(key)
                found.append(dict(column, group=group["key"]))
    return found


def allowed_keys(profile, groups):
    """Column keys this profile may receive from these groups (group dicts of build(), or group keys)."""
    return {column["data"] for column in chosen_columns(profile, groups)}


def shared_now(profile):
    """What the profile allows at this moment. A laptop empties whatever it holds beyond this; the columns of a dynamic
    group are not named, their group is."""
    groups = shared_groups(profile)
    return {"groups": groups, "columns": sorted(allowed_keys(profile, groups))}


def page_groups():
    """What the sharing page can offer: no group or column that never leaves, and no personal one."""
    hidden = set(NEVER_KEYS) | set(OWN_TICK_KEYS)
    return [{
        "key": group["key"], "title": group["title"], "dynamic": group["key"] in DYNAMIC_GROUPS,
        "columns": [{"key": column["data"], "title": column["title"]} for column in group["columns"]
                    if column["data"] not in hidden],
    } for group in fixed_groups() if group["key"] in OFFERED_GROUPS]


def cup_columns():
    titles = {column["data"]: column["title"] for group in fixed_groups() if group["key"] == CUP_GROUP for column in group["columns"]}
    return [{"key": key, "title": titles.get(key, key)} for key in CUP_KEYS]


def group_titles():
    """{key: title} of every group a profile can share."""
    return dict({group["key"]: group["title"] for group in page_groups()}, **{CUP_GROUP: "Menstrual cups"})


def personal_columns():
    titles = {column["data"]: column["title"] for column in household_columns()}
    return [{"key": key, "title": titles.get(key, key)} for key in PERSONAL_KEYS]


def starting_profile():
    """The first profile: every starting group, nothing personal, nothing held back. Kept when a profile exists."""
    existing = Profile.objects.order_by("id").first()
    if existing:
        return existing
    keys = [column["key"] for group in page_groups() if group["key"] in STARTING_GROUPS for column in group["columns"]
            if column["key"] not in STARTING_HELD_BACK]
    return Profile.objects.create(name=STARTING_NAME, groups=list(STARTING_GROUPS), columns=sorted(set(keys)), personal=[])
