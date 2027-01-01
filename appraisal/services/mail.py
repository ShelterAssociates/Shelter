"""The appraisal's mails: the personal link (the first time with the password), a reminder, and "your result is ready".

Each goes to one person's personal email in their language. Nothing here runs by itself: the office presses Send.
With DEBUG on, every mail goes to the development address instead, as everywhere on this site.
Addresses, links and passwords are never written to the log, nor to a job's record.
"""

import logging
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Exists, F, OuterRef, Q
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from appraisal import constants as c
from appraisal.models import Feedback, Form, Link, Person, Review, Round
from appraisal.services import links, passwords
from appraisal.services.audit import note
from appraisal.words import WORDS, day_words, words_for
from notification.services import contacts

logger = logging.getLogger(__name__)

LINK, REMINDER, RESULT = "link", "reminder", "result"
# Whether a mail carries a password: for people who were never sent one, a new one for everybody, or never.
MISSING, NEW, NO = "missing", "new", "no"
PASSWORD_CHOICES = ((MISSING, "Yes, for everybody who was not sent one yet"), (NEW, "Yes, a new password for everybody"), (NO, "No, only the link"))
JOB_KEY = "appraisal_mails"
REMIND_AGAIN_HOURS = 12


def receivers(person):
    """The person; on a development machine only the development address, so a test never reaches staff."""
    if not settings.DEBUG:
        return [person.personal_email]
    found, _, _ = contacts.recipients_for("dev_redirect")
    if not found:
        raise RuntimeError("DEBUG is on and there is no development address (purpose dev_redirect)")
    return found


def deliver(person, subject, context):
    words = WORDS[person.language]
    context = dict(context, hello=words["hello"].format(name=person.name), language=person.language)
    html = render_to_string("appraisal/email/message.html", context)
    text = render_to_string("appraisal/email/message.txt", context)
    message = EmailMultiAlternatives(("[DEV] " if settings.DEBUG else "") + subject, text, settings.DEFAULT_FROM_EMAIL,
                                     receivers(person))
    message.attach_alternative(html, "text/html")
    message.send(fail_silently=False)


def open_feedback(round):
    """360 feedback still to give: the same rows as access.my_feedback, for everybody."""
    if not round.takes_feedback:
        return Feedback.objects.none()
    left = Form.objects.filter(round=round, state=c.OUT, round__together=False).values("person_id")
    checked = Review.objects.filter(form=OuterRef("form"), person=OuterRef("person"))
    return Feedback.objects.filter(form__round=round, state=c.OPEN).exclude(form__state=c.OUT).exclude(person__in=left).filter(~Exists(checked))


def task_counts(round, person):
    """(own form still to send?, forms of others waiting for this person's marks, colleagues waiting for their feedback)."""
    rows = Review.objects.filter(form__round=round, person=person, state=c.OPEN).exclude(form__state=c.OUT)
    steps = list(rows.values_list("step", flat=True))
    return c.PERSON_STEP in steps, sum(1 for step in steps if step != c.PERSON_STEP), open_feedback(round).filter(person=person).count()


def text_of(kind, round, person):
    """(subject, paragraphs, button words) in the person's language."""
    words = words_for(person.language, round.together)
    own, others, colleagues = task_counts(round, person)
    todo = []
    if own:
        todo.append(words["mail_own"].format(day=day_words(round.answers_due, person.language)))
    if others:
        todo.append(words["mail_others"].format(count=others, day=day_words(round.checks_due, person.language)))
    if colleagues:
        todo.append(words["mail_feedback"].format(count=colleagues, day=day_words(round.answers_due, person.language)))
    if kind == RESULT:
        return words["mail_result_subject"].format(round=round.name), [words["mail_result"].format(round=round.name)], words["mail_result_button"]
    subject = words["mail_reminder_subject" if kind == REMINDER else "mail_link_subject"].format(round=round.name)
    start = words["mail_reminder" if kind == REMINDER else "mail_link"].format(round=round.name)
    return subject, [start] + todo, words["mail_button"]


def needs_password(person, choice, since=None):
    """since: a job that runs again makes no second password for somebody it already did."""
    row = passwords.kept(person)
    if choice == NEW:
        return not (row and since and row.set_at >= since)
    return choice == MISSING and row is None


