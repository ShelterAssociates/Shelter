"""Yearly staff appraisal: who reports to whom, the questions, and each person's form with the seniors' marks.

Answers and marks are private staff data. None of these tables is registered in Django admin: every page, export and
mailed link goes through appraisal/access.py.
"""

import secrets

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone
from jsonfield import JSONField

from appraisal import constants as c
from utils.dated import Dated
from verification.models import AppendOnly


def new_key():
    """A random name for a form in a page's address, so an address tells nothing and cannot be guessed."""
    return secrets.token_urlsafe(12)


class Level(Dated):
    name = models.CharField(max_length=80, unique=True)
    rank = models.PositiveSmallIntegerField(default=1, help_text="1 is the top")

    class Meta:
        ordering = ("rank", "name")

    def __str__(self):
        return self.name


class Team(Dated):
    name = models.CharField(max_length=80, unique=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class StaffGroup(Dated):
    """Any other way to sort people (Accounts, Drivers, New this year), for questions of their own."""

    name = models.CharField(max_length=80, unique=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class Person(Dated):
    """One member of staff. The personal email and mobile are kept here and nowhere else."""

    user = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="appraisal_person")
    name = models.CharField(max_length=120)
    designation = models.CharField(max_length=120, blank=True)
    personal_email = models.EmailField(blank=True)
    mobile = models.CharField(max_length=15, blank=True, help_text="Digits with the country code, e.g. 919800000000")
    boss = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="reports")
    level = models.ForeignKey(Level, null=True, blank=True, on_delete=models.PROTECT, related_name="people")
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.PROTECT, related_name="people")
    language = models.CharField(max_length=2, choices=c.LANGUAGES, default=c.ENGLISH)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name", "id")
        constraints = [models.UniqueConstraint(fields=["personal_email"], condition=~models.Q(personal_email=""),
                                               name="ap_person_one_email")]

    def __str__(self):
        return self.name

    def group_names(self):
        return [row.group.name for row in self.memberships.all()]


class Membership(models.Model):
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="memberships")
    group = models.ForeignKey(StaffGroup, on_delete=models.PROTECT, related_name="memberships")

    class Meta:
        ordering = ("group__name",)
        unique_together = (("person", "group"),)


class FieldName(models.Model):
    """The name a person fills forms under in AVNI, confirmed by the office: the only tie between papers and people."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="field_names")
    name = models.CharField(max_length=150, unique=True, help_text="Lower case, as compared")

    class Meta:
        ordering = ("name",)


class Path(Dated):
    """Who checks a form, for one person or for everybody of a group, team or level. Any number of steps; the last is final.

    The nearest path counts: the person's own, then a group's, a team's, a level's, then the round's usual way up.
    """

    person = models.OneToOneField(Person, null=True, blank=True, on_delete=models.CASCADE, related_name="path")
    group = models.OneToOneField(StaffGroup, null=True, blank=True, on_delete=models.CASCADE, related_name="path")
    team = models.OneToOneField(Team, null=True, blank=True, on_delete=models.CASCADE, related_name="path")
    level = models.OneToOneField(Level, null=True, blank=True, on_delete=models.CASCADE, related_name="path")

    class Meta:
        ordering = ("id",)

    @property
    def owner(self):
        return self.person or self.group or self.team or self.level


class PathStep(models.Model):
    path = models.ForeignKey(Path, on_delete=models.CASCADE, related_name="steps")
    order = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=10, choices=c.STEP_KINDS)
    number = models.PositiveSmallIntegerField(default=1, help_text="1 is the direct boss, 2 the boss of the boss")
    level = models.ForeignKey(Level, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey(Person, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ("order", "id")


class Part(Dated):
    """A list of questions and who gets it. A person's form is every part that is meant for them, in order."""

    name = models.CharField(max_length=120, unique=True)
    name_mr = models.CharField(max_length=160, blank=True)
    order = models.PositiveSmallIntegerField(default=1)
    replaces = models.BooleanField(default=False, help_text="Whoever gets this part gets only this part")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("order", "id")

    def __str__(self):
        return self.name


