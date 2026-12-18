"""The nightly AVNI sync (deploy/AVNI_DAILY_SYNC.sh).

Each step names its survey.switches switch (subject type, kind, program,
encounter type); a step whose switch is off is recorded as disabled, exactly
like a step disabled in the job's admin.
"""

import time

from avni import window
from avni.jobs import duplicates as duplicate_records
from avni.jobs import resume as resuming
from avni.jobs.steps import run_step
from avni.sync import households, mobilization, program_encounters, structures
from graphs.jobs import member_summary
from survey import connector, switches

MEMBER_SUBJECT_TYPE = "Family Member"
DELIVERY_REGISTER = "Material Delivery Register"
MEMBER_KINDS = ("subject", "enrolment", "program_encounter")


def sync_members(from_date=None):
    return connector.sync_kinds((MEMBER_SUBJECT_TYPE,), from_date=from_date, exclude=(), kinds=MEMBER_KINDS)


def sync_household_encounters(from_date=None):
    return connector.sync_kinds(connector.HOUSEHOLD_SUBJECT_TYPES, from_date=from_date)


def sync_material_challans(from_date=None):
    """Every challan of the Material Delivery Register, for the Sanitation desk and the mastersheet.

    The whole register each night: it is short (20 to a page), unchanged challans are skipped, and so a
    challan is never missed because another slum's was synced by hand first. It runs whatever the subject
    type's sync switch says, because the desk's challan list is read from our copy.
    """
    from avni.sync import registers

    for subject_id in registers.forget_challan_numbers():       # households a false duplicate group had held back
        connector.sync_subject(subject_id)
    return connector.sync_kind("subject", DELIVERY_REGISTER, from_date=from_date or window.FIRST_SYNC_START)


def refresh_dashboard_figures(from_date=None):
    """Rework the staff dashboard's cached figures after the member summary is rebuilt (~10 s),
    so the morning's first visitor does not see yesterday's numbers."""
    from master import home_insights

    return home_insights.warm()


# (step name, function, kwargs, switch spec or None)
STEPS = (
    ("households:Household", households.sync_households, {"subject_type": "Household"},
     ("Household", "subject", "", "")),
    ("households:Structure", households.sync_households, {"subject_type": structures.STRUCTURE},
     (structures.STRUCTURE, "subject", "", "")),
    ("households:Detailed Socio Economic Survey", households.sync_households, {"subject_type": structures.DSES},
     (structures.DSES, "subject", "", "")),
    ("duplicates", duplicate_records.recheck, {}, None),
    ("daily_reporting", program_encounters.sync_daily_reporting, {},
     ("Household", "program_encounter", "", program_encounters.DAILY_REPORTING)),
    ("toilet_tracking", program_encounters.sync_tracking, {},
     ("Household", "program_encounter", "", program_encounters.TRACKING)),
    ("family_factsheets", program_encounters.sync_family_factsheets, {},
     ("Household", "program_encounter", "", program_encounters.FAMILY_FACTSHEET)),
    ("material_challans", sync_material_challans, {}, None),
    ("mobilization", mobilization.sync_mobilization, {},
     (mobilization.SUBJECT_TYPE, "subject", "", "")),
    ("household_encounters", sync_household_encounters, {}, None),
    ("members", sync_members, {}, (MEMBER_SUBJECT_TYPE, "subject", "", "")),
    ("duplicate_alerts", duplicate_records.alert_step, {}, None),
    ("member_summary", member_summary.refresh, {}, None),
    ("dashboard_figures", refresh_dashboard_figures, {}, None),
)


def switch_specs():
    return [(name, spec) for name, _, _, spec in STEPS]


def run(recorder, params=None):
    from_date = (params or {}).get("from_date")
    resume = resuming.from_params(params)
    recorder.set_window(window.window_label(from_date))
    recorder.disabled_steps |= switches.disabled_step_names(switch_specs())
    for index, (name, sync, kwargs, _) in enumerate(STEPS):
        if index:
            time.sleep(1)
        run_step(recorder, name, sync, resume=resume, from_date=from_date, **kwargs)
