"""Adds made-up people, questions and a round to an empty test database, to try every page. It refuses where anybody is on the staff list or where DEBUG is off."""

import datetime

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from appraisal import constants as c
from appraisal.models import Audience, Level, Part, PathStep, Person, Question, Round, Rule, Team
from appraisal.services import paths
from helpers.financial_year import current_financial_year, financial_year_range

LEVELS = ("Director", "Manager", "Team leader", "Field staff")
# name, designation, level, team, name of the boss, language
PEOPLE = (
    ("Asha Example", "Director", 1, "Office", None, "en"),
    ("Bharat Example", "Programme manager", 2, "Field", "Asha Example", "en"),
    ("Chitra Example", "Accounts manager", 2, "Office", "Asha Example", "en"),
    ("Deepak Example", "Team leader", 3, "Field", "Bharat Example", "en"),
    ("Esha Example", "Field worker", 4, "Field", "Deepak Example", "mr"),
    ("Farhan Example", "Field worker", 4, "Field", "Deepak Example", "en"),
    ("Gauri Example", "Accountant", 4, "Office", "Chitra Example", "en"),
)
# part, code, topic, question, question in Marathi, kind, who answers, more settings
QUESTIONS = (
    ("For everybody", "1", "Work", "Plans the day before starting", "काम सुरू करण्यापूर्वी दिवसाचे नियोजन करतो/करते", c.SCALE, c.EVERYBODY, {}),
    ("For everybody", "2", "Work", "Finishes work on the promised day", "ठरलेल्या दिवशी काम पूर्ण करतो/करते", c.SCALE, c.EVERYBODY, {}),
    ("For everybody", "3", "Work", "Is work often handed in late?", "काम वारंवार उशिरा दिले जाते का?", c.YES_NO, c.EVERYBODY, {"options": [
        {"code": "yes", "en": "Yes", "mr": "हो", "points": 1}, {"code": "no", "en": "No", "mr": "नाही", "points": 4}]}),
    ("For everybody", "4", "Work", "What makes it late?", "उशीर कशामुळे होतो?", c.TEXT, c.BOTH, {"scored": False, "max_chars": 300, "rule": ("3", "eq", "yes")}),
    ("For everybody", "5", "Team", "Helps others in the team", "टीममधील इतरांना मदत करतो/करते", c.SCALE, c.EVERYBODY, {"allow_na": True}),
    ("For everybody", "6", "Learning", "Days of training this year", "या वर्षातील प्रशिक्षणाचे दिवस", c.NUMBER, c.PERSON_ONLY, {"min_value": 0, "max_value": 60, "scored": False}),
    ("For those who lead", "7", "Leading", "Gives clear tasks to the team", "टीमला स्पष्ट कामे देतो/देते", c.SCALE, c.EVERYBODY, {}),
    ("At the end", "8", "Ahead", "What do you want to learn next year?", "पुढील वर्षी तुम्हाला काय शिकायचे आहे?", c.TEXT, c.PERSON_ONLY, {"scored": False, "required": False}),
    ("At the end", "9", "Ahead", "Would you choose this person for your team again?", "", c.SCALE, c.CHECKERS_ONLY, {}),
    ("At the end", "10", "Together", "Is easy to work with", "यांच्यासोबत काम करणे सोपे आहे", c.SCALE, c.COLLEAGUES, {}),
)


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--example", action="store_true", required=True, help="Made-up people, questions and a round, for an empty test database")

    def handle(self, *args, **options):
        if not settings.DEBUG or Person.objects.exists() or Question.objects.exists():
            raise CommandError("The example is only for an empty test database with DEBUG on.")
        example()
        self.stdout.write("Example people, questions and a round are added.")


@transaction.atomic
def example():
    levels = {rank: Level.objects.create(name=name, rank=rank) for rank, name in enumerate(LEVELS, 1)}
    teams = {name: Team.objects.create(name=name) for name in ("Field", "Office")}
    people = {}
    for number, (name, designation, rank, team, boss, language) in enumerate(PEOPLE, 1):
        people[name] = Person.objects.create(
            name=name, designation=designation, level=levels[rank], team=teams[team], boss=people.get(boss), language=language,
            personal_email="{}@example.org".format(name.split()[0].lower()), mobile="9100000000{:02d}".format(number))
    # Farhan's form stops in the middle: the team leader alone is final.
    paths.save("person", people["Farhan Example"], [PathStep(order=1, kind=c.ABOVE, number=1)])
    parts, questions = {}, {}
    for name, code, topic, title, marathi, kind, asked, more in QUESTIONS:
        part = parts.get(name)
        if part is None:
            part = parts[name] = Part.objects.create(name=name, order=len(parts) + 1)
            leads = name == "For those who lead"
            Audience.objects.create(part=part, kind=c.LEVEL_UP if leads else c.EVERYONE, level=levels[3] if leads else None)
        more = dict(more)
        rule = more.pop("rule", None)
        question = questions[code] = Question.objects.create(
            part=part, code=code, order=part.questions.count() + 1, topic_en=topic, title_en=title, title_mr=marathi, kind=kind, asked=asked,
            **dict({"options": c.DEFAULT_OPTIONS.get(kind, [])}, **more))
        if rule:
            Rule.objects.create(question=question, source=questions[rule[0]], test=rule[1], value=rule[2])
    year, today = current_financial_year(), timezone.localdate()
    first, last = financial_year_range(year)
    Round.objects.create(name="Example round", year=year, answers_due=today + datetime.timedelta(days=14), checks_due=today + datetime.timedelta(days=28),
                         papers_from=first, papers_until=last)