class Audience(models.Model):
    part = models.ForeignKey(Part, on_delete=models.CASCADE, related_name="audiences")
    kind = models.CharField(max_length=10, choices=c.AUDIENCES)
    level = models.ForeignKey(Level, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    group = models.ForeignKey(StaffGroup, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    person = models.ForeignKey(Person, null=True, blank=True, on_delete=models.CASCADE, related_name="+")

    class Meta:
        ordering = ("id",)

    def __str__(self):
        if self.kind == c.EVERYONE:
            return c.AUDIENCE_NAMES[c.EVERYONE]
        if self.kind == c.LEVEL_UP:
            return "{} and above".format(self.level)
        return "{}: {}".format(c.AUDIENCE_NAMES[self.kind], getattr(self, self.kind))


class Question(Dated):
    part = models.ForeignKey(Part, on_delete=models.CASCADE, related_name="questions")
    code = models.CharField(max_length=20, unique=True)
    order = models.PositiveSmallIntegerField(default=1)
    topic_en = models.CharField(max_length=160, blank=True)
    topic_mr = models.CharField(max_length=240, blank=True)
    title_en = models.CharField(max_length=240)
    title_mr = models.CharField(max_length=360, blank=True)
    text_en = models.TextField(blank=True)
    text_mr = models.TextField(blank=True)
    kind = models.CharField(max_length=10, choices=c.KINDS, default=c.SCALE)
    options = JSONField(default=list, blank=True)
    asked = models.CharField(max_length=10, choices=c.ASKED, default=c.BOTH)
    required = models.BooleanField(default=True)
    allow_na = models.BooleanField(default=False, help_text='Offers "Does not apply" or, for a senior, "Cannot say"')
    max_chars = models.PositiveSmallIntegerField(default=c.DEFAULT_TEXT_LENGTH)
    min_value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    max_value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    scored = models.BooleanField(default=True, help_text="Counts in the mark")
    max_mark = models.DecimalField(max_digits=6, decimal_places=2, default=0,
                                   help_text="Text, number and date questions: the most marks a senior can give")
    show_match = models.CharField(max_length=3, choices=c.MATCHES, default=c.MATCH_ALL)
    to_settle = models.CharField(max_length=300, blank=True, help_text="An open point; the round asks about it before it starts")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("part__order", "part_id", "order", "id")

    def __str__(self):
        return "{} {}".format(self.code, self.title_en)


class Rule(models.Model):
    """Show `question` only if the answer to `source` (an earlier question) meets the test."""

    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="rules")
    source = models.ForeignKey(Question, on_delete=models.PROTECT, related_name="used_by")
    test = models.CharField(max_length=10, choices=c.TESTS)
    value = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ("id",)


class Round(Dated):
    """One year's appraisal."""

    name = models.CharField(max_length=120)
    year = models.PositiveSmallIntegerField(help_text="Financial year by its first year: 2026 is April 2026 to March 2027")
    answers_due = models.DateField()
    checks_due = models.DateField()
    lock_each = models.BooleanField(default=False, help_text="Every answer locks as soon as it is confirmed")
    levels = models.PositiveSmallIntegerField(default=2, help_text="For people without a checking path: how many levels above check")
    papers_from = models.DateField()
    papers_until = models.DateField()
    notice_en = models.TextField(blank=True, default=c.NOTICE_EN)
    notice_mr = models.TextField(blank=True, default=c.NOTICE_MR)
    started_at = models.DateTimeField(null=True, blank=True, editable=False)
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)
    results_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ("-year", "-id")
        unique_together = (("year", "name"),)

    def __str__(self):
        return "{} ({})".format(self.name, self.year_label)

    @property
    def year_label(self):
        return "{}-{:02d}".format(self.year, (self.year + 1) % 100)

    @property
    def is_open(self):
        return bool(self.started_at and not self.closed_at)

    @property
    def state(self):
        if not self.started_at:
            return "Being prepared"
        if not self.closed_at:
            return "Open"
        return "Results shown" if self.results_at else "Closed"


