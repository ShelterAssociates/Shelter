from django.conf.urls import url

from monitoring import views

app_name = "monitoring"
urlpatterns = [
    url(r"^$", views.index, name="index"),
    url(r"^summary\.json$", views.summary_json, name="summary_json"),
    url(r"^city/(?P<city_id>\d+)\.json$", views.city_json, name="city_json"),
    url(r"^export\.xlsx$", views.export, name="export"),
    url(r"^unassigned\.json$", views.unassigned_json, name="unassigned_json"),
    url(r"^refresh/(?P<city_id>\d+)/$", views.refresh_json, name="refresh_json"),
    url(r"^sync/(?P<city_id>\d+)\.json$", views.sync_json, name="sync_json"),
    url(r"^sync_status/(?P<city_id>\d+)\.json$", views.sync_status_json, name="sync_status_json"),
]
