"""Where a login lands: a sponsor always on their own sponsor page, and nobody else on a sponsor page they cannot use."""

from urllib.parse import urlsplit

from django.urls import Resolver404, resolve, reverse

from sponsor.models import ProjectDocuments, ProjectImages, Sponsor, SponsorProjectDetailsSubFields

SPONSOR_GROUP = "sponsor"
STAFF_FILES = ("sponsor_project_file", "sponsor_ff_report_zip")


def in_sponsor_group(user):
    return user.groups.filter(name=SPONSOR_GROUP).exists()


def is_sponsor(user):
    """In the sponsor group, or a non-staff account linked to a Sponsor record. Superusers are never sponsors."""
    if not user.is_authenticated or user.is_superuser:
        return False
    return in_sponsor_group(user) or (not user.is_staff and Sponsor.objects.filter(user=user).exists())


def has_sponsor_page(user):
    """In the sponsor group or linked to a Sponsor record, staff included. Anyone else has nothing to see on /sponsor/."""
    return in_sponsor_group(user) or Sponsor.objects.filter(user=user).exists()


def _own_file(user, requested):
    """The address of the sponsor's own document, image or factsheet ZIP that `requested` points to, or None."""
    try:
        match = resolve(urlsplit(requested).path.strip())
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


def _closed_to(user, requested):
    """`requested` is a sponsor page or file that this account, not a sponsor's, cannot use. Staff may open the files."""
    path = urlsplit(requested).path
    if not path.startswith(reverse("sponsors")) or has_sponsor_page(user):
        return False
    try:
        return not (user.is_staff and resolve(path).url_name in STAFF_FILES)
    except Resolver404:
        return True


def login_landing(user, requested=""):
    """The address the login must go to instead of the usual one, or None when the usual one stands."""
    if is_sponsor(user):
        return sponsor_landing(user, requested)
    if _closed_to(user, requested):
        return reverse("slummap")
    return None
