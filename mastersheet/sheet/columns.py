"""Column lists of the mastersheet grids."""


def household_columns():
    """The Progress tracking grid columns, hidden flag columns first (a new list on every call)."""
    return [
        {"data": "a_missing", "title": "a_missing", "bVisible": False},  # 0
        {"data": "p1_missing", "title": "p1_missing", "bVisible": False},
        {"data": "p2_missing", "title": "p2_missing", "bVisible": False},
        {"data": "p3_missing", "title": "p3_missing", "bVisible": False},  # 3
        {"data": "a_amb", "title": "a_amb", "bVisible": False},  # 4
        {"data": "p1_amb", "title": "p1_amb", "bVisible": False},  # 5
        {"data": "p2_amb", "title": "p2_amb", "bVisible": False},  # 6
        {"data": "p3_amb", "title": "p3_amb", "bVisible": False},  # 7
        {"data": "c_amb", "title": "c_amb", "bVisible": False},  # 8
        {"data": "delay_flag", "title": "delay_flag", "bVisible": False},  # 9
        {"data": "status", "title": "Dummy Status", "bVisible": False},  # 10
        {"data": "no_rhs_flag", "title": "no_rhs_flag", "bVisible": False},  # 11
        {"data": "material_shifts", "title": "Material Shifts", "bVisible": False},
        {"data": "incorrect_cpod", "title": "Incorrect CPoD", "bVisible": False},
        {"data": "slum__name", "title": "Slum Name", "bVisible": False},
        {
            "data": "Household_number",
            "title": "Household Number",
            "className": "add_hyperlink",
        },  # 1
        {"data": "Date_of_survey", "title": "Date of Survey"},
        {"data": "Name_s_of_the_surveyor_s", "title": "Name of the Surveyor"},
        {"data": "Functioning of the structure", "title": "Functioning of the structure"},
        {"data": "Are you willing to share the household information ?", "title": "Willing to share household info"},
        {"data": "Type_of_structure_occupancy", "title": "Type of structure occupancy"},
        {"data": "Plus code of the house", "title": "Plus code of the house"},
        {"data": "Plus Code Part", "title": "Plus Code Part"},
        {"data": "Type_of_unoccupied_house", "title": "Type of unoccupied house"},  # 5
        {"data": "Parent_household_number", "title": "Parent household number"},
        {
            "data": "group_og5bx85/Full_name_of_the_head_of_the_household",
            "title": "Full name of the head of the household",
        },
        {"data": "group_og5bx85/Type_of_survey", "title": "Type of the survey"},
        {
            "data": "group_el9cl08/Enter_the_10_digit_mobile_number",
            "title": "Mobile number",
        },
        {"data": "group_el9cl08/Aadhar_number", "title": "Aadhar card number"},  # 10
        {
            "data": "group_el9cl08/Number_of_household_members",
            "title": "Number of household members",
        },
        {
            "data": "group_el9cl08/Do_you_have_any_girl_child_chi",
            "title": "Do you have any girl child/children under the age of 18?",
        },
        {"data": "group_el9cl08/How_many", "title": "How many?"},
        {
            "data": "group_el9cl08/Type_of_structure_of_the_house",
            "title": "Type of structure of the house",
        },
        {
            "data": "group_el9cl08/Ownership_status_of_the_house",
            "title": "Ownership status of the house",
        },  # 15
        {"data": "group_el9cl08/House_area_in_sq_ft", "title": "House area in sq. ft."},
        {
            "data": "group_el9cl08/Type_of_water_connection",
            "title": "Type of water connection",
        },
        {
            "data": "group_el9cl08/Facility_of_solid_waste_collection",
            "title": "Facility of solid waste management",
        },
        {
            "data": "group_el9cl08/Does_any_household_m_n_skills_given_below",
            "title": "Does any household member have any of the construction skills give below?",
        },
        {
            "data": "group_oi8ts04/Have_you_applied_for_individua",
            "title": "Have you applied for an individual toilet under SBM?",
        },  # 20
        {
            "data": "group_oi8ts04/How_many_installments_have_you",
            "title": "How many installments have you received?",
        },
        {
            "data": "group_oi8ts04/When_did_you_receive_ur_first_installment",
            "title": "When did you receive your first installment?",
        },
        {
            "data": "group_oi8ts04/When_did_you_receive_r_second_installment",
            "title": "When did you receive your second installment?",
        },
        {
            "data": "group_oi8ts04/When_did_you_receive_ur_third_installment",
            "title": "When did you receive your third installment?",
        },
        {
            "data": "group_oi8ts04/If_built_by_contract_ow_satisfied_are_you",
            "title": "If built by a contractor, how satisfied are you?",
        },  # 25
        {
            "data": "group_oi8ts04/Status_of_toilet_under_SBM",
            "title": "Status of toilet under SBM?",
        },
        {
            "data": "group_oi8ts04/What_was_the_cost_in_to_build_the_toilet",
            "title": "What was the cost incurred to build the toilet?",
        },
        {"data": "current place of defecation", "title": "Current place of defecation"},
        {
            "data": "group_oi8ts04/Which_Community_Toil_r_family_members_use",
            "title": "Which CTB",
        },  # 29
        {
            "data": "group_oi8ts04/Is_there_availabilit_onnect_to_the_toilets",
            "title": "Is there availability of drainage to connect to the toilet?",
        },  # 30 new
        {
            "data": "group_oi8ts04/Are_you_interested_in_an_indiv",
            "title": "Are you interested in an individual toilet?",
        },  # 30
        {
            "data": "group_oi8ts04/What_kind_of_toilet_would_you_likes",
            "title": "What kind of toilet would you like?",
        },
        {
            "data": "group_oi8ts04/Under_what_scheme_wo_r_toilet_to_be_built",
            "title": "Under what scheme would you like your toilet to be built?",
        },
        {"data": "group_oi8ts04/If_yes_why", "title": "If yes, why?"},
        {"data": "group_oi8ts04/If_no_why", "title": "If no, why?"},
        {
            "data": "group_oi8ts04/What_is_the_toilet_connected_to",
            "title": "What is the toilet connected to?",
        },  # 35
        {
            "data": "group_oi8ts04/Who_all_use_toilets_in_the_hou",
            "title": "Who all use toilets in the household?",
        },
        {
            "data": "group_oi8ts04/Reason_for_not_using_toilet",
            "title": "Reason for not using toilet",
        },
        {"data": "OnfieldFactsheet", "title": "Factsheet onfield"},
        {
            "data": "group_ne3ao98/Have_you_upgraded_yo_ng_individual_toilet",
            "title": "Have you upgraded your toilet/bathroom/house while constructing individual toilet?",
        },
        {
            "data": "group_ne3ao98/Cost_of_upgradation_in_Rs",
            "title": "House renovation cost",
        },  # 40
        {
            "data": "group_ne3ao98/Where_the_individual_ilet_is_connected_to",
            "title": "Where the individual toilet is connected to?",
        },
        {"data": "group_ne3ao98/Use_of_toilet", "title": "Use of toilet"},
        {"data": "family_photo_url", "title": "Family Photo"},
        {"data": "toilet_photo_url", "title": "Toilet Photo"},
        {"data": "name", "title": "SBM Applicant Name"},
        {"data": "application_id", "title": "Application ID"},  # 47
        {"data": "phone_number", "title": "Phone Number"},
        {"data": "aadhar_number", "title": "Aadhar Number"},
        {"data": "photo_uploaded", "title": "Is toilet photo uploaded on site?"},
        {"data": "photo_verified", "title": "Photo Verified"},
        {"data": "photo_approved", "title": "Photo Approved"},  # 52
        {"data": "application_verified", "title": "Application Verified"},
        {"data": "application_approved", "title": "Application Approved"},
        {"data": "sbm_comment", "title": "SBM Comment"},
        {"data": "agreement_date_str", "title": "Date of Agreement"},
        {"data": "agreement_cancelled", "title": "Agreement Cancelled?"},
        {"data": "septic_tank_date_str", "title": "Date of septic tank supplied"},  # 57
        {
            "data": "phase_one_material_date_str",
            "title": "Date of first phase material",
        },
        {
            "data": "phase_two_material_date_str",
            "title": "Date of second phase material",
        },
        {
            "data": "phase_three_material_date_str",
            "title": "Date of third phase material",
        },  # 60
        {"data": "completion_date_str", "title": "Construction Completion Date"},
        {
            "data": "p1_material_shifted_to",
            "title": "Phase one material shifted to",
        },  ##62
        {
            "data": "p2_material_shifted_to",
            "title": "Phase two material shifted to",
        },  ##63
        {
            "data": "p3_material_shifted_to",
            "title": "Phase three material shifted to",
        },  ##64
        {"data": "st_material_shifted_to", "title": "Septick tank shifted to"},  ##65
        {"data": "Funder", "title": "Funder (Project Name)"},  # 67#66
        {"data": "status", "title": "Final Status"},  ##67
        {"data": "pocket", "title": "Pocket"},
        {"data": "comment", "title": "Comment"},
        # Append community mobilization here #
        # Append vendor type here #
    ]


