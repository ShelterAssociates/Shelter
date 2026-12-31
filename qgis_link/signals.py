"""Switching an account off ends its plugin keys for good: switched on again, the person signs in again."""

from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from qgis_link import switch


@receiver(post_save, sender=User, dispatch_uid="qgis_end_keys_of_a_closed_account")
def end_keys(sender, instance, created, raw=False, **kwargs):
    if created or raw or instance.is_active or not switch.enabled():
        return
    from qgis_link import keys
    from qgis_link.models import SignIn

    keys.close(SignIn.objects.filter(user=instance), None, timezone.now())
