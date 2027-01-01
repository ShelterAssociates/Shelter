"""The personal link somebody gets for a round.

- The link's secret is worked out from the server's key and the row (never stored): a copy of the database opens nothing.
- It stands after "#" in the address, which browsers never send, so it reaches no server log and no mail scanner can use it.
- It only says whose password to ask for (appraisal/services/passwords.py) and never signs anyone in to the site.
"""

import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from appraisal.models import Link, Password

RESULT_DAYS = 60


def digest(*parts):
    text = ":".join(str(part) for part in parts)
    return hmac.new(settings.SECRET_KEY.encode(), ("appraisal.link:" + text).encode(), hashlib.sha256)


def secret_of(link):
    return "{}.{}".format(link.pk, digest("link", link.pk, link.serial).hexdigest())


def address(link):
    return "{}{}#{}".format((settings.BASE_APP_URL or "").rstrip("/"), reverse("appraisal:open"), secret_of(link))


def for_person(round, person):
    link, _ = Link.objects.get_or_create(round=round, person=person)
    return link


def is_usable(link):
    """For an active person while the round is open, and for a while after results are shown."""
    if not link.person.is_active:
        return False
    if link.round.is_open:
        return True
    shown = link.round.results_at
    return bool(shown and timezone.now() < shown + timedelta(days=RESULT_DAYS))


def find(text):
    """The Link a secret belongs to, or None for anything wrong, old or over."""
    number, _, _ = str(text or "").partition(".")
    if not number.isdecimal() or len(number) > 9:
        return None
    link = Link.objects.select_related("round", "person").filter(pk=int(number)).first()
    if link is None or not hmac.compare_digest(secret_of(link).encode(), str(text).encode("utf-8", "replace")):
        return None
    return link if is_usable(link) else None


def replace(link):
    """Every link and open visit of before stops working."""
    Link.objects.filter(pk=link.pk).update(serial=F("serial") + 1, mailed_at=None, result_mailed_at=None, mail_error="", opened_at=None)
    link.refresh_from_db()
    return link


def end_all(person, other_email=False):
    """After a changed email, or when somebody leaves: new links have to be sent. Whoever reads the old
    mailbox may know the password, so a changed email ends that too."""
    Link.objects.filter(person=person).update(serial=F("serial") + 1, mailed_at=None, result_mailed_at=None)
    if other_email:
        Password.objects.filter(person=person).delete()
