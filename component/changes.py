"""Records KML uploads, component deletes and metric changes for the 9 AM summary email (notification morning_digest)."""

from component.models import ComponentChange


def place_of(slum=None, city=None):
    """City / ward / slum names as they are now, so the record reads the same if a slum is renamed or removed."""
    if slum is not None:
        electoral = slum.electoral_ward
        administrative = electoral.administrative_ward
        return {
            "city": administrative.city.name.city_name,
            "administrative_ward": administrative.name,
            "electoral_ward": electoral.name,
            "slum": slum.name,
        }
    if city is not None:
        return {"city": city.name.city_name}
    return {}


def record(kind, user, slum=None, city=None, level="", component_name="", reason="", details=None):
    if slum is not None and city is None:
        city = slum.electoral_ward.administrative_ward.city
    return ComponentChange.objects.create(
        kind=kind,
        level=level or ("Slum" if slum is not None else "City" if city is not None else ""),
        city=city,
        slum=slum,
        place=place_of(slum, city),
        component_name=component_name or "",
        changed_by=user if getattr(user, "pk", None) else None,
        reason=reason or "",
        details=details or {},
    )
