"""Registry job donor_cards: fills the donor cards' numbers from the synced records, after the nightly AVNI sync.

It does nothing while settings.DONOR_CARD_AUTOFILL is False.
"""

import logging

from django.utils import timezone

from notification.services import reporting
from reports.models import SponsorProjectReportDetails
from reports.services import autofill, donor_figures

logger = logging.getLogger(__name__)
LOGGERS = [__name__]


def fill(recorder, params=None):
    with recorder.step("fill_cards", loggers=LOGGERS) as step:
        if step.disabled:
            return
        if not donor_figures.enabled():
            reporting.note(switched_off="DONOR_CARD_AUTOFILL is False")
            return
        today = timezone.localdate()
        projects = [project for project in SponsorProjectReportDetails.objects.select_related(
            "sponsor_project__sponsor").order_by("id") if autofill.months_to_fill(project, today)]
        step.expect(len(projects))
        owners, slums = autofill.Owners(), {}
        for project in projects:
            with reporting.record(key=str(project.id)):
                try:
                    autofill.fill_project(project, today, owners, slums)
                except Exception as error:  # noqa: BLE001 - one project must not stop the others
                    logger.exception("Donor cards of project %s not filled", project.id)
                    reporting.fail(error)
