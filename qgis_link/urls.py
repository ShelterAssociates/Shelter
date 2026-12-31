from django.conf.urls import include, url

from qgis_link import page_urls

app_name = "qgis"

urlpatterns = [url(r"^api/", include("qgis_link.api_urls"))] + page_urls.urlpatterns
