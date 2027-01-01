"""The words and choices of the staff appraisal, in one place."""

ENGLISH, MARATHI, HINDI = "en", "mr", "hi"
LANGUAGES = ((ENGLISH, "English"), (MARATHI, "मराठी"), (HINDI, "हिन्दी"))
# Questions stand in the first two; Hindi is offered once every question of a form has it.
NEEDED_LANGUAGES = (ENGLISH, MARATHI)

SCALE, YES_NO, CHOICE, NUMBER, DATE, TEXT = "scale", "yes_no", "choice", "number", "date", "text"
KINDS = (
    (SCALE, "4 point scale"),
    (YES_NO, "Yes / No"),
    (CHOICE, "One of several"),
    (NUMBER, "Number"),
    (DATE, "Date"),
    (TEXT, "Text"),
)
KIND_NAMES = dict(KINDS)
PICK_KINDS = (SCALE, YES_NO, CHOICE)

# What a new question starts with; every label and every mark can be changed on the question's page.
DEFAULT_OPTIONS = {
    SCALE: [
        {"code": "1", "en": "Rarely", "mr": "क्वचितच", "points": 1},
        {"code": "2", "en": "Sometimes", "mr": "कधीकधी", "points": 2},
        {"code": "3", "en": "Usually", "mr": "बहुतेक वेळा", "points": 3},
        {"code": "4", "en": "Always", "mr": "नेहमी", "points": 4},
    ],
    YES_NO: [
        {"code": "yes", "en": "Yes", "mr": "हो", "points": 4},
        {"code": "no", "en": "No", "mr": "नाही", "points": 1},
    ],
    CHOICE: [],
}
MAX_OPTIONS = 10
DEFAULT_TEXT_LENGTH = 1000
MAX_TEXT_LENGTH = 5000
NOTE_LENGTH = 1000

BOTH, PERSON_ONLY, CHECKERS_ONLY = "both", "person", "checkers"
EVERYBODY, COLLEAGUES = "all", "colleagues"
ASKED = (
    (EVERYBODY, "The person, the seniors and colleagues (360)"),
    (BOTH, "The person and the seniors who check"),
    (PERSON_ONLY, "Only the person"),
    (CHECKERS_ONLY, "Only the seniors who check"),
    (COLLEAGUES, "Only colleagues (360)"),
)

EVERYONE, LEVEL, LEVEL_UP, TEAM, GROUP, PERSON = "everyone", "level", "level_up", "team", "group", "person"
AUDIENCES = (
    (EVERYONE, "Everybody"),
    (LEVEL, "Level"),
    (LEVEL_UP, "Level and everybody above"),
    (TEAM, "Team"),
    (GROUP, "Group"),
    (PERSON, "Person"),
)
AUDIENCE_NAMES = dict(AUDIENCES)

# Condition rules: "show this question only if the answer to an earlier one ...".
TESTS = (
    ("eq", "is"),
    ("ne", "is not"),
    ("gt", "is above"),
    ("gte", "is at least"),
    ("lt", "is below"),
    ("lte", "is at most"),
    ("answered", "has an answer"),
)
TEST_NAMES = dict(TESTS)
MATCH_ALL, MATCH_ANY = "all", "any"
MATCHES = ((MATCH_ALL, "every condition is met"), (MATCH_ANY, "any one condition is met"))

# A checking path: who checks a form, step by step; the last step is the final one.
ABOVE, NEAREST, NAMED = "above", "level", "person"
STEP_KINDS = ((ABOVE, "So many levels above"), (NEAREST, "Nearest senior of a level"), (NAMED, "This person"))
MAX_STEPS = 8

# One review row: the person's own answers are step 0, the seniors who check are 1, 2, ...
WAITING, OPEN, SENT, SKIPPED = "waiting", "open", "sent", "skipped"  # skipped: only a person's own answers
REVIEW_STATES = ((WAITING, "Waiting for the step before"), (OPEN, "To do"), (SENT, "Sent"), (SKIPPED, "Skipped"))

PERSON_STEP = 0
ANSWERING, CHECKING, DONE, OUT = "answering", "checking", "done", "out"
FORM_STATES = ((ANSWERING, "Own answers"), (CHECKING, "Being checked"), (DONE, "Finished"), (OUT, "Taken out"))
FORM_STATE_NAMES = dict(FORM_STATES)

# 360 feedback: where the giver stands towards the person, by the line of bosses and else by the level.
SAME, BELOW, HIGHER, MIXED = "same", "below", "above", "mixed"
SIDES = ((SAME, "Same level"), (BELOW, "Below"), (HIGHER, "Above, not checking"))
# In a round where everybody is counted together the office names these itself (model Evaluator).
ROLES = ((HIGHER, "Supervisor"), (SAME, "Colleague"))
ROLE_NAMES = dict(ROLES)
MOST_EVALUATORS = 12
# Groups as results show them. Seniors outside the checking path count with the same level.
GROUP_NAMES = {SAME: "Same level", BELOW: "Below", MIXED: "Colleagues together"}
DECLINED = "declined"
FEEDBACK_STATES = ((OPEN, "To do"), (SENT, "Sent"), (DECLINED, "Does not know the person well enough"))
BY_ROUND, BY_OFFICE, BY_SELF = "round", "office", "self"
CHOSEN_BY = ((BY_ROUND, "The office, at the start"), (BY_OFFICE, "The office, later"), (BY_SELF, "Themselves"))
# Under this many givers a group could tell who said what, so no round may go lower.
LEAST_GIVERS = 3
# Counted together, seniors included, the office may allow two: each of them can then work out the other's marks.
LEAST_TOGETHER = 2
MOST_CHOSEN = 5  # people somebody may pick by themselves in one round

FULL, READS = "full", "reads"
ACCESS_LEVELS = ((FULL, "Runs the appraisal and sees everything"), (READS, "Only reads and exports results"))

# Under this share of counted questions a mark is flagged "few answers".
ENOUGH_COUNTED = 0.8
# A share of papers sent back is shown only from this many papers on.
ENOUGH_PAPERS = 10

NOTICE_EN = ("Your answers are read by the seniors named on your page, by the appraisal office and by management. "
             "They are used only for your appraisal. For a complaint or a case of harassment, please do not use this form: "
             "speak to the office.")
NOTICE_MR = ("तुमची उत्तरे तुमच्या पानावर नाव असलेले वरिष्ठ, मूल्यमापन कार्यालय आणि व्यवस्थापन वाचतात. ती फक्त तुमच्या मूल्यमापनासाठी "
             "वापरली जातात. तक्रार किंवा छळाची बाब असल्यास कृपया हा फॉर्म वापरू नका; थेट कार्यालयाशी बोला.")
