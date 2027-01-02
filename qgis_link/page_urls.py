"""The control page's addresses. The tab pattern stays last: it takes any single word."""

from django.conf.urls import url

from qgis_link import views, views_changes, views_people, views_release, views_review, views_sharing, views_usage

urlpatterns = [
    url(r"^$", views.control, name="control"),
    url(r"^usage\.xlsx$", views_usage.usage_excel, name="usage_excel"),
    url(r"^changes\.xlsx$", views_changes.changes_excel, name="changes_excel"),
    url(r"^person/(?P<pk>\d{1,9})/$", views_usage.person, name="person"),
    url(r"^sharing/start/$", views_sharing.profile_start, name="profile_start"),
    url(r"^sharing/save/$", views_sharing.profile_save, name="profile_new"),
    url(r"^sharing/(?P<pk>\d{1,9})/save/$", views_sharing.profile_save, name="profile_save"),
    url(r"^sharing/(?P<pk>\d{1,9})/maps/$", views_sharing.profile_maps, name="profile_maps"),
    url(r"^sharing/(?P<pk>\d{1,9})/delete/$", views_sharing.profile_delete, name="profile_delete"),
    url(r"^checks/save/$", views_sharing.checks_save, name="checks_save"),
    url(r"^people/profile/$", views_people.person_profile, name="person_profile"),
    url(r"^people/(?P<pk>\d{1,9})/changes/$", views_people.access_save, name="access_save"),
    url(r"^people/(?P<pk>\d{1,9})/end/$", views_people.laptops_end, name="laptops_end"),
    url(r"^people/(?P<pk>\d{1,9})/lift/$", views_people.limit_lift, name="limit_lift"),
    url(r"^laptops/(?P<pk>\d{1,9})/$", views_people.laptop_decide, name="laptop_decide"),
    url(r"^signins/(?P<pk>\d{1,9})/end/$", views_people.sign_in_end, name="sign_in_end"),
    url(r"^houses/(?P<city_id>\d{1,9})\.xlsx$", views_review.houses_excel, name="houses_excel"),
    url(r"^verdicts/(?P<slum_id>\d{1,9})/$", views_review.verdict_save, name="verdict_save"),
    url(r"^reports/(?P<pk>\d{1,9})/answer/$", views_review.report_answer, name="report_answer"),
    url(r"^requests/(?P<pk>\d{1,9})/answer/$", views_review.request_answer, name="request_answer"),
    url(r"^plugin/upload/$", views_release.release_save, name="release_save"),
    url(r"^plugin/(?P<pk>\d{1,9})/stage/$", views_release.release_stage, name="release_stage"),
    url(r"^install/$", views_release.install, name="install"),
    url(r"^install/file/$", views_release.install_file, name="install_file"),
    url(r"^(?P<tab>[a-z]+)/$", views.control, name="tab"),
]