def send_to(kind, round, person, who, password=""):
    """Sends one mail with the person's link and notes when. Returns "" or why it could not go.

    password: the words to set and mail along; they are stored as a hash only."""
    if not person.personal_email:
        return "no personal email"
    link = links.for_person(round, person)
    if not links.is_usable(link):
        return "the link is over"
    subject, paragraphs, button = text_of(kind, round, person)
    words = WORDS[person.language]
    if password:
        passwords.check(password)
    try:
        deliver(person, subject, {"paragraphs": paragraphs + ([] if password else [words["mail_password_known"]]), "button": button,
                                  "address": links.address(link), "password": password, "password_label": words["mail_password"],
                                  "small": [words["mail_private_password" if password else "mail_private"]]})
    except Exception as error:  # noqa: BLE001 - one bad address must not stop the others; the kind of error is shown
        logger.error("Appraisal mail %s for person %s failed: %s", kind, person.pk, type(error).__name__)
        Link.objects.filter(pk=link.pk).update(mail_error="Not sent ({})".format(type(error).__name__))
        return "not sent ({})".format(type(error).__name__)
    if password:
        # Only now, so a mail that could not go leaves the password of before working.
        passwords.save(person, password, who, mailed_at=timezone.now())
        note(who, "password set and mailed", round=round, person=person)
    now = timezone.now()
    Link.objects.filter(pk=link.pk).update(mail_error="")
    if kind != REMINDER or link.mailed_at is None:
        # A reminder changes no day on the office's page: it would show who has not written about the one who looks.
        Link.objects.filter(pk=link.pk).update(**{"result_mailed_at" if kind == RESULT else "mailed_at": now})
    if kind == REMINDER:
        for review in Review.objects.filter(form__round=round, person=person, state=c.OPEN):
            review.reminded_at, review.reminders = now, review.reminders + 1
            review.save(update_fields=["reminded_at", "reminders"])
        open_feedback(round).filter(person=person).update(reminded_at=now, reminders=F("reminders") + 1)
    return ""


def whatsapp(link):
    """An address that opens WhatsApp with the message written; the office presses send there."""
    words = WORDS[link.person.language]
    text = words["whatsapp" if link.person.personal_email else "whatsapp_no_mail"].format(name=link.person.name, round=link.round.name, address=links.address(link))
    return "https://wa.me/{}?text={}".format(link.person.mobile, quote(text))


def people_for(kind, round):
    """Who a button mails: everybody in the round, only those with something to do, or only those with a
    result."""
    reviews = Review.objects.filter(form__round=round).exclude(form__state=c.OUT)
    if kind == REMINDER:
        reviews = reviews.filter(state=c.OPEN)
    elif kind == RESULT:
        # Compared here, because the column holds JSON text.
        forms = [form.pk for form in round.forms.all() if form.percent is not None or form.feedback_result.get("groups")]
        reviews = reviews.filter(step=c.PERSON_STEP, form__in=forms)
    wanted = Q(id__in=reviews.values("person_id"))
    if kind != RESULT:
        wanted |= Q(id__in=open_feedback(round).values("person_id"))
    return Person.objects.filter(wanted, is_active=True)


def queue(user, kind, round, choice=MISSING):
    """One job for the queue runner, so a page never waits for a hundred mails. Who gets one is worked out when it runs: a
    list kept with the job would say who still has to evaluate."""
    from notification.services import queue as jobs

    return jobs.enqueue(JOB_KEY, {"round": round.pk, "kind": kind, "password": choice,
                                  "who": user.get_username(), "asked_at": timezone.now().isoformat()}, user)


def have_it(kind, round):
    """Ids of the people already mailed: pressing Send twice, or a job that runs again, sends nobody the same mail twice."""
    if kind == REMINDER:
        since = timezone.now() - timedelta(hours=REMIND_AGAIN_HOURS)
        reviews = Review.objects.filter(form__round=round, state=c.OPEN, reminded_at__gt=since)
        return {person for rows in (reviews, open_feedback(round).filter(reminded_at__gt=since)) for person in rows.values_list("person_id", flat=True)}
    rows = Link.objects.filter(**{"round": round, "result_mailed_at__isnull" if kind == RESULT else "mailed_at__isnull": False})
    return set(rows.values_list("person_id", flat=True))


def run(recorder, params):
    """The job: one mail at a time."""
    round = Round.objects.get(pk=params["round"])
    kind, choice, since = params["kind"], params.get("password", MISSING), parse_datetime(params["asked_at"])
    done = have_it(kind, round)
    with recorder.step("mails") as step:
        for number, person in enumerate(people_for(kind, round).exclude(personal_email="").order_by("pk"), 1):
            new = needs_password(person, choice, since)
            if person.pk in done and not new:
                step.skip(reason="already sent")
                continue
            with step.record(key="mail {}".format(number)) as record:
                problem = send_to(kind, round, person, params["who"], passwords.make() if new else "")
                if problem:
                    record.mark_failed(problem)
