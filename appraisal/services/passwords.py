"""The password behind a personal link. The link alone opens nothing.

- The office sets it: made here or typed by hand, and mailed to the person. Only its hash is stored, so the words of a
  password exist while the mail is written and never again. A lost one is replaced, not looked up.
- It opens the person's own appraisal forms and nothing else. The login of the site is a different password: this one
  never changes it, is never compared with it and never gives its rights.
- Five wrong tries stop that person for 15 minutes. They are counted in the row itself, so no cache can lose them.
"""

import secrets

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.db.models import F
from django.utils import timezone

from appraisal.models import Password

LONGEST = 128
TRIES = 5
STOP = timezone.timedelta(minutes=15)
# No letters or digits that look alike on a phone: no 0 o, 1 l i, 5 s, 2 z, 8 b.
SIGNS = "acdefghjkmnpqrtuvwxy34679"


def make():
    """Like "khr4-mw7p": short enough to type on a phone; guessing stops after five tries."""
    text = "".join(secrets.choice(SIGNS) for _ in range(8))
    return "{}-{}".format(text[:4], text[4:])


def kept(person):
    return Password.objects.filter(person=person).first()


def check(text):
    """Raises ValidationError for a weak password, by the same rules as the site's own."""
    validate_password(text)


def save(person, text, who, mailed_at=None):
    """Keeps the hash. Every open visit made with the password before ends."""
    check(text)
    row = kept(person) or Password(person=person, serial=0)
    row.hash, row.serial, row.set_at, row.set_by, row.mailed_at = make_password(text), row.serial + 1, timezone.now(), who, mailed_at
    row.wrong_tries, row.tried_at = 0, None
    row.save()
    return row


def forget_those_of(names, people):
    """Ends the passwords of these people that one of `names` set: they could still know them."""
    return Password.objects.filter(person__in=people, set_by__in=names).delete()[0]


def stamp(person):
    row = kept(person)
    return row.serial if row else 0


def is_stopped(person):
    row = kept(person)
    return bool(row and row.wrong_tries >= TRIES and timezone.now() < row.tried_at + STOP)


def is_right(person, text):
    """Counts the try before it compares, so tries at the same moment all count. Ask is_stopped first."""
    row, text, now = kept(person), str(text or "").strip(), timezone.now()
    if row is None:
        return False
    rows = Password.objects.filter(pk=row.pk)
    if row.tried_at is None or now >= row.tried_at + STOP:
        rows.update(wrong_tries=1, tried_at=now)
    else:
        rows.update(wrong_tries=F("wrong_tries") + 1, tried_at=now)
    good = 0 < len(text) <= LONGEST and check_password(text, row.hash)
    if good:
        rows.update(wrong_tries=0, tried_at=None)
    return good
