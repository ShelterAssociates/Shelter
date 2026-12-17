from django.apps import AppConfig


class AvniConfig(AppConfig):
    name = "avni"
    verbose_name = "AVNI integration"

    def ready(self):
        from avni import signals  # noqa: F401  (connects the receivers)
