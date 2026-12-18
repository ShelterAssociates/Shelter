"""Fill in who uploaded the records synced before that was kept. Reads AVNI one request at a time.

Nothing else of a record is changed. Dry run unless --apply.
"""

from django.core.management.base import BaseCommand

from avni.provider import AvniProvider
from survey import window
from survey.models import Record
from verification.services import facts

PROGRAM = "Sanitation program"
LISTINGS = (
    ("subject", facts.REGISTER, "", ""),
    ("program_encounter", "Household", PROGRAM, facts.TRACKING),
    ("program_encounter", "Household", PROGRAM, facts.DAILY),
    ("program_encounter", "Household", PROGRAM, facts.FACTSHEET_FORM),
)


def run(since, apply, provider=None, out=print):
    provider = provider or AvniProvider()
    filled = 0
    for kind, subject_type, program, encounter_type in LISTINGS:
        seen = found = 0
        for raw in provider.iter_records(kind, subject_type, program, encounter_type, since, ()):
            audit = raw.get("audit") or {}
            seen += 1
            rows = Record.objects.filter(provider=provider.key, external_id=raw.get("ID"), created_by__isnull=True)
            if audit.get("Created by") and rows.exists():
                found += 1
                if apply:
                    rows.update(created_by=audit["Created by"][:150], last_modified_by=(audit.get("Last modified by") or "")[:150] or None)
        out("{}: {} read, {} {}".format(encounter_type or subject_type, seen, found, "filled" if apply else "to fill"))
        filled += found
    return filled


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--since", default="2026-12-01", help="Records changed in AVNI since this day (YYYY-MM-DD)")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        run(window.format_from_date(options["since"]), options["apply"], out=self.stdout.write)
