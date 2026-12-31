"""Every plugin route. NotFound stays the last line, or the old router (url("api/") with no ^) answers these addresses."""

from django.conf.urls import url

from qgis_link import api, routes_account, routes_data, routes_work

urlpatterns = (
    [url(r"^ping/$", api.Ping.as_view(), name="ping")]
    + routes_account.urlpatterns
    + routes_data.urlpatterns
    + routes_work.urlpatterns
    + [url(r"", api.NotFound.as_view(), name="not_found")]
)
