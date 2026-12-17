"""Keeps a filter menu complete: a filter saved in the admin gets its menu line straight away.

Only menus that already exist are touched. A preset without one keeps the app's own order until
an admin (or seed_map_filters) fills its menu.
"""

from django.db.models.signals import post_save
from django.dispatch import receiver

from avni import filter_menu
from avni.models import (
    AvniFilterPreset,
    AvniFilterPresetItem,
    AvniFollowUpRule,
    AvniMapFilter,
    AvniRuleFilter,
    AvniStageFilter,
)


def preset_of(instance):
    if isinstance(instance, AvniFilterPreset):
        return instance
    if isinstance(instance, (AvniFilterPresetItem, AvniRuleFilter)):
        return instance.preset
    if isinstance(instance, (AvniStageFilter, AvniFollowUpRule)):
        return instance.item.preset
    return None  # an answer question is offered by every preset


@receiver(post_save, sender=AvniFilterPreset)
@receiver(post_save, sender=AvniFilterPresetItem)
@receiver(post_save, sender=AvniStageFilter)
@receiver(post_save, sender=AvniFollowUpRule)
@receiver(post_save, sender=AvniRuleFilter)
@receiver(post_save, sender=AvniMapFilter)
def add_menu_lines(sender, instance, raw=False, **kwargs):
    if raw:
        return  # loaddata: the fixture carries its own menu lines
    filter_menu.sync_existing_menus(preset_of(instance))
