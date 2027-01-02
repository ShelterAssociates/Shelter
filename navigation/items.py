"""Every side menu item as it stands in code: link, who may see it, and where it starts.
Admin → Navigation → Menu items changes the name, badge, icon, section, position and placement; never who may see it."""

from collections import namedtuple

ICONS = ("dashboard", "database", "clipboard", "file-text", "map", "layers", "bar-chart", "users", "activity", "user", "table",
         "list", "pie-chart", "download", "credit-card", "file-plus", "file-chart", "book", "alert", "building", "map-pin", "pen",
         "camera", "image", "refresh", "key", "archive", "tool", "edit", "check", "clock", "home", "target")
SECTIONS = (("top", "Top (no heading)"), ("admin", "Admin"), ("analytics", "Analytics"), ("accounts", "Accounts"),
            ("reports", "Reports"), ("tools", "Tools"))
BADGES = (("", "None"), ("new", "New"), ("trial", "Trial"), ("old", "Old"), ("both", "Both live"), ("other", "Other text"))
PLACEMENTS = (("menu", "In the menu"), ("archived", "In Archived"), ("hidden", "Hidden"))

Item = namedtuple("Item", "key section name title link icon can_see badge placement new_tab exact")


class Who:
    """What the menu asks about the signed-in user, each looked up once."""

    def __init__(self, user):
        self.user = user
        self.groups = None

    def staff(self):
        return self.user.is_staff

    def superuser(self):
        return self.user.is_superuser

    def perm(self, name):
        return self.user.has_perm(name)

    def group(self, name):
        if self.user.is_superuser:
            return True
        if self.groups is None:
            self.groups = set(self.user.groups.values_list("name", flat=True))
        return name in self.groups

    def design_studio(self):
        from design_studio.permissions import can_use_design_studio

        return can_use_design_studio(self.user)

    def monitoring(self):
        from monitoring.permissions import can_view_monitoring

        return can_view_monitoring(self.user)

    def qgis(self):
        return any(self.perm("qgis_link." + name) for name in ("can_manage_qgis", "can_review_qgis_data", "can_view_qgis_usage"))

    def appraisal(self):
        from appraisal.access import uses_appraisal

        return uses_appraisal(self.user)

    def avni_console(self):
        from avni_console.permissions import can_use_console

        return can_use_console(self.user)


def item(key, section, name, link, icon, can_see, badge="", placement="menu", title=None, new_tab=False, exact=False):
    return Item(key, section, name, title or name, link, icon, can_see, badge, placement, new_tab, exact)


def mastersheet(who):
    return who.perm("mastersheet.can_view_mastersheet")


def accounts(who):
    return who.group("Account") or who.superuser()


def staff_mastersheet(who):
    return who.staff() and mastersheet(who)


def any_mastersheet(who):
    return mastersheet(who) or who.perm("mastersheet.can_view_mastersheet_report")


ITEMS = (
    item("dashboard", "top", "Dashboard", "master:index", "dashboard", Who.staff, exact=True),
    item("database_admin", "admin", "Database administration", "/accounts/", "database", lambda who: True),
    item("rim_info", "admin", "RIM additional info", "/admin/sluminformation/rim/display/", "file-text",
         lambda who: who.perm("master.view_rapid_slum_appraisal")),
    item("upload_kml", "admin", "Upload KML", "/component/", "map", lambda who: who.perm("component.can_upload_KML")),
    item("slum_versions", "admin", "Slum data versions", "/slum-versions/", "layers", Who.superuser),
    item("progress_tracking", "analytics", "Progress tracking", "/mastersheet/show/mastersheet/", "table", mastersheet),
    item("summary_view", "analytics", "Summary view", "/mastersheet/show/summery/", "list", mastersheet),
    item("mastersheet_reports", "analytics", "Mastersheet reports", "/mastersheet/report/", "pie-chart", mastersheet),
    item("rim_download", "analytics", "RIM data download", "rim_data_download", "download",
         lambda who: who.superuser() or who.group("GIS") or who.group("Team Leader")),
    item("invoices_old_overview", "accounts", "Invoices overview", "/mastersheet/accounts/", "credit-card", accounts,
         title="Invoices: overview and reports (old screen)"),
    item("invoices_overview", "accounts", "Invoices overview", "invoices:dashboard", "credit-card", accounts, badge="trial",
         title="Invoices: new overview, bills and downloads"),
    item("invoices_new", "accounts", "New invoice", "invoices:new", "file-plus", accounts, badge="trial"),
    item("invoices_add_old", "accounts", "Add invoice (old)", "/accounts/mastersheet/invoice/add/", "file-plus", accounts,
         title="Add invoice (old screen)", new_tab=True),
    item("reports", "reports", "Reports", "/reports", "file-chart", Who.staff, badge="new"),
    item("factsheet_data", "reports", "City-wise factsheet data", "/graphs/factsheet_data", "building", Who.staff),
    item("digipin", "tools", "Generate Digipin", "/helpers/digipin_generate/", "map-pin", Who.staff),
    item("design_studio", "tools", "Design Studio", "design_studio:home", "pen",
         lambda who: who.staff() and who.design_studio(), badge="new"),
    item("household_photos", "tools", "Household photos", "photos:photo_index", "image", staff_mastersheet, badge="new"),
    item("data_verification", "tools", "Data verification", "verification:workbench", "check", staff_mastersheet,
         badge="trial"),
    item("monitoring", "tools", "Monitoring", "monitoring:index", "target", Who.monitoring, badge="new",
         title="Monitoring: households to monitor by billing cycle"),
    item("appraisal", "tools", "Staff appraisal", "appraisal:home", "clipboard", Who.appraisal, badge="new"),
    item("avni_console", "tools", "AVNI sync console", "avni_console:index", "refresh",
         lambda who: staff_mastersheet(who) and who.avni_console(), badge="new"),
    item("qgis_link", "tools", "QGIS plugin", "qgis:control", "download", Who.qgis, badge="new",
         title="QGIS plugin: usage, sharing, laptops, house gaps and requests"),
    item("survey_mapping", "admin", "Survey mapping", "/admin/surveymapping/", "clipboard",
         lambda who: who.perm("master.view_survey"), placement="archived"),
    item("toilet_construction", "analytics", "Toilet construction", "/graphs/type/toilet_construction/", "bar-chart",
         any_mastersheet, placement="archived"),
    item("community_mobilization", "analytics", "Community mobilization", "/graphs/type/community_mobilization/", "users",
         any_mastersheet, placement="archived"),
    item("covid_data", "analytics", "Covid data", "/graphs/covid_data", "activity", any_mastersheet, placement="archived"),
    item("member_data", "analytics", "Member data", "/graphs/member_data", "user", any_mastersheet, placement="archived"),
    item("mastersheet_new", "analytics", "Mastersheet (new, trial)", "/mastersheet/sheet/", "table", mastersheet,
         placement="archived"),
    item("factsheet_reports_old", "reports", "Factsheet reports (old)", "/admin/report/", "book", Who.staff,
         placement="archived"),
    item("photo_upload", "tools", "Photo upload", "/helpers/photo-upload/", "camera", Who.staff, placement="archived"),
)
BY_KEY = {entry.key: entry for entry in ITEMS}


def default_position(key):
    return 10 * (list(BY_KEY).index(key) + 1)
