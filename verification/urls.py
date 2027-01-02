from django.conf.urls import url

from verification import views, views_levels

app_name = "verification"

urlpatterns = [
    url(r"^$", views.workbench, name="workbench"),
    url(r"^queue\.json$", views.queue_json, name="queue_json"),
    url(r"^item/(?P<pk>\d+)\.json$", views.item_json, name="item_json"),
    url(r"^item/(?P<pk>\d+)/decide\.json$", views.decide_json, name="decide_json"),
    url(r"^verify\.json$", views.verify_json, name="verify_json"),
    url(r"^item/(?P<pk>\d+)/verify-direct\.json$", views.verify_direct_json, name="verify_direct_json"),
    url(r"^item/(?P<pk>\d+)/direct-check\.json$", views.direct_check_json, name="direct_check_json"),
    url(r"^item/(?P<pk>\d+)/avni\.json$", views.tell_avni_json, name="tell_avni_json"),
    url(r"^item/(?P<pk>\d+)/reopen\.json$", views.reopen_json, name="reopen_json"),
    url(r"^item/(?P<pk>\d+)/note\.json$", views.note_json, name="note_json"),
    url(r"^gap/(?P<pk>\d+)/accept\.json$", views.gap_accept_json, name="gap_accept_json"),
    url(r"^photo\.json$", views.photo_json, name="photo_json"),
    url(r"^records\.json$", views.records_json, name="records_json"),
    url(r"^refresh\.json$", views.refresh_json, name="refresh_json"),
    url(r"^household/(?P<slum_id>\d+)/(?P<house>[^/]+)/$", views.household, name="household"),
    url(r"^slum/(?P<slum_id>\d+)/visits\.json$", views.visits_json, name="visits_json"),
    url(r"^slum/(?P<slum_id>\d+)/link\.json$", views.link_json, name="link_json"),
    url(r"^link/(?P<pk>\d+)/remove\.json$", views.unlink_json, name="unlink_json"),
    url(r"^slum/(?P<slum_id>\d+)/$", views.slum_register, name="slum"),
    url(r"^tasks/$", views.tasks, name="tasks"),
    url(r"^challans/$", views.challans, name="challans"),
    url(r"^missing/$", views.missing, name="missing"),
    url(r"^missing/accept/$", views.missing_accept, name="missing_accept"),
    url(r"^missing/note/$", views.missing_note, name="missing_note"),
    url(r"^levels/$", views_levels.levels_page, name="levels"),
    url(r"^levels/save/$", views_levels.level_save, name="level_save"),
    url(r"^levels/do/$", views_levels.level_do, name="level_do"),
    url(r"^levels/rules/$", views_levels.level_rules, name="level_rules"),
    url(r"^overview/$", views.overview, name="overview"),
    url(r"^report/(?P<city_id>\d+)\.xlsx$", views.city_report, name="city_report"),
]
