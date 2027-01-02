from django.apps import AppConfig


class QgisLinkConfig(AppConfig):
    name = "qgis_link"
    verbose_name = "QGIS plugin"

    def ready(self):
        from qgis_link import signals  # noqa: F401
