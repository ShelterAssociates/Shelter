from django.conf.urls import include, url
from django.contrib import admin
from sponsor.views import *

urlpatterns = [
    url(
        r"^files/(?P<kind>document|image)/(?P<pk>\d+)/$",
        project_file,
        name="sponsor_project_file",
    ),
    url(r"^ffreport/(?P<pk>\d+)/$", ff_report_zip, name="sponsor_ff_report_zip"),
    # Donor cards attached by staff; 404 until settings.SPONSOR_CARDS_VISIBLE is on. Above the catch-all below.
    url(r"^cards/$", donor_cards, name="sponsor_cards"),
    url(r"^cards/(?P<pk>\d+)/$", donor_card_view, name="sponsor_card"),
    url(r"^cards/(?P<pk>\d+)/pdf/$", donor_card_pdf, name="sponsor_card_pdf"),
    url(r"^(?P<slumname>.*)/$", create_zip, name="create_zip"),
    url(r"^$", sponsors, name="sponsors"),
]
