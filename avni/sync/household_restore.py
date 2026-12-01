"""Household rows removed while AVNI still held a live registration for them, put back as they were.

Before the sync asked AVNI who else holds a household number (avni.sync.holders), a voided
registration took its row along even when another registration of the same slum and number was live.
Those rows come back from a database copy taken before the removal, unchanged, with their sanitation
follow-ups and their members (with enrolments and follow-up visits).

1. `manage.py restore_households --find --slum ID,ID,... [--report FILE]` lists the households AVNI
   holds live that have no row (reads AVNI, writes nothing but the report).
2. `manage.py export_removed_households --report FILE --out ROWS [--database-name NAME]`, run where
   the older copy is, writes their rows.
3. `manage.py restore_households --rows ROWS [--apply]` puts back every row and member still missing
   (no AVNI call). Then `manage.py run_job member_summary`.

ROWS holds mastersheet answers (names, phone numbers): internal only, keep it off public storage and
delete it once the rows are back.
"""

import csv
import json
from collections import Counter

from django.core.serializers.json import DjangoJSONEncoder
from django.db import connections, transaction

from avni.locations import slum_location_uuids
from avni.provider import sync_context
from avni.sync import holders
from graphs.models import FollowupData, HouseholdData, MemberData, MemberEncounterData, MemberProgramData
from master.models import Slum
from survey.identity import household_number_from

REPORT_HEADER = ["slum_id", "slum", "household_number", "avni_id"]
ROW_FIELDS = ("household_number", "slum_id", "city_id", "submission_date", "created_date", "rhs_data", "ff_data",
              "kobo_id", "ff_kobo_id")
FOLLOWUP_FIELDS = ("household_number", "slum_id", "city_id", "submission_date", "created_date", "followup_data",
                   "flag_followup_in_rhs", "kobo_id")


def missing_households(slum_id, context, numbers=()):
    """Live AVNI registrations of a slum whose number has no HouseholdData row (only `numbers`, when given)."""
    held = {household_number_from(number) for number in
            HouseholdData.objects.filter(slum_id=slum_id).values_list("household_number", flat=True)}
    wanted = {household_number_from(number) for number in numbers}
    missing = []
    for location_uuid in slum_location_uuids(slum_id):
        for number, records in sorted(holders.location_households(location_uuid, context).items()):
            if number and number not in held and (not wanted or number in wanted):
                missing.extend(record for record in records if holders.slum_of(record) == slum_id)
    return missing


def find(slum_ids, numbers=(), report="restore_households_report.csv", api=None, out=print):
    """Write the households AVNI holds live that have no row. Returns how many."""
    context = sync_context(api)
    names = dict(Slum.objects.filter(id__in=slum_ids).values_list("id", "name"))
    lines = []
    for slum_id in sorted(names):
        try:
            missing = missing_households(slum_id, context, numbers)
        except Exception as exc:
            out("Slum {} ({}): AVNI not read: {}".format(slum_id, names[slum_id], exc))
            continue
        if missing:
            out("Slum {} ({}): {} household(s) live in AVNI with no row".format(slum_id, names[slum_id], len(missing)))
        lines.extend([slum_id, names[slum_id], holders.number_of(record), record["ID"]] for record in missing)
        for location_uuid in slum_location_uuids(slum_id):
            context.location_households.pop(location_uuid, None)
    with open(report, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(REPORT_HEADER)
        writer.writerows(lines)
    out("{} household(s) in {} slum(s). Report: {}".format(len(lines), len(names), report))
    return len(lines)


def fields_of(row, skip=()):
    return {field.attname: getattr(row, field.attname) for field in row._meta.concrete_fields
            if field.attname not in ("id",) + tuple(skip)}


def members_of(slum_id, number, using):
    """A household's members as the database holds them, each with her enrolments and their visits."""
    members = []
    for member in MemberData.objects.using(using).filter(slum_id=slum_id, household_number__in=(number, number.zfill(4))):
        visits = list(MemberEncounterData.objects.using(using).filter(member_id=member.id))
        programs = [{"fields": fields_of(program, skip=("member_id",)),
                     "visits": [fields_of(visit, skip=("member_id", "program_id")) for visit in visits if visit.program_id == program.id]}
                    for program in MemberProgramData.objects.using(using).filter(member_id=member.id)]
        members.append({"fields": fields_of(member), "programs": programs,
                        "visits": [fields_of(visit, skip=("member_id", "program_id")) for visit in visits if visit.program_id is None]})
    return members


def export_rows(report, out_path, database_name=None, out=print):
    """Write the rows, follow-ups and members of the households in a report, as this database holds them."""
    using = "default"
    if database_name:
        using = "older_copy"
        connections.databases[using] = dict(connections.databases["default"], NAME=database_name)
    with open(report, newline="", encoding="utf-8") as handle:
        wanted = sorted({(int(line["slum_id"]), line["household_number"]) for line in csv.DictReader(handle)})
    written = members = 0
    with open(out_path, "w", encoding="utf-8") as handle:
        for slum_id, number in wanted:
            row = HouseholdData.objects.using(using).filter(slum_id=slum_id, household_number=number).values(*ROW_FIELDS).first()
            if row is None:
                continue
            line = {"row": row, "members": members_of(slum_id, number, using),
                    "followups": list(FollowupData.objects.using(using).filter(slum_id=slum_id, household_number=number)
                                      .values(*FOLLOWUP_FIELDS))}
            handle.write(json.dumps(line, cls=DjangoJSONEncoder) + "\n")
            written += 1
            members += len(line["members"])
    out("{} of {} household(s) found, with {} member(s), and written to {}".format(written, len(wanted), members, out_path))
    return written


def read_rows(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def is_missing(line):
    row = line["row"]
    return not HouseholdData.objects.filter(slum_id=row["slum_id"], household_number=row["household_number"]).exists()


def put_back(line):
    """The row and its follow-ups as they were."""
    HouseholdData.objects.create(**line["row"])
    for followup in line["followups"]:
        FollowupData.objects.create(**followup)


def put_back_members(line):
    """The household's members that are not in the table, with their enrolments and visits. Returns how many."""
    added = 0
    for item in line.get("members") or ():
        if MemberData.objects.filter(member_uuid=item["fields"]["member_uuid"]).exists():
            continue
        member = MemberData.objects.create(**item["fields"])
        for visit in item["visits"]:
            MemberEncounterData.objects.create(member=member, **visit)
        for enrolment in item["programs"]:
            program = MemberProgramData.objects.create(member=member, **enrolment["fields"])
            for visit in enrolment["visits"]:
                MemberEncounterData.objects.create(member=member, program=program, **visit)
        added += 1
    return added


def restore(rows_path, apply=False, out=print):
    """Put back every row and member of the file that is still missing. Returns counts."""
    lines = read_rows(rows_path)
    counts = Counter()
    for line in lines:
        missing = is_missing(line)
        counts["rows missing" if missing else "rows already there"] += 1
        absent = [item for item in line.get("members") or ()
                  if not MemberData.objects.filter(member_uuid=item["fields"]["member_uuid"]).exists()]
        counts["members missing"] += len(absent)
        if not apply:
            continue
        with transaction.atomic():
            if missing:
                put_back(line)
                counts["rows put back"] += 1
            counts["members put back"] += put_back_members(line)
    out("{} household(s) in the file: {}.".format(len(lines), ", ".join("{} {}".format(n, key) for key, n in sorted(counts.items()))))
    out("Written. Run `manage.py run_job member_summary` next." if apply else "Nothing written. Run again with --apply.")
    return counts
