from django.core.management.base import BaseCommand

from invoices.models import DEFAULT_QUANTITY_REASONS, QuantityReason


class Command(BaseCommand):
    help = "Adds the default reasons for changing a kit quantity on a bill; reasons already there are left as they are."

    def handle(self, *args, **options):
        made = 0
        for position, text in enumerate(DEFAULT_QUANTITY_REASONS, start=1):
            made += QuantityReason.objects.get_or_create(text=text, defaults={"position": position * 10})[1]
        self.stdout.write("Quantity reasons: {} added, {} already there.".format(made, len(DEFAULT_QUANTITY_REASONS) - made))