LEGACY_GROUPS = (
    ("rhs", "Registration (RHS)", 22),
    ("followup", "Follow-up", 19),
    ("factsheet", "Family factsheet", 7),
    ("sbm", "SBM", 10),
    ("construction", "Construction status", 15),
)
HIDDEN = 15
AMOUNT_KEYS = ("p1_amount", "p2_amount", "st_amount", "p3_amount")
PHASE_TITLES = (("p1", "Phase 1"), ("p2", "Phase 2"), ("st", "Septic tank"), ("p3", "Phase 3 (door)"))
LINK_KEYS = (
    "Household_id", "rhs_uuid", "ff_url", "ff_uuid", "family_photo_url", "toilet_photo_url", "no_rhs_flag",
    "delay_flag", "material_shifts", "incorrect_cpod", "checks", "a_missing", "p1_missing", "p2_missing",
    "p3_missing", "a_amb", "p1_amb", "p2_amb", "p3_amb", "c_amb", "tc_id", "sbm_id",
    "received_phases",
)


def column(key, title, kind=""):
    return {"data": key, "title": title, "kind": kind}


def phase_columns(fields):
    return [column(phase + "_" + field, name + " " + title, kind)
            for phase, name in PHASE_TITLES for field, title, kind in fields]


MOVED_COLUMNS = [
    column("received_from", "Received from"),
    column("extra_material", "Extra material"),
    column("material_total", "Material total"),
]

