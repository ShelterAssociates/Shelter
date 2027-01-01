"""Fills the empty lists of the staff appraisal on a new server: levels, teams and the questions in English and Marathi.

No people and no logins. A list that holds anything is left as it is, so it is safe on every deploy.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from appraisal import constants as c
from appraisal.models import Audience, Level, Part, Question, StaffGroup, Team

LEVELS = ("Director", "Manager", "Team leader", "Field staff")
TEAMS = ("Field", "Office")
LEADERS = "Leads a team"
OPTIONS = {
    c.SCALE: [
        {"code": "1", "en": "Limited: does not show this behaviour", "mr": "मर्यादित: असे वागणे दिसत नाही", "points": 1},
        {"code": "2", "en": "Developing: shows it sometimes", "mr": "विकसनशील: कधीकधी दिसते", "points": 2},
        {"code": "3", "en": "Proficient: shows it regularly", "mr": "कुशल: नियमितपणे दिसते", "points": 3},
        {"code": "4", "en": "Exemplary: a role model for others", "mr": "आदर्श: इतरांसाठी उदाहरण", "points": 4},
    ],
    c.YES_NO: [
        {"code": "yes", "en": "Yes", "mr": "होय", "points": 4},
        {"code": "no", "en": "No", "mr": "नाही", "points": 1},
    ],
}
TEXT_LENGTH = 2000
TOPICS = {
    "Working together": "एकत्र काम",
    "Communication": "संवाद",
    "Responsibility": "जबाबदारी",
    "Personal qualities": "वैयक्तिक गुण",
    "Time": "वेळ",
    "Leading a team": "टीमचे नेतृत्व",
    "In their own words": "स्वतःच्या शब्दांत",
}
# part, its Marathi name, the group that gets it (None: everybody), its questions: code, topic, English, Marathi, type, who answers
PARTS = (
    ("For everybody", "सर्वांसाठी", None, (
        ("1", "Working together", "Collaboration with co-workers and other stakeholders", "सहकारी आणि इतर संबंधित व्यक्तींसोबत सहकार्य", c.SCALE, c.EVERYBODY),
        ("2", "Working together", "Values opinions of team members and gains their cooperation", "टीममधील सदस्यांच्या मतांचा आदर करणे आणि त्यांचे सहकार्य मिळवणे", c.SCALE, c.EVERYBODY),
        ("3", "Communication", "Verbal communication", "तोंडी संवाद", c.SCALE, c.EVERYBODY),
        ("4", "Communication", "Written communication", "लेखी संवाद", c.SCALE, c.EVERYBODY),
        ("5", "Communication", "Timely communication with the superiors, when necessary", "गरज असेल तेव्हा वरिष्ठांशी वेळेवर संवाद", c.SCALE, c.EVERYBODY),
        ("6", "Responsibility", "Ownership for the project", "प्रकल्पाची जबाबदारी स्वतःची मानून काम करणे", c.SCALE, c.EVERYBODY),
        ("7", "Responsibility", "Ability to solve problems and meet deadlines on time", "अडचणी सोडवण्याची आणि ठरलेल्या वेळेत काम पूर्ण करण्याची क्षमता", c.SCALE, c.EVERYBODY),
        ("8", "Working together", "Ability to work with all kinds of people", "सर्व प्रकारच्या लोकांसोबत काम करण्याची क्षमता", c.SCALE, c.EVERYBODY),
        ("9", "Personal qualities", "Stress management skills", "ताणतणाव हाताळण्याचे कौशल्य", c.SCALE, c.EVERYBODY),
        ("10", "Working together", "Team player", "टीमसोबत मिळून काम करणे", c.SCALE, c.EVERYBODY),
        ("11", "Personal qualities", "Upholds Shelter Associates values", "शेल्टर असोसिएट्सची मूल्ये जपणे", c.SCALE, c.EVERYBODY),
        ("12", "Personal qualities", "Initiative and self-motivation", "स्वतःहून पुढाकार घेणे आणि स्वयंप्रेरणा", c.SCALE, c.EVERYBODY),
        ("13", "Time", "Attendance: comes to work regularly and tells in time about leave", "उपस्थिती: नियमितपणे कामावर येणे आणि रजेबद्दल वेळेत कळवणे", c.YES_NO, c.EVERYBODY),
        ("14", "Time", "Punctuality: comes and finishes on time", "वक्तशीरपणा: वेळेवर येणे आणि वेळेत काम पूर्ण करणे", c.YES_NO, c.EVERYBODY),
    )),
    ("For those who lead a team", "टीमचे नेतृत्व करणाऱ्यांसाठी", LEADERS, (
        ("L1", "Leading a team", "Ability to assess impacts of decisions", "निर्णयांच्या परिणामांचा अंदाज घेण्याची क्षमता", c.SCALE, c.EVERYBODY),
        ("L2", "Leading a team", "Fosters team work and conflict management", "टीमवर्क वाढवणे आणि मतभेद सोडवणे", c.SCALE, c.EVERYBODY),
        ("L3", "Leading a team", "Good people management skills", "लोकांना सांभाळून काम करून घेण्याचे चांगले कौशल्य", c.SCALE, c.EVERYBODY),
        ("L4", "Leading a team", "Makes team comfortable to share issues of concern and yet commands authority", "टीमला अडचणी मोकळेपणाने सांगता येतील असे वातावरण ठेवणे आणि तरीही अधिकार राखणे", c.SCALE, c.EVERYBODY),
        ("L5", "Leading a team", "Delegation and providing necessary support", "कामाची वाटणी करणे आणि आवश्यक मदत देणे", c.SCALE, c.EVERYBODY),
        ("L6", "Leading a team", "Understands strengths and weaknesses of team members", "टीममधील सदस्यांच्या क्षमता आणि कमतरता समजून घेणे", c.SCALE, c.EVERYBODY),
        ("L7", "Leading a team", "Communicates expectation and manages performance", "अपेक्षा स्पष्ट सांगणे आणि कामगिरीवर लक्ष ठेवणे", c.SCALE, c.EVERYBODY),
        ("L8", "Leading a team", "Coaching and mentoring abilities", "मार्गदर्शन करण्याची आणि शिकवण्याची क्षमता", c.SCALE, c.EVERYBODY),
    )),
    ("At the end", "शेवटी", None, (
        ("15", "Working together", "Would you want this person on your team?", "ही व्यक्ती तुमच्या टीममध्ये असावी असे तुम्हाला वाटते का?", c.YES_NO, c.COLLEAGUES),
        ("16", "In their own words", "Strengths", "बलस्थाने (चांगल्या गोष्टी)", c.TEXT, c.EVERYBODY),
        ("17", "In their own words", "Opportunities for improvement", "सुधारणेच्या संधी", c.TEXT, c.EVERYBODY),
    )),
)


class Command(BaseCommand):
    help = __doc__

    @transaction.atomic
    def handle(self, *args, **options):
        for model, add in ((Level, add_levels), (Team, add_teams), (Question, add_questions)):
            words = model._meta.verbose_name_plural
            if model.objects.exists():
                self.stdout.write("There are {} already; nothing is added.".format(words))
            else:
                add()
                self.stdout.write("Added {} {}.".format(model.objects.count(), words))


def add_levels():
    for rank, name in enumerate(LEVELS, 1):
        Level.objects.create(name=name, rank=rank)


def add_teams():
    for name in TEAMS:
        Team.objects.create(name=name)


def add_questions():
    for place, (name, marathi, group, questions) in enumerate(PARTS, 1):
        part, new = Part.objects.get_or_create(name=name, defaults={"name_mr": marathi, "order": place})
        if new:
            group = StaffGroup.objects.get_or_create(name=group)[0] if group else None
            Audience.objects.create(part=part, kind=c.GROUP if group else c.EVERYONE, group=group)
        for order, (code, topic, english, in_marathi, kind, asked) in enumerate(questions, 1):
            Question.objects.create(
                part=part, code=code, order=order, topic_en=topic, topic_mr=TOPICS[topic], title_en=english, title_mr=in_marathi, kind=kind, asked=asked,
                options=OPTIONS.get(kind, []), scored=kind != c.TEXT, max_chars=TEXT_LENGTH if kind == c.TEXT else c.DEFAULT_TEXT_LENGTH)
