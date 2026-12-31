"""One line in the usage log for each act. Lines hold no survey answer and nothing about a household."""

import logging

from django.utils import timezone

from qgis_link.models import Activity

logger = logging.getLogger(__name__)

KINDS = (
    ("sign_in", "Signed in"),
    ("sign_out", "Signed out"),
    ("refused", "Sign-in refused"),
    ("laptop", "Laptop"),
    ("download", "Downloaded"),
    ("check", "Checked for updates"),
    ("latest", "Get latest from the field"),
    ("report", "Problem report"),
    ("change", "Change request"),
    ("change_try", "Change not taken"),
    ("access", "Change switch"),
    ("sharing", "Sharing changed"),
    ("release", "Plugin release"),
    ("open_slum", "Slum open in a project"),
    ("tool", "Plugin tool used"),
)
TITLES = dict(KINDS)
UNKNOWN_NAME = "unknown name"


def city_of(slum):
    ward = getattr(slum, "electoral_ward", None)
    return ward.administrative_ward.city if ward and ward.administrative_ward else None


def note(kind, user, laptop=None, slum=None, city=None, detail=None, happened_on=None, source="server"):
    """Write one line. `user` None means a refused try with a name no account has."""
    if kind not in TITLES:
        raise ValueError("Unknown usage kind: {}".format(kind))
    now = timezone.now()
    return Activity.objects.create(
        user=user, username=user.get_username() if user else UNKNOWN_NAME,
        laptop_name=laptop.name if laptop else "", kind=kind, slum=slum,
        city=city or (city_of(slum) if slum else None), detail=detail or {},
        happened_on=happened_on or now, received_on=now, source=source,
    )
