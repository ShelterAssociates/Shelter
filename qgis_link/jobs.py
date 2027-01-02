"""The plugin's two registry jobs: the monthly count with its mail, and "get latest from the field"."""

import logging

from django.utils import timezone

from avni.jobs import manual_sync
from master.models import City, Slum
from notification.services import reporting, routine
from qgis_link import gaps, mail, usage
from qgis_link.models import HouseCount

logger = logging.getLogger(__name__)
LOGGERS = [__name__, "qgis_link.mail"]
COUNTS = ("houses", "households", "surveyed_not_on_map", "on_map_not_surveyed")


def count_city(city, month):
    """Store this month's counts for every slum of the city. Returns how many slums."""
    found = gaps.city_gaps(city)
    slum_ids = list(Slum.objects.filter(**{usage.SLUM_CITY: city.pk}).order_by().values_list("pk", flat=True))
    for slum_id in slum_ids:
        counts = found.get(slum_id, {})
        HouseCount.objects.update_or_create(slum_id=slum_id, month=month, defaults={key: counts.get(key, 0) for key in COUNTS})
    return len(slum_ids)


def count_all(month):
    slums = 0
    for city in City.objects.select_related("name").defer("shape").order_by("name__city_name"):
        name = city.name.city_name
        with reporting.record(city=name, city_id=city.pk, key=name):
            try:
                slums += count_city(city, month)
            except Exception as exc:  # noqa: BLE001 - one city must not stop the others
                logger.exception("House counts of %s not stored", name)
                reporting.fail(exc)
    reporting.note(slums=slums)


def house_gaps_monthly(recorder, params=None):
    """First of the month: count, mail, clear old usage lines. {"test_to": address} mails only that address and clears nothing."""
    test_to = (params or {}).get("test_to")
    now = timezone.now()
    month = usage.local_day(now).replace(day=1)
    recorder.set_window(month.strftime("%B %Y"))
    with recorder.step("count", loggers=LOGGERS) as step:
        if not step.disabled:
            count_all(month)
    with recorder.step("mail", loggers=LOGGERS) as step:
        if not step.disabled and routine.may_send("houses not on the map, monthly", test_to):
            mail.send_house_gaps(month, test_to=test_to)
    with recorder.step("clear_old", loggers=LOGGERS) as step:
        if not step.disabled and not test_to:
            reporting.note(cleared=usage.clear_old(now))


def latest(recorder, params=None):
    """The two existing household syncs, for the locations and days in params. Nothing else reads AVNI."""
    manual_sync.rhs_sync(recorder, params)
    manual_sync.household_encounter_sync(recorder, params)
