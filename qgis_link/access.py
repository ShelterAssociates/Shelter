"""Who may do what: the plugin's people, their cities and the control page's three permissions."""

from django.conf import settings

from master.models import Slum
from photos.views import permitted_cities
from qgis_link.answers import Refused


def is_shared(user):
    return user.get_username().strip().lower() in [name.lower() for name in settings.QGIS_SHARED_LOGINS]


def profile_for(user):
    """The person's sharing profile, or None. A shared login never has one, whatever the tables say."""
    if user is None or not user.is_active or is_shared(user):
        return None
    return user.qgis_profiles.order_by("id").first()


def may_see_households(user):
    """The same permission the website asks for on the mastersheet."""
    return user.has_perm("mastersheet.can_view_mastersheet")


def cities_for(user):
    return permitted_cities(user)


def city_for(user, city_id):
    """The City, or Refused 403: a city that does not exist gives the same answer as someone else's."""
    city = cities_for(user).filter(pk=city_id).first()
    if city is None:
        raise Refused(403, "not_allowed")
    return city


def slum_for(user, slum_id):
    """The Slum, or Refused. A slum with no ward belongs to no city and is not found."""
    slum = (
        Slum.objects.select_related("electoral_ward__administrative_ward__city__name")
        .filter(pk=slum_id, electoral_ward__administrative_ward__city__isnull=False)
        .first()
    )
    if slum is None:
        raise Refused(404, "not_found")
    city_for(user, slum.electoral_ward.administrative_ward.city_id)
    return slum


def can_manage(user):
    return user.is_active and user.has_perm("qgis_link.can_manage_qgis")


def can_review(user):
    return user.is_active and user.has_perm("qgis_link.can_review_qgis_data")


def can_see_usage(user):
    return can_manage(user) or (user.is_active and user.has_perm("qgis_link.can_view_qgis_usage"))
