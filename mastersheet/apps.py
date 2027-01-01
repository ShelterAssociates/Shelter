from django.apps import AppConfig
from django.db.models.signals import post_migrate


class MastersheetConfig(AppConfig):
    name = "mastersheet"

    def ready(self):
        from mastersheet.writeoff import lock_after_migrate

        post_migrate.connect(lock_after_migrate, sender=self, dispatch_uid="mastersheet.writeoff_lock")
