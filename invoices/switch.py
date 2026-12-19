"""Which screen bills are entered in: the city's own stage when it has one, else the bill entry switch."""

from django.db import DatabaseError, transaction

from invoices.models import BOTH, NEW_ONLY, OFF, TRIAL, BillEntrySwitch, CitySetting

BANNERS = {
    OFF: "New page off for {city}: enter bills in the old screen.",
    TRIAL: "Trial: the old screen is the real one for {city}. Bills entered here are saved as trial.",
    NEW_ONLY: "New only: the old screen is read-only for {city}.",
}


def safely(read, fallback):
    """The read, or the fallback while the invoices tables are not migrated yet (the old screen keeps working)."""
    try:
        with transaction.atomic():
            return read()
    except DatabaseError:
        return fallback


def mode_for(city):
    own = safely(lambda: CitySetting.objects.filter(city=city).values_list("stage", flat=True).first(), None)
    return own if own is not None else safely(BillEntrySwitch.current, TRIAL)


def modes_by_city():
    """{city id: mode} for every city with its own stage, and the switch's mode for the rest."""
    return (safely(lambda: dict(CitySetting.objects.exclude(stage=None).values_list("city_id", "stage")), {}),
            safely(BillEntrySwitch.current, TRIAL))


def any_city_in(wanted):
    own, default = modes_by_city()
    return default in wanted or any(mode in wanted for mode in own.values())


def banner(city):
    text = BANNERS.get(mode_for(city)) if city is not None else None
    return text.format(city=city) if text else ""


def can_make_real(mode):
    return mode in (BOTH, NEW_ONLY)


CLOSED_NOTE = "Bills of {} are entered on the new invoices page. This old bill can be looked up but not changed."


def closed_city_ids():
    """Cities whose old admin invoice screen is read-only (New only)."""
    from master.models import City

    own, default = modes_by_city()
    if default == NEW_ONLY:
        return set(City.objects.exclude(pk__in=[pk for pk, mode in own.items() if mode != NEW_ONLY]).values_list("pk", flat=True))
    return {pk for pk, mode in own.items() if mode == NEW_ONLY}


def old_screen_closed(city_id):
    return city_id in closed_city_ids()


def every_city_closed():
    own, default = modes_by_city()
    return default == NEW_ONLY and all(mode == NEW_ONLY for mode in own.values())
