"""The words and choices of the staff appraisal, in one place."""

ENGLISH, MARATHI = "en", "mr"
LANGUAGES = ((ENGLISH, "English"), (MARATHI, "मराठी"))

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
ASKED = (
    (BOTH, "The person and the seniors who check"),
    (PERSON_ONLY, "Only the person"),
    (CHECKERS_ONLY, "Only the seniors who check"),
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

OFFICE_GROUP = "Appraisal office"
MANAGEMENT_GROUP = "Appraisal management"

# Under this share of counted questions a mark is flagged "few answers".
ENOUGH_COUNTED = 0.8
# A share of papers sent back is shown only from this many papers on.
ENOUGH_PAPERS = 10

NOTICE_EN = ("Your answers are read by the seniors named on your page, by the appraisal office and by management. "
             "They are used only for your appraisal. For a complaint or a case of harassment, please do not use this form: "
             "speak to the office.")
NOTICE_MR = ("तुमची उत्तरे तुमच्या पानावर नाव असलेले वरिष्ठ, मूल्यमापन कार्यालय आणि व्यवस्थापन वाचतात. ती फक्त तुमच्या मूल्यमापनासाठी "
             "वापरली जातात. तक्रार किंवा छळाची बाब असल्यास कृपया हा फॉर्म वापरू नका; थेट कार्यालयाशी बोला.")
