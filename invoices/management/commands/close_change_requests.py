"""After a sync: close change requests whose corrected value AVNI now shows, and check requests whose paper was decided."""

from django.core.management.base import BaseCommand

from invoices import requests


class Command(BaseCommand):
    help = "Close corrected change requests that the synced AVNI copy now confirms; close decided check requests."

    def handle(self, *args, **options):
        self.stdout.write("Change requests closed: {}".format(requests.close_after_sync()))
