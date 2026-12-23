"""Finished donor cards attached to the sponsor.

Staff attach one finished version per month. Sponsors see nothing of it, not even that it exists, until
settings.SPONSOR_CARDS_VISIBLE is True.
"""

from django.conf import settings
from django.db import transaction

from reports.models import SponsorCard, SponsorProjectMonthlyReportDetails
from reports.services import donor_history


def visible():
    return settings.SPONSOR_CARDS_VISIBLE is True


def attached(monthly_report):
    """The month's attached card, or None."""
    return SponsorCard.objects.select_related("version", "sponsor").filter(monthly_report=monthly_report).first()


@transaction.atomic
def attach(version, user):
    """Attaches a finished version, in place of the one attached before. None when the project has no sponsor."""
    monthly_report = version.monthly_report
    sponsor = monthly_report.project_report.sponsor_project.sponsor
    if sponsor is None:
        return None
    SponsorProjectMonthlyReportDetails.objects.select_for_update().get(pk=monthly_report.pk)  # one attach at a time
    before = attached(monthly_report)
    if before is not None and before.version_id == version.id and before.sponsor_id == sponsor.id:
        return before
    if before is not None:
        before.delete()
    card = SponsorCard.objects.create(
        monthly_report=monthly_report, version=version, sponsor=sponsor, attached_by=user)
    donor_history.log_month(
        monthly_report, "sponsor", user, version=version.number, label="Attached to %s" % sponsor.organization_name,
        before="Version %d, %s" % (before.version.number, before.sponsor.organization_name) if before else "", after="Version %d" % version.number)
    return card


@transaction.atomic
def detach(version, user):
    """Takes this version off the sponsor's cards; False when it was not attached."""
    card = attached(version.monthly_report)
    if card is None or card.version_id != version.id:
        return False
    card.delete()
    donor_history.log_month(version.monthly_report, "sponsor", user, version=version.number,
                            label="Taken off %s" % card.sponsor.organization_name,
                            before="Version %d" % version.number)
    return True


def cards_of(sponsor):
    """A sponsor's attached cards, newest month first."""
    return SponsorCard.objects.filter(sponsor=sponsor).select_related(
        "version", "monthly_report__project_report__sponsor_project").order_by("-monthly_report__month", "-id")


def cards_for(user):
    """The cards a signed-in sponsor may see: their own, and only once cards are switched on."""
    if not visible():
        return SponsorCard.objects.none()
    return SponsorCard.objects.filter(sponsor__user=user).select_related(
        "version", "monthly_report__project_report__sponsor_project").order_by("-monthly_report__month", "-id")
