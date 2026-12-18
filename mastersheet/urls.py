from django.conf.urls import include, url
from django.contrib import admin
from django.contrib.auth import views as auth_views

from mastersheet.views import *
from mastersheet import sheet_views

urlpatterns = [
    url(r"^sheet/$", sheet_views.sheet_page, name="sheet_page"),
    url(r"^sheet/data/$", sheet_views.sheet_data, name="sheet_data"),
    url(r"^sheet/rows/$", sheet_views.sheet_rows, name="sheet_rows"),
    url(r"^sheet/household/$", sheet_views.sheet_household, name="sheet_household"),
    url(r"^sheet/accounts/$", sheet_views.sheet_accounts, name="sheet_accounts"),
    url(r"^sheet/members/$", sheet_views.sheet_members, name="sheet_members"),
    url(r"^sheet/export/$", sheet_views.sheet_export, name="sheet_export"),
    url(r"^sheet/form/$", sheet_views.sheet_form, name="sheet_form"),
    url(
        r"^report_table_cm_activity_count/$",
        report_table_cm_activity_count,
        name="report_table_cm_activity_count",
    ),
    url(r"^report_table_cm/$", report_table_cm, name="report_table_cm"),
    url(
        r"^report_table/$", give_report_table_numbers, name="give_report_table_numbers"
    ),
    url(
        r"^report_table_accounts/$",
        give_report_table_numbers_accounts,
        name="give_report_table_numbers_accounts",
    ),
    url(r"^details/$", give_details, name="give_details"),
    url(r"^report/$", render_report, name="render_report"),
    url(r"^show/report/$", create_report, name="create_report"),
    url(r"^delete_selected/$", delete_selected, name="delete_selected"),
    url(r"^files/$", file_ops, name="file_ops"),
    url(r"^columns/$", define_columns, name="define_columns"),
    url(r"^show/mastersheet/$", renderMastersheet, name="renderMastersheet"),
    url(r"^list/show/$", masterSheet, name="masterSheet"),
    url(r"^sync/slum/$", sync_kobo_data, name="sync_kobo_data"),
    url(
        r"^account/excel/$", accounts_excel_generation, name="accounts_excel_generation"
    ),
    url(r"^accounts/$", accounts_home, name="accounts_home"),
    url(r"^accounts/data/$", accounts_report_data, name="accounts_report_data"),
    url(
        r"^accounts/slums/$", accounts_slums_for_city, name="accounts_slums_for_city"
    ),
    url(r"^show/summery/$", renderSummery, name="renderSummery"),
    url(r"^show/showSummery/$", ProcessShortView, name="ProcessShortView"),
    url(r"^gisDataDownload/$", gisDataDownload, name="gisDataDownload"),
    url(
        r"^rim-data-download/$", rim_data_download, name="rim_data_download"
    ),
    url(
        r"^rim-data-download/slums/$",
        rim_data_slums_for_city,
        name="rim_data_slums_for_city",
    ),
    url(
        r"^rim-data-download/submit/$",
        rim_data_download_submit,
        name="rim_data_download_submit",
    ),
    url(
        r"^rim-data-download/download/(?P<export_id>[0-9a-f]+)/$",
        rim_export_download,
        name="rim_export_download",
    ),
    url(r"^addSponsor/$", addSponsor, name="gisDataDownload"),
    url(r"^sponsorprojectList/$", sponsorprojectList, name="sponsorprojectList"),
]
