"""Repairs for the Material Delivery Register in the synced copy.

Before 18-12-2026 a challan was stored with its challan number as a household number, so challan 578 and house
578 of one slum competed for one number: the second was not stored, and a false "duplicate household" group held
back the household's later entries. A challan now never takes a number (provider.NOT_A_HOUSEHOLD); this clears
what was stored before, and is run by the nightly challan step, so it costs nothing once it has run.
"""

from avni.provider import REGISTER_SUBJECT_TYPE
from survey import duplicates
from survey.models import Record, SyncDuplicate


def forget_challan_numbers():
    """Clear house numbers stored on challans and close the false duplicate groups. Returns the ids those groups
    held back, which the caller syncs again."""
    challans = Record.objects.filter(subject_type=REGISTER_SUBJECT_TYPE)
    challans.exclude(household_number="", household__isnull=True).update(household_number="", household=None)
    ids = set(challans.values_list("external_id", flat=True))
    released = []
    for group in SyncDuplicate.objects.filter(kind=SyncDuplicate.HOUSEHOLD, status=SyncDuplicate.OPEN):
        members = list(group.external_ids or [])
        if not set(members) & ids:
            continue
        others = [external_id for external_id in members if external_id not in ids]
        group.external_ids = others
        group.save(update_fields=["external_ids"])
        if len(others) < 2:
            duplicates.resolve(group, "a challan is not a household")
            released.extend(others)
    return released
