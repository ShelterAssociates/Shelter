from django.conf.urls import url
from . import donor_views
from .views import *

app_name = "reports"

urlpatterns = [
    url(
        r"^api/rim_factsheet_generation/(?P<slum_id>[0-9]+)/$",
        rim_factsheet_pdf_generation,
        name="rim_factsheet_pdf_generating",
    ),
    url(
        r"^api/rim_factsheet_pdf_fetch/(?P<slum_id>[0-9]+)/$",
        rim_factsheet_pdf_fetch,
        name="rim_factsheet_pdf_fetching",
    ),
    url(
        r"^rim_factsheet/html/(?P<slum_id>[0-9]+)/$",
        rim_factsheet_html_report,
        name="rim_factsheet_html",
    ),
    url(
        r"^api/rim_versions/(?P<slum_id>[0-9]+)/$",
        rim_versions,
        name="rim_versions",
    ),
    url(
        r"^rim-comparison/(?P<slum_id>[0-9]+)/$",
        rim_comparison,
        name="rim_comparison",
    ),
    url(
        r"^api/rim_comparison_generation/(?P<slum_id>[0-9]+)/$",
        rim_comparison_pdf_generation,
        name="rim_comparison_generating",
    ),
    url(r"^$", report_view, name="report_home"),
    url(
        r"^preview-rim-factsheet/(?P<slum_id>[0-9]+)/$",
        rim_factsheet_preview,
        name="rim_factsheet_preview",
    ),
    url(
        r"^preview-rim-images/(?P<slum_id>[0-9]+)/$",
        rim_factsheet_images,
        name="rim_factsheet_images",
    ),
    # Donor report card editor
    url(r"^donor-report/slums/$", donor_views.donor_slums, name="donor_slums"),
    url(r"^donor-report/projects/new/$", donor_views.donor_project_new, name="donor_project_new"),
    url(r"^donor-report/masters/(?P<kind>[a-z]+)/$", donor_views.donor_master_new, name="donor_master_new"),
    url(r"^donor-report/masters/(?P<kind>[a-z]+)/(?P<row_id>[0-9]+)/icon/$", donor_views.donor_master_icon,
        name="donor_master_icon"),
    url(r"^donor-report/project/(?P<project_id>[0-9]+)/settings/$", donor_views.donor_project_settings,
        name="donor_project_settings"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/$", donor_views.donor_editor, name="donor_editor"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/save/$", donor_views.donor_save, name="donor_save"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/photos/$", donor_views.donor_photo_add, name="donor_photo_add"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/photos/(?P<photo_id>[0-9]+)/remove/$", donor_views.donor_photo_remove,
        name="donor_photo_remove"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/image/$", donor_views.donor_card_image, name="donor_card_image"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/check-pdf/$", donor_views.donor_check_pdf, name="donor_check_pdf"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/draft\.pdf$", donor_views.donor_draft_pdf, name="donor_draft_pdf"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/ready/$", donor_views.donor_ready, name="donor_ready"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/history/$", donor_views.donor_history_lines, name="donor_history"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/check/$", donor_views.donor_check, name="donor_check"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/seen/$", donor_views.donor_seen, name="donor_seen"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/readings/$", donor_views.donor_readings_lines, name="donor_readings"),
    url(r"^donor-report/project/(?P<project_id>[0-9]+)/sponsor-preview/$", donor_views.donor_sponsor_preview,
        name="donor_sponsor_preview"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/versions/(?P<number>[0-9]+)/attach/$", donor_views.donor_version_attach,
        name="donor_version_attach"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/finish/$", donor_views.donor_finish, name="donor_finish"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/versions/(?P<number>[0-9]+)/$", donor_views.donor_version,
        name="donor_version"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/versions/(?P<number>[0-9]+)/pdf/$", donor_views.donor_version_pdf,
        name="donor_version_pdf"),
    url(r"^donor-report/(?P<month_id>[0-9]+)/versions/(?P<number>[0-9]+)/copy/$", donor_views.donor_version_copy,
        name="donor_version_copy"),
]