NEW_GROUPS = (
    ("progress", "Toilet progress", [
        column("toilet_form", "Toilet form"),
        column("material_support_type", "Material support type"),
        column("p1_items", "Phase 1 items"),
        column("p2_items", "Phase 2 items"),
        column("late", "Late", "flag"),
        column("not_given", "Not given", "flag"),
        column("completion_delayed", "Completion delayed"),
        column("connected_on", "Connected to drainage", "date"),
        column("in_use", "In use"),
        column("sa_logo", "SA logo"),
        column("shifted", "Material shifted?"),
        column("shifted_to", "Shifted to"),
        column("shifted_on", "Shifted on"),
    ] + MOVED_COLUMNS + [
        column("both_forms", "On both forms", "flag"),
    ] + phase_columns((("vendors", "vendors", ""),))),
    ("monitoring", "Monitoring", phase_columns((
        ("monitoring", "monitoring", "status"), ("monitored_on", "monitored on", "date"),
    )) + [
        column("mon_visits", "Monitoring visits", "number"),
        column("mon_last", "Last monitoring", "date"),
        column("mon_stage", "Construction stage"),
        column("mon_in_use", "Toilet in use"),
        column("mon_satisfied", "Satisfied"),
        column("mon_repair", "Repair needed"),
        column("mon_issue", "Issue"),
    ]),
    ("deliveries", "Deliveries, challans and invoices", phase_columns((
        ("delivered", "delivered", "date"), ("challans", "challans", "number"), ("challan_dates", "challan dates", ""),
        ("invoices", "invoices", ""), ("paid", "paid", "paid"),
    ))),
    ("summary", "Summary view", [
        column("invoice_phase_1", "Invoiced phase 1"),
        column("invoice_phase_2", "Invoiced phase 2"),
        column("invoice_phase_3", "Invoiced phase 3"),
        column("activities", "Mobilisation activities attended", "number"),
        column("assign_status", "Factsheet assign status"),
        column("verification", "Data verification"),
    ]),
    ("household_programmes", "Programmes and members", [
        column("programmes", "Programmes enrolled"),
        column("visits_total", "Visits recorded", "number"),
        column("members", "Members", "number"),
        column("members_women", "Women and girls", "number"),
        column("members_girls", "Girls under 18", "number"),
        column("members_mhm", "In menstrual hygiene programme", "number"),
    ]),
)

MHM_COLUMNS = [
    column("members", "Members", "number"),
    column("members_women", "Women and girls", "number"),
    column("members_girls", "Girls under 18", "number"),
    column("mhm_enrolled", "In MHM programme", "number"),
    column("mhm_exited", "Left the programme", "number"),
    column("mhm_cup_given", "Cups given", "number"),
    column("mhm_first_cup", "First cup given", "date"),
    column("mhm_followups", "Follow-ups made", "number"),
    column("mhm_last_followup", "Last follow-up", "date"),
    column("mhm_last_answers", "Cup used (latest answer per member)"),
    column("mhm_cup_status", "Cup follow-up", "status"),
    column("mhm_take_back", "Cups to take back", "number"),
    column("mhm_overdue", "Follow-ups overdue", "number"),
    column("mhm_done", "Done - using", "number"),
    column("mhm_impact", "Impact assessment"),
]

