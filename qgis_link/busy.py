"""One household build at a time on the whole server: a worker is stopped at 1,200 MB. The comparison of a whole city has a
place of its own, so the two together hold at most two of the four workers."""

from contextlib import contextmanager

from django.db import OperationalError, transaction

from qgis_link.answers import Refused
from qgis_link.models import BuildLock

RETRY_AFTER = 3
HOUSEHOLDS, CITY_GAPS = 1, 2


class Busy(Refused):
    def __init__(self):
        super().__init__(429, "busy", retry_after=RETRY_AFTER)


@contextmanager
def building(place=HOUSEHOLDS):
    """Hold the one build place of this kind, or raise Busy at once."""
    BuildLock.objects.get_or_create(pk=place)
    with transaction.atomic():
        try:
            BuildLock.objects.select_for_update(nowait=True).get(pk=place)
        except OperationalError:
            raise Busy() from None
        yield
