"""Gives the first logins access to the staff appraisal: manage.py appraisal_access <login> [<login> ...]

Only while nobody has full access. After that, those who have it give and take it in admin."""

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from appraisal import constants as c
from appraisal.models import Access
from appraisal.services.audit import note


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("logins", nargs="+")

    @transaction.atomic
    def handle(self, *args, **options):
        if Access.objects.filter(level=c.FULL, user__is_active=True).exists():
            raise CommandError("Somebody has full access already. They can give it in admin, under Appraisal access.")
        for login in options["logins"]:
            user = User.objects.filter(username=login, is_active=True).first()
            if user is None:
                raise CommandError("There is no active login {}. Nobody was given access.".format(login))
            Access.objects.update_or_create(user=user, defaults={"level": c.FULL, "given_by": "server"})
            note("server", "access given", login=login, level=c.FULL)
            self.stdout.write("{} has full access.".format(login))
