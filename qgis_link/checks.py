"""Which data checks GIS sees on a household, and which of them mean "needs care"."""

from mastersheet.sheet import checks as sheet_checks
from qgis_link import activity
from qgis_link.models import CheckSetting

EXTRA = (
    ("number_used_twice", "House number used twice"),
    ("open_duplicate", "Duplicate household still open"),
    ("open_report", "A problem report is open"),
    ("no_household", "No household"),
)
NEEDS_CARE = ("number_used_twice", "open_duplicate", "no_registration", "date_order", "incorrect_cpod", "open_report")
ACCOUNTS = ("no_challan", "challan_no_invoice", "invoice_no_delivery", "completed_not_given")
# Menstrual hygiene of one house. Stays in as long as columns.NEVER_GROUPS holds "mhm"; no setting shows these.
NEVER_CHECKS = ("cup_take_back", "cup_followup_overdue")
# Checks someone has looked at and found fit for GIS. A check the mastersheet gains later starts hidden.
SHOWN = ("missing_date", "date_order", "late_p1", "late_p2", "late_p3", "late_completion", "no_registration",
         "material_shifted", "incorrect_cpod", "written_off", "both_forms", "monitoring_due", "no_mobilisation",
         ) + tuple(key for key, _ in EXTRA)


def titles():
    return dict(sheet_checks.TITLES, **dict(EXTRA))


def settings_for():
    """{key: (show_to_gis, needs_care)} for every check there is; one without a row has its default."""
    saved = {row.key: (row.show_to_gis, row.needs_care) for row in CheckSetting.objects.all()}
    return {
        key: (False, False) if key in NEVER_CHECKS else saved.get(key, (key in SHOWN, key in NEEDS_CARE))
        for key in titles()
    }


def rows():
    """The control page's list; the checks that can never be shown are not on it."""
    found = settings_for()
    return [{"key": key, "title": title, "show_to_gis": found[key][0], "needs_care": found[key][1]}
            for key, title in titles().items() if key not in NEVER_CHECKS]


def save(chosen, by):
    """Store {key: (show_to_gis, needs_care)}; unknown keys are left out."""
    before = settings_for()
    changed = 0
    for key, (show, care) in chosen.items():
        if key not in before or key in NEVER_CHECKS or before[key] == (bool(show), bool(care)):
            continue
        CheckSetting.objects.update_or_create(key=key, defaults={"show_to_gis": bool(show), "needs_care": bool(care)})
        changed += 1
    if changed:
        activity.note("sharing", by, detail={"profile": "", "act": "checks", "changed": changed})


def seen(keys, settings):
    """(titles GIS sees, needs care) for one household's failed checks. An unknown key is hidden."""
    shown = [key for key in keys if settings.get(key, (False, False))[0]]
    names = titles()
    return [names[key] for key in shown], any(settings[key][1] for key in shown)
