"""Lists which donor card lines the records can fill, and sets the rule of the standard ones.

    python manage.py donor_card_rules         what each line has now, and what is suggested
    python manage.py donor_card_rules --set   sets the suggestions on lines that have no rule yet

Only a line whose name is exactly one of the standard names gets a suggestion. "Children Beneficiaries" gets none: the
family factsheet counts children under 5 and girls up to 18, not all children. Any other is chosen in the admin, on
the line's own page (Reports: Deliverables, Work progress parameters, Beneficiary indicators).
"""

from django.core.management.base import BaseCommand

from reports.models import BeneficiaryIndicator, Deliverable, WorkProgressParameter

SUGGESTED = (
    (Deliverable, {
        "One Home One Toilet": "completed",
        "Menstrual Hygiene Management": "cups",
        "Community Mobilization": "activities",
    }),
    (WorkProgressParameter, {
        "Total Agreements": "agreements",
        "Material Distributed Households": "material",
        "Toilets Completed": "completed",
        "Toilets Under Construction": "building",
        "Factsheets Assigned": "factsheets",
        "Mobilization Activities Conducted": "activities",
        "Total Members Attended Mobilization": "attended",
    }),
    (BeneficiaryIndicator, {
        "Total Households Benefited": "completed",
        "Total Individuals Benefited": "individuals",
        "Male Beneficiaries": "male",
        "Female Beneficiaries": "female",
        "Disabled Beneficiaries": "disabled",
        "Senior Citizen Beneficiaries": "over_60",
    }),
)


class Command(BaseCommand):
    help = "Lists, or with --set fills in, the rule of each standard donor card line."

    def add_arguments(self, parser):
        parser.add_argument("--set", action="store_true", help="set the suggested rule where a line has none")

    def handle(self, *args, **options):
        for model, suggested in SUGGESTED:
            self.stdout.write(str(model._meta.verbose_name_plural))
            for row in model.objects.order_by("name"):
                advice = suggested.get(row.name.strip(), "")
                if options["set"] and advice and not row.rule:
                    model.objects.filter(pk=row.pk).update(rule=advice)
                    self.stdout.write("  %s: %s (set now)" % (row.name, advice))
                else:
                    self.stdout.write("  %s: %s" % (row.name, row.rule or (
                        "no rule, suggested: %s" % advice if advice else "no rule, stays typed")))
