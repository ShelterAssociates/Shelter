"""Where a sponsor lands after signing in: always their own sponsor page, whatever page the login started from."""

from urllib.parse import urlsplit

from django.urls import Resolver404, resolve, reverse

from sponsor.models import ProjectDocuments, ProjectImages, Sponsor, SponsorProjectDetailsSubFields

SPONSOR_GROUP = "sponsor"


def in_sponsor_group(user):
    return user.groups.filter(name=SPONSOR_GROUP).exists()


def is_sponsor(user):
    """In the sponsor group, or a non-staff account linked to a Sponsor record. Superusers are never sponsors."""
    if not user.is_authenticated or user.is_superuser:
        return False
    return in_sponsor_group(user) or (not user.is_staff and Sponsor.objects.filter(user=user).exists())


def _own_file(user, requested):
    """The address of the sponsor's own document, image or factsheet ZIP that `requested` points to, or None."""
    try:
        match = resolve(urlsplit(requested).path)
    except Resolver404:
        return None
    if match.url_name == "sponsor_project_file":
        model = {"document": ProjectDocuments, "image": ProjectImages}[match.kwargs["kind"]]
        own = model.objects.filter(sponsor_project__sponsor__user=user)
    elif match.url_name == "sponsor_ff_report_zip":
        own = SponsorProjectDetailsSubFields.objects.filter(sponsor_project_details__sponsor__user=user)
    else:
        return None
    # An id longer than the column holds is a database error in the query, and slow or refused by int().
    if len(match.kwargs["pk"]) > 9 or not own.filter(pk=match.kwargs["pk"]).exists():
        return None
    return reverse(match.view_name, kwargs=match.kwargs)


def sponsor_landing(user, requested=""):
    """`requested` is the login's ?next=, already checked to be on this site. Only the sponsor's own files are kept."""
    return (requested and _own_file(user, requested)) or reverse("sponsors")
