"""Seeds the email address book and job definitions.

Idempotent: existing rows are left as the team edited them. Run once after the
first migrate, and again after adding a new purpose in code.
"""

from django.core.management.base import BaseCommand

from notification.models import (
    EmailContact,
    EmailPurpose,
    EmailRecipient,
    JobDefinition,
    JobStepConfig,
)
from notification.services.routine import PURPOSE as ROUTINE_PURPOSE

DOMAIN = "shelter-associates.org"

CONTACTS = [
    ("developer", "Developer"),
    ("data", "Data Team"),
    ("info", "Shelter Associates"),
    ("dhana", "Dhana"),
    ("gis", "GIS Team"),
    ("nilima", "Nilima"),
    ("pmc", "Pune and PCMC team"),
    ("nmmc", "Navi Mumbai team"),
    ("arvind", "Arvind (Thane)"),
    ("imc", "Ichalkaranji team"),
    ("sunita", "Sunita"),
    ("accounts1", "Accounts 1"),
]

# One weekly duplicates mail per city (avni.jobs.duplicates.purpose_key): the city team as To, the same CC for all.
# Cities where work is paused (PCMC, Kolhapur, Panvel) get no mail.
DUPLICATE_CITIES = ["Pune", "Navi Mumbai", "Thane", "Ichalkaranji"]
DUPLICATE_TEAMS = {"Pune": ["pmc"], "Navi Mumbai": ["nmmc"], "Thane": ["arvind"], "Ichalkaranji": ["imc"]}
DUPLICATE_CC = ["dhana", "nilima", "developer", "data"]

PURPOSES = [
    {
        "key": ROUTINE_PURPOSE,
        "display_name": "All scheduled emails: daily, weekly, cycle and digest",
        "description": "The one switch over every email that goes out by itself (9 AM summaries, data verification, invoices, "
                       "monitoring, duplicates, job digest, GIS reminder). Off = none of them goes; the jobs still run. "
                       "Failure alerts, passwords and mails sent with a button always go. Needs no recipients.",
        "to": [],
        "cc": [],
        "is_active": False,
    },
    {
        "key": "job_digest",
        "display_name": "Scheduled job daily digest",
        "description": "9 AM summary of every scheduled job run.",
        "to": ["developer"],
        "cc": ["info"],
    },
    {
        "key": "job_failure",
        "display_name": "Scheduled job failure alert",
        "description": "Sent immediately when a scheduled job fails.",
        "to": ["developer", "data"],
        "cc": ["info", "dhana"],
    },
    {
        "key": "gis_reminder",
        "display_name": "GIS server data sync reminder",
        "description": "Monthly reminder to run the GIS server data sync.",
        "to": ["gis"],
        "cc": ["info", "dhana", "developer"],
    },
    {
        "key": "kml_change",
        "display_name": "KML component change notification",
        "description": "Readers of the KML changes section of the 9 AM summary email (uploads, deletes, metric changes).",
        "to": ["gis"],
        "cc": ["developer"],
    },
    {
        "key": "photo_export_failure",
        "display_name": "Photo export failure",
        "description": "Told when a queued photo export fails.",
        "to": ["developer"],
        "cc": [],
    },
    {
        "key": "avni_console_activity",
        "display_name": "AVNI console activity",
        "description": "Readers of the console and shell runs section of the 9 AM summary email; a failed run is also emailed at once.",
        "to": ["developer"],
        "cc": [],
    },
    {
        "key": "avni_bulk_update",
        "display_name": "AVNI bulk update report",
        "description": "Readers of the data written into AVNI section of the 9 AM summary email (bulk updates and Volunteer encounter moves, changes.csv attached; dry runs left out); a failed one is also emailed at once.",
        "to": ["developer"],
        "cc": [],
    },
    {
        "key": "design_studio_batch",
        "display_name": "Design Studio batch copy",
        "description": "Copy of every Design Studio batch email (queued, ready, failed, cancelled). The person who confirmed the batch gets the original. Off by default; switch on to receive copies.",
        "to": ["developer"],
        "cc": [],
        "is_active": False,
    },
    {
        "key": "qgis_access",
        "display_name": "QGIS plugin: laptops and downloads",
        "description": "Sent at once when a member signs in to the QGIS plugin on a laptop that waits for approval, and "
                       "when one member takes household data of many slums in one day. Holds usernames and laptop names only.",
        "to": ["developer"],
        "cc": [],
    },
    {
        "key": "dev_redirect",
        "display_name": "Development redirect",
        "description": "With DEBUG on, every outbound mail goes ONLY to these contacts.",
        "to": ["developer"],
        "cc": [],
    },
]

