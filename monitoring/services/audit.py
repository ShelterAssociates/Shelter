"""Who filled and last changed a household's toilet entry, from AVNI's own audit fields."""

from survey.models import Record
from survey.versions import current_version
from verification.services.facts import DAILY, TRACKING


def audit_of(slum_id, uuids):
    """{household uuid: {created_by, modified_by, modified_at}}; the Tracking entry wins over Daily Reporting."""
    rows = Record.objects.filter(
        slum_id=slum_id, kind="program_encounter", encounter_type__in=(TRACKING, DAILY), is_voided=False,
        subject_external_id__in=list(uuids), version=current_version(slum_id),
    ).values("subject_external_id", "encounter_type", "created_by", "last_modified_by", "last_modified_at")
    best = {}
    for row in rows:
        key = row["subject_external_id"]
        rank = (row["encounter_type"] == TRACKING, row["last_modified_at"] is not None, row["last_modified_at"] or 0)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, row)
    return {key: {"created_by": row["created_by"] or "", "modified_by": row["last_modified_by"] or "",
                  "modified_at": row["last_modified_at"]} for key, (_, row) in best.items()}
