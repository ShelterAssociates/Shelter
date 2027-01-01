from django.conf.urls import url

from sanitation_desk import views

app_name = "sanitation_desk"

UUID = r"(?P<uuid>[0-9A-Za-z-]{1,100})"

urlpatterns = [
    url(r"^$", views.home, name="home"),
    url(r"^slum/(?P<slum_id>[0-9]+)/$", views.slum, name="slum"),
    url(r"^slum/(?P<slum_id>[0-9]+)/challans\.json$", views.challans_json, name="challans_json"),
    url(r"^slum/(?P<slum_id>[0-9]+)/challan/" + UUID + r"\.json$", views.challan_json, name="challan_json"),
    url(r"^slum/(?P<slum_id>[0-9]+)/challan/" + UUID + r"/candidates\.json$", views.candidates_json, name="candidates_json"),
    url(r"^slum/(?P<slum_id>[0-9]+)/resolve\.json$", views.resolve_json, name="resolve_json"),
    url(r"^slum/(?P<slum_id>[0-9]+)/sync\.json$", views.sync, name="sync"),
    url(r"^slum/(?P<slum_id>[0-9]+)/latest/(?P<kind>[A-Za-z]+)/" + UUID + r"\.json$", views.latest, name="latest"),
    url(r"^slum/(?P<slum_id>[0-9]+)/households\.json$", views.households_json, name="households_json"),
    url(r"^slum/(?P<slum_id>[0-9]+)/entry/(?P<kind>[A-Za-z]+)/" + UUID + r"\.json$", views.entry_json, name="entry_json"),
    url(r"^slum/(?P<slum_id>[0-9]+)/preview\.json$", views.preview, name="preview"),
    url(r"^slum/(?P<slum_id>[0-9]+)/batches\.json$", views.batches_json, name="batches"),
    url(r"^slum/(?P<slum_id>[0-9]+)/changes\.json$", views.changes_json, name="changes_json"),
    url(r"^slum/(?P<slum_id>[0-9]+)/notes\.json$", views.notes_json, name="notes_json"),
    url(r"^slum/(?P<slum_id>[0-9]+)/notes/add\.json$", views.note_add, name="note_add"),
    url(r"^notes/(?P<pk>[0-9]+)/done\.json$", views.note_done, name="note_done"),
    url(r"^confirm\.json$", views.confirm, name="confirm"),
    url(r"^changes/$", views.changes, name="changes"),
    url(r"^changes/(?P<pk>[0-9]+)/$", views.change_detail, name="change_detail"),
    url(r"^changes/record/(?P<pk>[0-9]+)/recheck\.json$", views.recheck, name="recheck"),
    url(r"^changes/record/(?P<pk>[0-9]+)/revert\.json$", views.revert, name="revert"),
    url(r"^rules/$", views.rules, name="rules"),
    url(r"^shifted/$", views.shifted_page, name="shifted"),
    url(r"^shifted/rows\.json$", views.shifted_rows, name="shifted_rows"),
    url(r"^shifted/check\.json$", views.shifted_check, name="shifted_check"),
    url(r"^shifted/apply\.json$", views.shifted_apply, name="shifted_apply"),
    url(r"^old-date/$", views.old_date_page, name="old_date"),
    url(r"^old-date/check\.json$", views.old_date_check, name="old_date_check"),
    url(r"^old-date/apply\.json$", views.old_date_apply, name="old_date_apply"),
]