JOBS = [
    {
        "key": "avni_daily_sync",
        "display_name": "Avni daily sync",
        "expected_times": "22:00",
        "max_runtime_minutes": 480,
        "steps": [
            "households:Household",
            "households:Structure",
            "households:Detailed Socio Economic Survey",
            "daily_reporting",
            "family_factsheets",
            "material_challans",
            "mobilization",
            "household_encounters",
            "members",
            "shifted_challans",
            "shifted_bills",
            "verification",
            "missing_dates",
        ],
    },
    # Manual jobs: no expected times, so they are listed in the digest but never "missed".
    {"key": "rhs_sync", "display_name": "RHS sync (manual)", "expected_times": "", "max_runtime_minutes": 360},
    {"key": "rim_sync", "display_name": "RIM / toilet sync (manual)", "expected_times": "", "max_runtime_minutes": 180},
    {"key": "mobilization_sync", "display_name": "Mobilization sync (manual)", "expected_times": "", "max_runtime_minutes": 120},
    {"key": "family_factsheet_sync", "display_name": "Family factsheet sync (manual)", "expected_times": "", "max_runtime_minutes": 180},
    {"key": "daily_reporting_sync", "display_name": "Daily reporting sync (manual)", "expected_times": "", "max_runtime_minutes": 180},
    {"key": "encounter_sync", "display_name": "Direct encounter sync (manual)", "expected_times": "", "max_runtime_minutes": 360},
    {"key": "household_encounter_sync", "display_name": "All household encounters sync (manual)", "expected_times": "", "max_runtime_minutes": 600},
    {"key": "material_delivery_sync", "display_name": "Material delivery challans sync (manual)", "expected_times": "", "max_runtime_minutes": 60},
    {"key": "member_sync", "display_name": "Family member sync (manual)", "expected_times": "", "max_runtime_minutes": 180},
    {"key": "subject_sync", "display_name": "Subject sync from the explorer (manual)", "expected_times": "", "max_runtime_minutes": 240},
    {"key": "file_import", "display_name": "JSON file import (manual)", "expected_times": "", "max_runtime_minutes": 120},
    {
        "key": "avni_form_cache_refresh",
        "display_name": "AVNI form cache refresh",
        "expected_times": "01:30",
        "max_runtime_minutes": 60,
        "steps": ["form_cache_refresh", "survey_catalog", "slum_locations", "form_rule_history"],
    },
    {
        "key": "dashboard_update",
        "display_name": "Dashboard update",
        "expected_times": "23:00",
        "expected_days_of_month": "1,16",
        "max_runtime_minutes": 180,
        "steps": ["dashboard_data_Save"],
    },
    {
        "key": "cleanup_generated_files",
        "display_name": "Cleanup generated files",
        "expected_times": "05:00",
        "max_runtime_minutes": 30,
        "runner": "external",
    },
    {
        "key": "job_digest",
        "display_name": "Job digest mailer",
        "expected_times": "09:00",
        "max_runtime_minutes": 30,
    },
    {
        "key": "morning_digest",
        "display_name": "9 AM summary email",
        "expected_times": "09:00",
        "max_runtime_minutes": 30,
        "steps": ["morning_digest"],
    },
    # Data verification emails. Nobody gets one until its email purpose is switched on in admin.
    {"key": "verification_daily", "display_name": "Data verification: lists to check and team corrections (Mon-Fri)",
     "expected_times": "09:00", "expected_days": "mon,tue,wed,thu,fri", "max_runtime_minutes": 30,
     "steps": ["new_to_check", "team_corrections"]},
    {"key": "verification_weekly", "display_name": "Data verification: weekly overview", "expected_times": "",
     "max_runtime_minutes": 30, "steps": ["checker_status"]},
    # Monitoring by billing cycle: the list is rebuilt, then each city's mail goes on the days the cycle calls for.
    {"key": "monitoring_daily", "display_name": "Monitoring: list by cycle, mails to the city teams",
     "expected_times": "09:00", "max_runtime_minutes": 30, "steps": ["build", "mail"]},
    {"key": "monitoring_sync", "display_name": "Monitoring: Sync latest from AVNI (page button)", "expected_times": "",
     "max_runtime_minutes": 60, "steps": ["check", "encounters:Monitoring Form", "verification", "build"]},
    # Invoices: Accounts' answers and old drafts released (Mon-Fri), the data team's Monday list, the daily copy of old bills.
    {"key": "invoices_daily", "display_name": "Invoices: answers to Accounts, old drafts released (Mon-Fri)",
     "expected_times": "09:00", "expected_days": "mon,tue,wed,thu,fri", "max_runtime_minutes": 30,
     "steps": ["accounts_answers", "release_drafts"]},
    {"key": "invoices_weekly", "display_name": "Invoices: bills waiting for checks (data team, Mondays)", "expected_times": "",
     "max_runtime_minutes": 30, "steps": ["data_pending"]},
    {"key": "invoices_shifted", "display_name": "Invoices: bills whose material was shifted (10 AM mail)", "expected_times": "10:00",
     "max_runtime_minutes": 30, "steps": ["shifted_mail"]},
    {"key": "invoices_copy", "display_name": "Invoices: copy of old-screen bills, AVNI counts linked", "expected_times": "", "max_runtime_minutes": 30,
     "steps": ["copy_old_invoices", "link_counts"]},
    # Donor cards: the numbers counted from the synced records. Does nothing while DONOR_CARD_AUTOFILL is False.
    # Donor cards send no email: failures show in the job console only.
    {"key": "donor_cards", "display_name": "Donor cards: numbers filled from the records", "expected_times": "",
     "max_runtime_minutes": 60, "steps": ["fill_cards"], "include_in_digest": False, "alert_on_failure": False},
    # QGIS plugin: the monthly house gaps go to the duplicates mail lists; the other is a member's "Get latest" button.
    {"key": "qgis_house_gaps", "display_name": "QGIS plugin: houses not on the map, monthly count and mail",
     "expected_times": "09:00", "expected_days_of_month": "1", "max_runtime_minutes": 60,
     "steps": ["count", "mail", "clear_old"]},
    {"key": "qgis_latest", "display_name": "QGIS plugin: Get latest from the field (plugin button)", "expected_times": "",
     "max_runtime_minutes": 120},
    # Staff appraisal: runs only when the appraisal office presses a mail button. Never in the status digest: staff data.
    {"key": "appraisal_mails", "display_name": "Staff appraisal: personal links by mail", "expected_times": "", "max_runtime_minutes": 60,
     "steps": ["mails"], "include_in_digest": False, "alert_on_failure": False},
    # Never in the status digest: bulk updates and moves are in the 9 AM summary email
    # (avni_bulk_update purpose); selftest is a smoke test.
    {"key": "avni_bulk_update", "display_name": "AVNI bulk update", "expected_times": "", "max_runtime_minutes": 240,
     "include_in_digest": False},
    {"key": "avni_encounter_move", "display_name": "AVNI Volunteer encounter move", "expected_times": "", "max_runtime_minutes": 120,
     "include_in_digest": False},
    {"key": "selftest", "display_name": "Notification self test", "expected_times": "", "max_runtime_minutes": 10,
     "include_in_digest": False, "alert_on_failure": False},
]

