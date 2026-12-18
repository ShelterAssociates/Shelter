"""Find household entries already voided in AVNI whose data still shows in the mastersheet, and (with --apply) take it out.

Reads only the web app's own copy of AVNI: no AVNI call is made.

    python manage.py avni_voided_entries            # count and list, change nothing
    python manage.py avni_voided_entries --apply    # take the data out, logged in the Sanitation desk change log
"""

from collections import Counter

from django.core.management.base import BaseCommand

from avni.sync import voided_entries


class Command(BaseCommand):
    help = "Voided tracking, daily reporting and factsheet entries still shown in the mastersheet (no AVNI calls)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Take the data out (default: only report)")

    def handle(self, *args, **options):
        apply = options["apply"]
        ids = voided_entries.voided_in_copy()
        found, kinds = [], Counter()
        for external_id in ids:
            changes = voided_entries.undo(external_id, apply=apply)
            if changes:
                record = voided_entries.Record.objects.filter(external_id=external_id).order_by("-version").first()
                found.append((record, changes))
                kinds[record.encounter_type] += 1
        self.stdout.write("{} voided entries are in the web app's copy of AVNI (no AVNI call was made).".format(len(ids)))
        self.stdout.write("{} voided entr{} in the mastersheet{}".format(
            len(found), "y still shows" if len(found) == 1 else "ies still show", ": " + ", ".join("{} {}".format(n, k) for k, n in kinds.items()) if found else "."))
        for record, changes in found:
            self.stdout.write("  slum {} house {}: {} {}: {}".format(
                record.slum_id, record.household_number, record.encounter_type, record.external_id,
                "; ".join("{} {} -> {}".format(c["column"], c["old"], c["new"]) for c in changes)))
        self.stdout.write("Taken out, and logged in the Sanitation desk change log." if apply and found else
                          "Nothing was changed. Run again with --apply to take them out." if found else "")
