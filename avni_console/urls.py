from django.conf.urls import url

from . import views

app_name = "avni_console"

urlpatterns = [
    url(r"^$", views.index, name="index"),
    url(r"^dry-run/rhs/$", views.dry_run_rhs, name="dry_run_rhs"),
    url(r"^queue/(?P<job_key>[a-z_]+)/$", views.queue_job, name="queue"),
    url(r"^runs/$", views.runs, name="runs"),
    url(r"^runs/(?P<pk>[0-9]+)/$", views.run_detail, name="run_detail"),
    url(r"^runs/(?P<pk>[0-9]+)/detail-file/$", views.run_detail_file, name="run_detail_file"),
    url(r"^runs/(?P<pk>[0-9]+)/changes\.csv$", views.run_changes_csv, name="run_changes_csv"),
    url(r"^runs/(?P<pk>[0-9]+)/retry/$", views.run_retry, name="run_retry"),
    url(r"^forms/levels\.json$", views.levels_json, name="levels_json"),
    url(r"^forms/(?P<pk>[0-9]+)/questions\.json$", views.questions_json, name="questions_json"),
    url(r"^forms/(?P<pk>[0-9]+)/template\.xlsx$", views.template_xlsx, name="template_xlsx"),
    url(r"^forms/addresses\.json$", views.addresses_json, name="addresses_json"),
    url(r"^bulk/new/$", views.bulk_new, name="bulk_new"),
    url(r"^bulk/(?P<pk>[0-9]+)/preview/$", views.bulk_preview, name="bulk_preview"),
    url(r"^bulk/(?P<pk>[0-9]+)/$", views.bulk_detail, name="bulk_detail"),
    url(r"^bulk/(?P<pk>[0-9]+)/retry/$", views.bulk_retry, name="bulk_retry"),
    url(r"^volunteer-encounters/move/$", views.encounter_move_new, name="encounter_move"),
    url(r"^volunteer-encounters/move/queue/$", views.encounter_move_queue, name="encounter_move_queue"),
    url(r"^volunteer-encounters/void/$", views.encounter_move_void, name="encounter_move_void"),
    url(r"^subjects/$", views.subject_explorer, name="subjects"),
    url(r"^subjects/preview/$", views.subject_preview, name="subject_preview"),
    url(r"^subjects/sync/$", views.subject_sync_queue, name="subject_sync_queue"),
]
