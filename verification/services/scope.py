"""Where and from when items are checked."""

from verification.models import CitySetting


def settings_by_city():
    """{city id: CitySetting} for the cities switched on."""
    return {row.city_id: row for row in CitySetting.objects.filter(is_on=True)}


def setting_for(city_id):
    return CitySetting.objects.filter(city_id=city_id, is_on=True).first()


def in_scope(day, start):
    """A challan or agreement dated on or after the city's start day."""
    return day is not None and start is not None and day >= start
