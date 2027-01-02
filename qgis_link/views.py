"""The control page: one address for each tab, each opened only by the people its permission names."""

from django.core.exceptions import PermissionDenied
from django.http import Http404

from qgis_link import views_changes, views_people, views_release, views_review, views_sharing, views_usage
from qgis_link.views_base import MAY, TABS, guarded, show_tab

CONTENT = {
    "usage": views_usage.usage_tab,
    "changes": views_changes.changes_tab,
    "sharing": views_sharing.sharing_tab,
    "people": views_people.people_tab,
    "downloads": views_people.downloads_tab,
    "checks": views_sharing.checks_tab,
    "houses": views_review.houses_tab,
    "verdicts": views_review.verdicts_tab,
    "reports": views_review.reports_tab,
    "latest": views_release.latest_tab,
    "plugin": views_release.plugin_tab,
}


@guarded()
def control(request, tab=""):
    needs = {key: need for key, title, need in TABS}
    if not tab:
        tab = next(key for key, title, need in TABS if MAY[need](request.user))
    if tab not in needs:
        raise Http404("No such tab")
    if not MAY[needs[tab]](request.user):
        raise PermissionDenied
    return show_tab(request, tab, CONTENT[tab](request))
