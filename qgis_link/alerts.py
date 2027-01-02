"""Mails to the people on the email purpose qgis_access. They hold a username, a laptop's name and counts, nothing else.

The subject is written to the mail log, so it names nobody. A mail that can't be sent never stops the member, and a mail
server that hangs never holds a sign-in: the mail leaves in a thread of its own, after everything was read for it.
"""

import logging
import threading

from django.conf import settings
from django.core.cache import caches
from django.db import connection
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from helpers.services.send_email import send_email
from notification.services import contacts

logger = logging.getLogger(__name__)

PURPOSE = "qgis_access"
TEMPLATE = "qgis_link/laptop_email.html"
TWO_DAYS = 2 * 24 * 60 * 60


def people_page():
    try:
        address = reverse("qgis:tab", args=["people"])
    except NoReverseMatch:
        address = reverse("qgis:control")
    return (settings.BASE_APP_URL or "").rstrip("/") + address


def first_time(mark, seconds):
    """True when nobody left this mark in that time. A broken cache says True: one line or mail too many stops nobody."""
    try:
        return caches["qgis"].add(mark, 1, seconds)
    except Exception as error:
        logger.error("QGIS mark not kept, the cache failed: %s", type(error).__name__)
        return True


def forget(mark):
    try:
        caches["qgis"].delete(mark)
    except Exception as error:
        logger.error("QGIS mark not removed, the cache failed: %s", type(error).__name__)


def in_background(work):
    """Run work() off the request, as master.home_insights does."""
    def run():
        try:
            work()
        finally:
            connection.close()

    threading.Thread(target=run, daemon=True).start()


def send(subject, line, facts, button, failed=None):
    """Hand the mail over and return at once; True when it was handed over. `failed()` runs when it could not leave."""
    try:
        to, cc, bcc = contacts.recipients_for(PURPOSE)
        if not to:
            return False
        link = people_page()
        text = "\n".join([line, ""] + ["{}: {}".format(name, value) for name, value in facts] + ["", link])
        context = {"title": subject, "line": line, "facts": facts, "link": link, "button": button}
        in_background(lambda: deliver(to, cc, bcc, subject, text, context, failed))
        return True
    except Exception as error:
        logger.error("QGIS plugin mail could not be sent: %s", type(error).__name__)
        return False


def deliver(to, cc, bcc, subject, text, context, failed=None):
    try:
        send_email(to, subject, template_name=TEMPLATE, context=context, plain_message=text, cc=cc, bcc=bcc)
    except Exception as error:
        logger.error("QGIS plugin mail could not be sent: %s", type(error).__name__)
        if failed:
            failed()


def new_laptop(laptop):
    return send(
        "QGIS plugin: a laptop waits for approval",
        "Someone signed in to the QGIS plugin with a correct password on a laptop that is not approved. "
        "No data has been sent to it. Approve it only if you know that this person uses it.",
        [("Member", laptop.user.get_username()), ("Laptop", laptop.name or "no name"),
         ("Asked on", timezone.localtime(laptop.asked_on).strftime("%d %b %Y, %I:%M %p"))],
        "Approve or refuse")


def many_slums(user, count, day):
    """At most one a day for a person. Tried again at their next slum when the mail didn't leave."""
    mark = "many-slums-{}-{}".format(user.pk, day.isoformat())
    if not first_time(mark, TWO_DAYS):
        return False
    sent = send(
        "QGIS plugin: many slums downloaded in one day",
        "One member has taken household data of many slums today. Downloads stop at {} different slums a day, "
        "unless you lift the limit for that day.".format(settings.QGIS_SLUMS_A_DAY),
        [("Member", user.get_username()), ("Slums today", count), ("Day", day.strftime("%d %b %Y"))],
        "See their laptops", failed=lambda: forget(mark))
    if not sent:
        forget(mark)
    return sent