# Flags the seed enforces even on existing rows, so a job created on first sight
# by run_job (defaults: in digest) is corrected by the next seed.
ENFORCED_FLAGS = ("include_in_digest", "alert_on_failure", "expected_days")


def enforce_flags(job, spec):
    """Apply the spec's ENFORCED_FLAGS to an existing row; True when something changed."""
    changed = [flag for flag in ENFORCED_FLAGS if flag in spec and getattr(job, flag) != spec[flag]]
    for flag in changed:
        setattr(job, flag, spec[flag])
    if changed:
        job.save(update_fields=changed)
    return bool(changed)


def invoices_purposes():
    """Invoices emails. Accounts' email has no To until someone of Accounts is added as a contact in admin."""
    from invoices.mail import ACCOUNTS, SHIFTED, WEEKLY

    return [{
        "key": WEEKLY,
        "display_name": "Invoices: bills waiting for checks (data team)",
        "description": "Mondays, 9 AM (run by deploy/MORNING_DIGEST.sh): per city, the challans, houses on challans and "
                       "agreements still to check that hold vendor bills, Accounts' open change requests and priority "
                       "checks, and material given with no challan; with an Excel of every pending paper.",
        "to": ["data"],
        "cc": ["dhana", "developer"],
        "is_active": True,
    }, {
        "key": ACCOUNTS,
        "display_name": "Invoices: answers from the data team (Accounts)",
        "description": "Monday to Friday, 9 AM, only when the data team answered a change request since the last email. "
                       "Add the Accounts people as To.",
        "to": [],
        "cc": ["developer"],
        "is_active": True,
    }, {
        "key": SHIFTED,
        "display_name": "Invoices: house numbers changed on bills (material shifted)",
        "description": "Every day at 10 AM (deploy/SHIFTED_BILLS_MAIL.sh), only when the nightly sync found material that was "
                       "shifted after it was billed. For information: the bills already changed to the new house; and those that need someone.",
        "to": ["developer", "data", "sunita", "accounts1"],
        "cc": [],
        "is_active": True,
    }]


