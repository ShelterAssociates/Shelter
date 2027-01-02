"""Registry jobs: invoices_daily (Monday to Friday: Accounts' answered requests; drafts untouched for 7 days released),
invoices_weekly (Mondays: the data team's list of checks holding bills), invoices_shifted (10 AM: material shifted after it was billed), invoices_copy (stages 1-2: old bills copied in).
params {"test_to": address} sends to that address only."""

import datetime
import logging

from django.db import transaction
from django.utils import timezone

from invoices import bills, mail
from invoices.models import Invoice
from notification.services import reporting, routine
from verification.services.jobs import last_run, send_each

logger = logging.getLogger(__name__)
LOGGERS = [__name__]
DRAFT_DAYS = 7


def touched_before(pk, cutoff):
    """Locks the bill: true while it is still a draft nobody saved since the cutoff."""
    return Invoice.objects.select_for_update().filter(pk=pk, status="draft", is_practice=False, modified_on__lt=cutoff).exists()


def release_drafts(now):
    """Drafts nobody touched for 7 days hold houses other bills may need: discard them (logged, by the system).
    Trial drafts hold no houses and are kept until made real or deleted."""
    cutoff, released = now - datetime.timedelta(days=DRAFT_DAYS), []
    for pk in list(Invoice.objects.filter(status="draft", is_practice=False, modified_on__lt=cutoff).values_list("pk", flat=True)):
        try:
            with transaction.atomic():
                if not touched_before(pk, cutoff):
                    continue
                bills.discard_draft(Invoice.objects.get(pk=pk), None)
            released.append(pk)
        except bills.Refused:
            logger.warning("Draft %s not released: it changed meanwhile", pk)
    return released


def copy_problems_changed(problems, store=None):
    """True when the copy's failures and conflicts differ from the last run's, so the alert goes out once per change."""
    from django.core.cache import caches

    store = caches["mastersheet"] if store is None else store
    signature = "|".join(sorted(str(problem) for problem in problems))
    changed = store.get("invoices-copy-problems") != signature
    if isinstance(store, dict):
        store["invoices-copy-problems"] = signature
    else:
        store.set("invoices-copy-problems", signature, None)
    return changed and bool(problems)


def daily(recorder, params=None):
    test_to = (params or {}).get("test_to")
    since = last_run(recorder.model, recorder.model.started_on, "accounts_answers")
    with recorder.step("accounts_answers", loggers=LOGGERS) as step:
        if not step.disabled and routine.may_send("answers to Accounts", test_to):
            mails = mail.accounts_mails(since, datetime.date.today(), test_to)
            send_each(step, mails, mail.send_accounts, test_to)
    with recorder.step("release_drafts", loggers=LOGGERS) as step:
        if not step.disabled and not test_to:
            reporting.note(released=len(release_drafts(timezone.now())))


def weekly(recorder, params=None):
    test_to = (params or {}).get("test_to")
    with recorder.step("data_pending", loggers=LOGGERS) as step:
        if not step.disabled and routine.may_send("bills waiting for checks", test_to):
            mails = mail.weekly_mails(datetime.date.today(), test_to)
            step.expect(len(mails))
            for to, cc, context, attachments in mails:
                with reporting.record(key=", ".join(to) or "test"):
                    mail.send_weekly(to, cc, context, attachments, test_to)


def shifted(recorder, params=None):
    """10 AM: bills whose house number changed, or waits, because material was shifted."""
    test_to = (params or {}).get("test_to")
    with recorder.step("shifted_mail", loggers=LOGGERS) as step:
        if not step.disabled and routine.may_send("shifted houses on bills", test_to):
            send_each(step, mail.shifted_mails(test_to), mail.send_shifted, test_to)


def copy(recorder, params=None):
    from django.contrib.auth.models import User

    from invoices import copying, switch

    problem = None
    try:
        with recorder.step("copy_old_invoices", loggers=LOGGERS) as step:
            if not step.disabled and not switch.any_city_in((1, 2)):
                reporting.note(skipped="no city in practice or both-live stage")
            elif not step.disabled:
                admin = User.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
                if admin is None:
                    raise RuntimeError("No active superuser to record the copied bills under")
                report = copying.copy_all(admin, apply=True, today=datetime.date.today())
                reporting.note(copied=len(report.copied), updated=len(report.updated), conflicts=len(report.conflicts),
                               failed=len(report.failed), no_challan=len(report.no_challan),
                               deleted_in_old=len(report.deleted_in_old))
                for line in copying.summary_lines(report):
                    logger.info(line)
                problems = [("failed", item) for item in report.failed] + [("conflict", item) for item in report.conflicts] + [
                    ("deleted", item) for item in report.deleted_in_old]
                if copy_problems_changed(problems):
                    raise RuntimeError("Copy of old bills: {} not copied, {} changed in both screens, {} deleted in the old "
                                       "screen (still held here)".format(len(report.failed), len(report.conflicts),
                                                                         len(report.deleted_in_old)))
    except Exception as exc:
        problem = exc
    with recorder.step("link_counts", loggers=LOGGERS) as step:
        if not step.disabled:
            from invoices import setup

            made = setup.counts_from_avni(None, datetime.date.today())
            reporting.note(linked=len(made))
            for question, name in made:
                logger.info("AVNI count %s now gives the quantity of %s", question, name)
    if problem is not None:
        raise problem
