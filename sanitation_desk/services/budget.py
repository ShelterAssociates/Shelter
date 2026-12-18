"""The desk's own ceiling on AVNI calls.

AvniClient throttles per process, and production runs several web workers plus
the queue runner, so nothing there enforces a ceiling across them. The desk
counts its calls in one database row per minute, shared by every process, and
refuses a call once the minute's budget is spent.
"""

import time

from django.conf import settings
from django.db import IntegrityError, transaction
from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from sanitation_desk.models import CallMinute


sleep = time.sleep     # replaced in tests


class Busy(Exception):
    """The minute's AVNI calls are used up; try again shortly."""

    def __init__(self):
        super().__init__("AVNI is busy: the desk has used its calls for this minute. Try again in a minute.")


def cap():
    return int(getattr(settings, "SANITATION_DESK_CALLS_PER_MINUTE", 100))


def this_minute(now=None):
    return (now or timezone.now()).replace(second=0, microsecond=0)


def row(minute):
    try:
        with transaction.atomic():
            return CallMinute.objects.get_or_create(minute=minute)[0]
    except IntegrityError:
        return CallMinute.objects.get(minute=minute)


def spend(count=1, now=None):
    """Take `count` calls from the budget of the last sixty seconds. False, and nothing taken, when they do not fit.

    Counted per calendar minute, with the previous minute weighed by how much of it is still inside the last sixty
    seconds, so two minutes back to back never let through twice the cap.
    """
    now = now or timezone.now()
    minute = this_minute(now)
    row(minute)
    previous = CallMinute.objects.filter(minute=minute - timedelta(minutes=1)).values_list("count", flat=True).first() or 0
    carried = int(previous * (60 - now.second - now.microsecond / 1e6) / 60 + 0.999)
    taken = CallMinute.objects.filter(minute=minute, count__lte=cap() - count - carried).update(count=F("count") + count)
    return bool(taken)


def left(now=None):
    used = CallMinute.objects.filter(minute=this_minute(now)).values_list("count", flat=True).first() or 0
    return max(cap() - used, 0)


def wait_for(count):
    """Take `count` calls, waiting once for the next minute when this one is spent. False when they still do not fit."""
    if spend(count):
        return True
    if count > cap():
        return False
    sleep(61 - timezone.now().second)
    return spend(count)


class Api(object):
    """An AvniClient (or a fake one) whose every call is taken from the budget first.

    A call waits for the next minute rather than fail. `reserve(n)` takes n calls
    up front, so a write is never sent unless its read-back is covered too.
    """

    def __init__(self, inner):
        self.inner = inner
        self.prepaid = 0

    def charge(self):
        if self.prepaid > 0:
            self.prepaid -= 1
        elif not wait_for(1):
            raise Busy()

    def reserve(self, count):
        if not wait_for(count):
            raise Busy()
        self.prepaid += count

    def get_json(self, path, timeout=None):
        self.charge()
        return self.inner.get_json(path, timeout=timeout)

    def iter_pages(self, path, timeout=None):
        first = self.get_json(path, timeout=timeout)
        yield first.get("content", [])
        for number in range(1, first.get("totalPages", 0)):
            yield self.get_json("{}&page={}".format(path, number), timeout=timeout).get("content", [])

    def patch(self, path, body, timeout=None):
        self.charge()
        return self.inner.patch(path, body, timeout=timeout)

    def put(self, path, body, timeout=None):
        self.charge()
        return self.inner.put(path, body, timeout=timeout)
