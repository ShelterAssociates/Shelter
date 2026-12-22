"""Compares donor cards made by hand with what the records give for the same months. Reads only, writes nothing.

    python manage.py donor_card_compare                every donor project
    python manage.py donor_card_compare --project 12   one donor project (SponsorProjectReportDetails id)
    python manage.py donor_card_compare > compare.csv  the table to the file, the notes to the screen

It works while DONOR_CARD_AUTOFILL is off, and is what to run before switching it on. The output holds counts and
slum names only, never household numbers or people.
"""

import csv

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from reports.models import SponsorProjectReportDetails
from reports.services import autofill, donor_figures
from reports.services.donor_card import month_label


def names_of(month):
    """{field key: (section, slum, name)}."""
    names = {}
    for row in month.deliverable_achievements.select_related("deliverable"):
        names["deliverable:%d" % row.id] = ("Deliverable", "", row.deliverable.name)
    for row in month.work_progress.select_related("location", "parameter"):
        names["work:%d" % row.id] = ("Work progress", row.location.name, row.parameter.name)
    for row in month.beneficiary_values.select_related("indicator"):
        names["beneficiary:%d" % row.id] = ("Beneficiaries", "", row.indicator.name)
    return names


class Command(BaseCommand):
    help = "Compares typed donor card numbers with the records. Writes nothing."

    def add_arguments(self, parser):
        parser.add_argument("--project", type=int, help="one donor project's id")

    def handle(self, *args, **options):
        projects = SponsorProjectReportDetails.objects.select_related("sponsor_project__sponsor").order_by("id")
        if options["project"]:
            projects = projects.filter(id=options["project"])
            if not projects:
                raise CommandError("There is no donor project %d." % options["project"])
        out = csv.writer(self.stdout, lineterminator="\n")
        out.writerow(["Project", "Month", "Section", "Slum", "Line", "Typed", "Records, total so far",
                      "Records, this month only", "Typed matches", "Why the records cannot say"])
        owners, slums = autofill.Owners(), {}
        for project in projects:
            months = [month for month in project.monthly_reports.filter(month__lte=timezone.localdate()).order_by("month")
                      if any(any(cells.values()) for cells in donor_figures.fields_of(month).values())]
            if not months:
                self.stderr.write("%s: no month has numbers yet" % project.sponsor_project)
                continue
            records = autofill.ProjectRecords(project, owners, slums)
            for month in months:
                self.compare(out, project, month, records)

    def compare(self, out, project, month, records):
        lines = autofill.month_lines(month, records)
        names, label = names_of(month), month_label(month.month)
        on_card = donor_figures.fields_of(month)
        without = sorted({names[key][2] for line, cells in on_card.items() if line not in lines for key in cells})
        if without:
            self.stderr.write("%s, %s: no rule for %s" % (project.sponsor_project, label, "; ".join(without)))
        said = {note for found in lines.values() for note in found["records"]["notes"]}
        for found in lines.values():
            for key, sentences in found["records"]["gaps"].items():
                said.update(("%s: %s" % (names[key][1], words)).lstrip(": ") for words in sentences)
        for note in sorted(said):
            self.stderr.write("%s, %s: %s" % (project.sponsor_project, label, note))
        for line, found in lines.items():
            cells, typed = found["records"]["cells"], on_card.get(line, {})
            before = found["records"]["before_cells"]
            for key, value in typed.items():
                section, slum, name = names[key]
                total = cells.get(key, "")
                alone = total - before[key] if key in cells else ""
                match = ("" if key not in cells else "total so far" if value == total
                         else "this month only" if value == alone else "neither")
                out.writerow([project.sponsor_project, label, section, slum, name, value, total, alone, match,
                              found["records"]["by_hand"].get(key, "")])
