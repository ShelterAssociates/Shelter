"""One switch for every scheduled email: Admin, Email purposes, "All scheduled emails" (key routine_emails).

Failure alerts, passwords and mails a person sends with a button do not ask here. Switched off, the jobs still run."""

import logging

from django.conf import settings

from notification.services import reporting

logger = logging.getLogger(__name__)
PURPOSE = "routine_emails"


def switched_on():
    """The row in admin decides; without one, settings.ROUTINE_EMAILS_DEFAULT."""
    from notification.models import EmailPurpose

    active = EmailPurpose.objects.filter(key=PURPOSE).values_list("is_active", flat=True).first()
    return settings.ROUTINE_EMAILS_DEFAULT if active is None else active


def words(mailed, seen):
    """What a screen may say: `mailed` while the scheduled mails are on, else `seen` (where it is read instead)."""
    return mailed if switched_on() else seen


def may_send(what, test_to=None):
    """Whether a scheduled mail may leave now: always to a test address. A mail held back is one log line and a note on
    the run."""
    if test_to or switched_on():
        return True
    logger.info("Scheduled emails are switched off: %s not sent", what)
    reporting.note(emails="Scheduled emails are switched off, nothing sent")
    return False