class Form(models.Model):
    """One person in one round. Name, team, level, questions and checkers are as they were when the round started."""

    key = models.CharField(max_length=24, unique=True, default=new_key, editable=False)
    round = models.ForeignKey(Round, on_delete=models.PROTECT, related_name="forms")
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="forms")
    name = models.CharField(max_length=120)
    designation = models.CharField(max_length=120, blank=True)
    level_name = models.CharField(max_length=80, blank=True)
    team_name = models.CharField(max_length=80, blank=True)
    group_names = JSONField(default=list)
    questions = JSONField(default=list)
    own_questions = models.BooleanField(default=False, help_text="Got a part that replaces the others")
    state = models.CharField(max_length=10, choices=c.FORM_STATES, default=c.ANSWERING)
    points = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    out_of = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    core_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    counted = models.PositiveSmallIntegerField(default=0)
    countable = models.PositiveSmallIntegerField(default=0)
    papers = JSONField(default=dict)
    path_by_hand = models.BooleanField(default=False, help_text="The office changed who checks this one form")
    seen_at = models.DateTimeField(null=True, blank=True, help_text="The person opened the result")
    reply = models.TextField(blank=True, help_text="What the person says about the result")

    class Meta:
        ordering = ("name", "id")
        unique_together = (("round", "person"),)

    def __str__(self):
        return "{} {}".format(self.name, self.round_id)


class Review(models.Model):
    """One writer on one form: step 0 is the person, then the seniors of their checking path; the last one is final.
    Nobody writes in another's row."""

    key = models.CharField(max_length=24, unique=True, default=new_key, editable=False)
    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name="reviews")
    step = models.PositiveSmallIntegerField(default=c.PERSON_STEP)
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="reviews")
    name = models.CharField(max_length=120)
    state = models.CharField(max_length=10, choices=c.REVIEW_STATES, default=c.WAITING)
    overall = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, help_text="One mark out of 100")
    uses_overall = models.BooleanField(default=False)
    remark_person = models.TextField(blank=True, help_text="The person reads this when results are shown")
    remark_office = models.TextField(blank=True, help_text="Only this senior, the seniors above, the office and management")
    opened_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True)
    reminders = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("form_id", "step")
        unique_together = (("form", "step"), ("form", "person"))

    def __str__(self):
        return "{} step {}".format(self.form_id, self.step)


class Answer(models.Model):
    """One question in one review: the person's answer, or a senior's mark for it."""

    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="answers")
    code = models.CharField(max_length=20)
    value = models.TextField(blank=True)
    not_applicable = models.BooleanField(default=False)
    points = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    note = models.TextField(blank=True)
    agreed = models.BooleanField(default=False, help_text="Given with one tap on Agree")
    saved_at = models.DateTimeField(default=timezone.now)
    locked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("id",)
        unique_together = (("review", "code"),)


class Link(models.Model):
    """A person's own link for one round. The link itself is never stored: appraisal/services/links.py works it out."""

    round = models.ForeignKey(Round, on_delete=models.CASCADE, related_name="links")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="links")
    serial = models.PositiveIntegerField(default=1, help_text="Goes up when the link is replaced; older links stop working")
    mailed_at = models.DateTimeField(null=True, blank=True)
    result_mailed_at = models.DateTimeField(null=True, blank=True)
    mail_error = models.CharField(max_length=200, blank=True)
    opened_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = (("round", "person"),)


class Password(models.Model):
    """The password of a person's links, set by the office. Only its hash is kept; it has nothing to do with the login
    of the site."""

    person = models.OneToOneField(Person, on_delete=models.CASCADE, related_name="password")
    hash = models.CharField(max_length=128)
    serial = models.PositiveIntegerField(default=1, help_text="Goes up with every change; older visits end")
    set_at = models.DateTimeField(default=timezone.now)
    set_by = models.CharField(max_length=150)
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    tried_at = models.DateTimeField(null=True, blank=True)
    mailed_at = models.DateTimeField(null=True, blank=True)


class Event(AppendOnly):
    """Who did what: started, reopened, replaced a checker, exported, changed an address. Never an answer's words,
    except the copy kept when a sent form is opened again."""

    at = models.DateTimeField(default=timezone.now, db_index=True)
    who = models.CharField(max_length=150)
    what = models.CharField(max_length=40)
    round = models.ForeignKey(Round, null=True, blank=True, on_delete=models.PROTECT, related_name="events")
    form = models.ForeignKey(Form, null=True, blank=True, on_delete=models.PROTECT, related_name="events")
    person = models.ForeignKey(Person, null=True, blank=True, on_delete=models.PROTECT, related_name="events")
    detail = JSONField(default=dict)

    class Meta:
        ordering = ("-id",)
