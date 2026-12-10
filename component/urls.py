#!/usr/bin/python
# -*- coding: utf-8 -*-
from django.conf.urls import include, url
from . import area_summary, avni_map, views, get_component_api, get_ward_wise_data_api

base64_pattern = r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$"

urlpatterns = [
    url(r"^$", views.kml_upload, name="kml_upload"),
    url(
        r"^get_component/(?P<slum_id>\d+)$",
        get_component_api.get_component_api,
        name="get_component",
    ),
    url(
        r"^get_component_geometry/(?P<slum_id>\d+)$",
        get_component_api.get_component_geometry_api,
        name="get_component_geometry",
    ),
    url(
        r"^get_3d_view_data/(?P<slum_id>\d+)$",
        get_component_api.get_3d_view_data_api,
        name="get_3d_view_data",
    ),
    url(r"^area-summary/$", area_summary.area_summary_view, name="area_summary"),
    url(r"^heat-maps/(?P<city_id>\d+)/$", area_summary.heat_maps_view, name="heat_maps"),
    url(r"^delete_component/$", views.delete_component, name="delete_component"),
    # Avni mobile app map picker (component/avni_map.py)
    url(r"^get_structures_for_avni/$", avni_map.get_structures_for_avni, name="get_structures_for_avni"),
    url(r"^map_subject_to_structure/$", avni_map.map_subject_to_structure, name="map_subject_to_structure"),
    url(r"^avni_app_status/$", avni_map.avni_app_status, name="avni_app_status"),
    url(
        r"^set_component_metric/$",
        views.set_component_metric,
        name="set_component_metric",
    ),
    url(r"^get_component_list/$", views.get_component_list, name="get_component_list"),
    url(
        r"^get_recent_slum_uploads/$",
        views.get_recent_slum_uploads,
        name="get_recent_slum_uploads",
    ),
    url(
        r"^get_kobo_RIM_data/(?P<slum_id>\d+)$",
        views.get_kobo_RIM_data,
        name="get_kobo_RIM_data",
    ),
    url(
        r"^get_kobo_RHS_list/(?P<slum_id>\d+)/(?P<house_num>\d{1,4}[A-Za-z]?)$",
        views.get_kobo_RHS_data,
        name="get_kobo_RHS_data",
    ),
    url(
        r"^get_kobo_RIM_report_data/(?P<slum_id>\d+)$",
        views.get_kobo_RIM_report_data,
        name="get_kobo_RIM_report_data",
    ),
    url(
        r"^get_kobo_FF_report_data/(?P<key>{})".format(base64_pattern),
        views.get_kobo_FF_report_data,
        name="get_kobo_FF_report_data",
    ),
    url(
        r"^get_kobo_drainage_report_data/(?P<slum_id>\d+)$",
        views.get_kobo_drainage_report_data,
        name="get_kobo_drainage_report_data",
    ),
    url(
        r"^household-month-dates/$",
        views.get_household_month_end_dates,
        name="get_household_month_end_dates",
    ),
    url(
        r"^gis-export-download/(?P<export_id>[A-Za-z0-9]+)/$",
        views.gis_export_download,
        name="gis_export_download",
    ),
    url(
        r"^export-filtered-kml/$", views.export_filtered_kml, name="export_filtered_kml"
    ),
    url(
        r"^can-refresh-section/$", views.can_refresh_section, name="can_refresh_section"
    ),
    url(
        r"^get-ward-wise-data/$",
        get_ward_wise_data_api.get_ward_wise_data_api,
        name="get_ward_wise_data",
    ),
]