class Command(BaseCommand):
    help = "Seed email contacts, purposes and job definitions."

    def handle(self, *args, **options):
        contacts = {}
        for slug, name in CONTACTS:
            contact, created = EmailContact.objects.get_or_create(
                email="{}@{}".format(slug, DOMAIN), defaults={"name": name}
            )
            contacts[slug] = contact
            self.stdout.write("{} contact {}".format(
                "created" if created else "kept", contact.email
            ))

        for spec in PURPOSES + duplicate_purposes() + verification_purposes() + invoices_purposes() + monitoring_purposes():
            purpose, created = EmailPurpose.objects.get_or_create(
                key=spec["key"],
                defaults={
                    "display_name": spec["display_name"],
                    "description": spec["description"],
                    "is_active": spec.get("is_active", True),
                },
            )
            self.stdout.write("{} purpose {}".format(
                "created" if created else "kept", purpose.key
            ))
            for kind in ("to", "cc"):
                for slug in spec[kind]:
                    EmailRecipient.objects.get_or_create(
                        purpose=purpose, contact=contacts[slug], kind=kind
                    )

        for spec in JOBS:
            job, created = JobDefinition.objects.get_or_create(
                key=spec["key"],
                defaults={
                    "display_name": spec["display_name"],
                    "expected_times": spec["expected_times"],
                    "expected_days": spec.get("expected_days", "*"),
                    "expected_days_of_month": spec.get("expected_days_of_month", ""),
                    "max_runtime_minutes": spec["max_runtime_minutes"],
                    "runner": spec.get("runner", "internal"),
                    "include_in_digest": spec.get("include_in_digest", True),
                    "alert_on_failure": spec.get("alert_on_failure", True),
                },
            )
            verb = "created" if created else "kept"
            if not created and enforce_flags(job, spec):
                verb = "updated"
            self.stdout.write("{} job {}".format(verb, job.key))
            for order, step_name in enumerate(spec.get("steps", [])):
                JobStepConfig.objects.get_or_create(
                    job=job, step_name=step_name, defaults={"order": order}
                )

        self.stdout.write(self.style.SUCCESS("Seed complete."))


def duplicate_purposes():
    from avni.jobs.duplicates import purpose_key

    return [{
        "key": purpose_key(city),
        "display_name": "Duplicate records in AVNI - {}".format(city),
        "description": "Weekly list of duplicate households and visits in {} for the city team to fix in AVNI; "
                       "the city team is To, leads and the data team CC.".format(city),
        "to": DUPLICATE_TEAMS.get(city, []),
        "cc": DUPLICATE_CC,
    } for city in DUPLICATE_CITIES]


def verification_purposes():
    """Data verification emails, created switched on: the checkers' daily list, the weekly overview and each city team's
    daily corrections. An existing row keeps its switch (verification_team_emails switches the team ones on)."""
    from verification.services.mail import DAILY, STATUS, team_purpose

    checkers = [{
        "key": DAILY,
        "display_name": "Data verification: waiting to check",
        "description": "Monday to Friday, 9 AM (run by deploy/MORNING_DIGEST.sh; Monday's covers the weekend), one email of "
                       "every city to the people of the level where the papers wait (Data verification -> Levels), only "
                       "when something new came to them. A level with nobody named goes to these contacts.",
        "to": ["data"],
        "cc": ["developer"],
        "is_active": True,
    }, {
        "key": STATUS,
        "display_name": "Data verification: weekly overview",
        "description": "Mondays, 9 AM (run by deploy/MORNING_DIGEST.sh): challans and agreements of the week in every "
                       "city: came in, checked, verified, with exception, sent back, waiting; exceptions and households "
                       "held back from donors.",
        "to": ["developer", "data"],
        "cc": ["dhana"],
        "is_active": True,
    }]
    teams = [{
        "key": team_purpose(city),
        "display_name": "Data verification: upload again - {}".format(city),
        "description": "Monday to Friday, 9 AM, for the {} team: papers sent back since the last email, those still to "
                       "correct from before with how long they have waited, and material given with no challan."
                       .format(city),
        "to": DUPLICATE_TEAMS.get(city, []),
        "cc": ["developer"],
        "is_active": True,
    } for city in DUPLICATE_CITIES]
    return checkers + teams


def monitoring_purposes():
    """One monitoring mail purpose per duplicate-mail city, created switched off (monitoring_team_emails switches on
    the cities that have a To contact). The To contact is the city team contact the duplicate mails use."""
    from master.models import City
    from monitoring.services.mail import purpose_key

    found = []
    for city in City.objects.filter(name__city_name__in=DUPLICATE_CITIES).select_related("name").order_by("name__city_name"):
        name = str(city)
        found.append({
            "key": purpose_key(name),
            "display_name": "Monitoring by cycle - {}".format(name),
            "description": "After each billing cycle closes (first and second working day, an update once), 9 AM: the "
                           "households of {} still to monitor, with an Excel. To the city team contact here (the "
                           "same one as the duplicate mails); the developer in CC.".format(name),
            "to": DUPLICATE_TEAMS.get(name, []),
            "cc": ["developer"],
            "is_active": False,
        })
    return found
