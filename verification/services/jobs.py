"""Registry jobs verification_daily (Monday to Friday: the checkers' lists and the city teams' corrections) and
verification_weekly (Mondays: the overview). params {"test_to": address} sends to that address only."""

import logging
from datetime import timedelta

from django.db import transaction

from notification.models import JobStep
from notification.services import reporting, routine
from verification.services import mail

logger = logging.getLogger(__name__)
LOGGERS = [__name__]


def last_run(current_run, until, step_name):
    """Start of the last scheduled run whose mails of this step all went, or 24 hours back. A run that failed to send, or
    was held back by the switch, does not count, so what was new then is still new now."""
    done = JobStep.objects.filter(
        name=step_name, status="success", run__job_key=current_run.job_key, run__trigger__in=("cron", "chained")
    ).exclude(run=current_run).select_related("run").order_by("-run__started_on")
    for step in done[:60]:
        if "emails" not in (step.extras or {}):
            return step.run.started_on
    return until - timedelta(hours=24)


def send_each(step, mails, send, test_to):
    step.expect(len(mails))
    for to, cc, context in mails:
        with reporting.record(key=", ".join(to)):
            try:
                send(to, cc, context, test_to)
            except Exception as exc:  # noqa: BLE001 - one failed email must not stop the others
                logger.exception("Verification email to %s not sent", to)
                reporting.fail(exc)


def daily(recorder, params=None):
    test_to = (params or {}).get("test_to")
    since = last_run(recorder.model, recorder.model.started_on, "new_to_check")
    with recorder.step("new_to_check", loggers=LOGGERS) as step:
        if not step.disabled and not routine.may_send("data verification lists to check", test_to):
            close_checks()
        elif not step.disabled:
            send_each(step, mail.daily_mails(since, test_to), mail.send_daily, test_to)
    team_corrections(recorder, test_to)


def close_checks():
    """Priority checks that were decided are closed here when no email does it."""
    try:
        with transaction.atomic():
            from invoices import requests

            requests.close_checks()
    except Exception:  # noqa: BLE001 - as in mail.accounts_section: the invoices tables may not exist yet
        logger.exception("Priority checks of Accounts not closed")


def team_corrections(recorder, test_to=None):
    """Each city team's list: sent back since the last email, still to correct from before, and missing papers."""
    with recorder.step("team_corrections", loggers=LOGGERS) as step:
        if not step.disabled and routine.may_send("corrections for the city teams", test_to):
            for city_id, city_name in sorted(mail.city_names().items(), key=lambda pair: pair[1]):
                with reporting.record(city=city_name, key=city_name):
                    try:
                        mail.send_team(city_id, city_name, test_to)
                    except Exception as exc:  # noqa: BLE001 - one city must not stop the others
                        logger.exception("Verification reminder for %s not sent", city_name)
                        reporting.fail(exc)


def weekly(recorder, params=None):
    test_to = (params or {}).get("test_to")
    with recorder.step("checker_status", loggers=LOGGERS) as step:
        if not step.disabled and routine.may_send("data verification weekly overview", test_to):
            send_each(step, mail.status_mails(test_to), mail.send_status, test_to)