MOBILISATION_COLUMNS = [
    column("activities", "Activities attended", "number"),
    column("mob_last", "Last activity", "date"),
    column("mob_attended", "Activities"),
    column("mob_missing", "Not yet attended"),
]

# One screen a field team can work from: who lives there, where the toilet stands, MHM, mobilisation and what
# needs a look. Every key also lives in its own section; the export of a view lists each column once.
OVERVIEW_COLUMNS = [
    column("group_og5bx85/Full_name_of_the_head_of_the_household", "Head of household"),
    column("Type_of_structure_occupancy", "Occupancy"),
    column("Date_of_survey", "RHS date", "date"),
    column("members", "Members", "number"),
    column("current place of defecation", "Place of defecation"),
    column("agreement_date_str", "Agreement", "date"),
    column("phase_one_material_date_str", "Phase 1", "date"),
    column("phase_two_material_date_str", "Phase 2", "date"),
    column("phase_three_material_date_str", "Phase 3 (door)", "date"),
    column("completion_date_str", "Completed on", "date"),
    column("not_given", "Not given", "flag"),
    column("status", "Toilet status"),
    column("in_use", "In use"),
    column("mon_status", "Monitoring", "status"),
    column("mhm_enrolled", "In MHM programme", "number"),
    column("mhm_cup_status", "Cup follow-up", "status"),
    column("activities", "Mobilisation activities", "number"),
    column("Funder", "Funder"),
    column("verification", "Data verification"),
    column("check_titles", "Needs a look", "checks"),
]

EXTRA_GROUPS = (
    ("overview", "Overview", OVERVIEW_COLUMNS),
    ("mhm", "Menstrual hygiene (MHM)", MHM_COLUMNS),
    ("mobilisation_summary", "Mobilisation summary", MOBILISATION_COLUMNS),
)

# The page's tabs: each is a preset of sections, priority first. The team can still switch any section on or off.
TABS = (
    ("overview", "Overview", ("overview",)),
    ("rhs", "RHS", ("rhs", "followup", "factsheet", "household_programmes", "visits")),
    ("toilet", "Toilet", ("construction", "progress", "deliveries", "summary", "sbm", "invoices")),
    ("mhm", "MHM", ("mhm",)),
    ("mobilisation", "Mobilisation", ("mobilisation_summary", "mobilisation")),
    ("monitoring", "Monitoring", ("monitoring",)),
    ("everything", "All columns", None),
)
# Sections the "All columns" tab and the full exports leave out because their columns repeat other sections.
REPEATS = ("overview",)


def tab_groups(key, groups):
    """Group keys of a tab; None (All columns) means every section that does not repeat another."""
    for tab_key, _, keys in TABS:
        if tab_key == key:
            if keys is None:
                return [g["key"] for g in groups if g["key"] not in REPEATS]
            return list(keys)
    return []


def sheet_groups(activity_names, material_names, visit_types):
    """Column groups of the new sheet: the old grid's sections, then the new ones."""
    legacy = household_columns()
    groups = [{"key": "house", "title": "Household", "columns": [column("Household_number", "House")]}]
    for key, title, cols in EXTRA_GROUPS[:1]:
        groups.append({"key": key, "title": title, "columns": list(cols)})
    start = HIDDEN + 1
    for key, title, size in LEGACY_GROUPS:
        cols = [column(c["data"], c["title"]) for c in legacy[start:start + size]]
        groups.append({"key": key, "title": title, "columns": cols})
        start += size
    groups.append({"key": "mobilisation", "title": "Community mobilisation",
                   "columns": [column(name, name, "date") for name in activity_names]})
    groups.append({"key": "invoices", "title": "Invoice numbers",
                   "columns": [column("invoice_number" + name, name + " invoice") for name in material_names]})
    for key, title, cols in NEW_GROUPS:
        groups.append({"key": key, "title": title, "columns": cols})
    for key, title, cols in EXTRA_GROUPS[1:]:
        groups.append({"key": key, "title": title, "columns": list(cols)})
    groups.append({"key": "visits", "title": "Visits by form",
                   "columns": [column("visit:" + name, name) for name in visit_types]})
    return groups


def kept(key):
    """Keys sent with each row besides the columns: link ids and flags."""
    if key in ("_id", "ff_id"):
        return False
    return key in LINK_KEYS or key.endswith("_id") or key in AMOUNT_KEYS
