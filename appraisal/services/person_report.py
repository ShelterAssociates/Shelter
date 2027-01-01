"""The report of one person in a round where everybody is counted together, as plain dicts for the PDF, the page and Excel.

It is made only from the person's own sent answers and Form.feedback_result, so it can name nobody who evaluated: no role, no
time, no single evaluation. What is said in several languages is a list of {"lang", "text"}; a missing text is left out.
What people wrote stays as they wrote it.
"""

from collections import OrderedDict
from datetime import datetime

from django.utils import timezone

from appraisal import constants as c
from appraisal.services import marks
from appraisal.words import day_words

SUFFIXES = ((c.ENGLISH, ""), (c.MARATHI, "_mr"), (c.HINDI, "_hi"))
BESIDE, WIDE, LONG_NAME = 34, 66, 32  # so many letters of an answer and its translation fit beside each other, in a narrow and in a wide column; a longer name is set smaller
NARROW = 26  # the same, where two questions stand side by side
FEW_LETTERS, SOME_LETTERS = 650, 1100  # comments up to the first leave a question half a page wide; up to the second they stand beside the answers
MOST_APART = 3  # so many of the largest differences are listed on each side

WORDS = {
    c.ENGLISH: {
        "title": "Appraisal report",
        "confidential": "Confidential",
        "year": "Year", "round": "Evaluation", "team": "Team", "designation": "Designation", "made": "Report made on", "people": "Evaluated by",
        "people_number": "{sent} of {asked} people",
        "result": "Result out of 100",
        "self": "Self", "others": "Others", "difference": "Difference",
        "self_long": "The person's own rating", "others_long": "Average of everybody who evaluated",
        "difference_long": "Others minus Self",
        "no_self": "No answers sent", "no_others": "No rating",
        "few": "Fewer than {least} people answered, so nothing of it is shown. This way nobody can tell who said what.",
        "how": "How to read this report",
        "how_self": "Yellow is Self: how the person rated themselves.",
        "how_others": "Blue is Others: the average of all people who evaluated. They are always shown together.",
        "how_difference": "Difference is Others minus Self. With + the others gave a higher rating, with \u2212 a lower one.",
        "how_counts": "The number beside an answer says how many people chose it.",
        "private": "This report is confidential. It is only for the person named above, the appraisal office and management. Please do not pass it on.",
        "private_names": "Nobody who evaluated is named here. Comments stand in the order of the alphabet, as they were written. Please do not try to find out who wrote what.",
        "overview": "All questions at a glance", "question": "Question",
        "apart": "Largest differences", "higher": "Others rated higher", "lower": "Others rated lower", "none": "None",
        "detail": "Question by question", "comments": "Comments", "self_comment": "Own comment",
        "cannot_say": "Could not say", "not_applied": "Does not apply", "not_answered": "Not answered",
        "only_self": "Only the person was asked this.", "only_others": "Only the others were asked this.", "not_counted": "Does not count in the mark.",
        "not_made": "The report could not be made just now. Please try again in a few minutes.", "back": "Back to my result",
        "written": "Written answers", "self_wrote": "Self", "others_wrote": "Others", "nothing": "Nothing written.",
    },
    c.MARATHI: {
        "title": "मूल्यमापन अहवाल",
        "confidential": "गोपनीय",
        "year": "वर्ष", "round": "मूल्यमापन", "team": "टीम", "designation": "पद", "made": "अहवालाची तारीख", "people": "मूल्यमापन केले",
        "people_number": "{asked} पैकी {sent} जणांनी",
        "result": "१०० पैकी निकाल",
        "self": "स्वतः", "others": "इतर", "difference": "फरक",
        "self_long": "व्यक्तीने स्वतःला दिलेले गुण", "others_long": "मूल्यमापन केलेल्या सर्वांची सरासरी",
        "difference_long": "इतर वजा स्वतः",
        "no_self": "उत्तरे पाठवली नाहीत", "no_others": "गुण नाहीत",
        "few": "{least} पेक्षा कमी मूल्यमापने मिळाली, म्हणून ती दाखवलेली नाहीत. त्यामुळे कोणी काय म्हटले हे कोणालाही कळत नाही.",
        "how": "हा अहवाल कसा वाचावा",
        "how_self": "पिवळा म्हणजे स्वतः: व्यक्तीने स्वतःला दिलेले गुण.",
        "how_others": "निळा म्हणजे इतर: मूल्यमापन केलेल्या सर्वांची सरासरी. ती नेहमी एकत्रच दाखवली जाते.",
        "how_difference": "फरक म्हणजे इतर वजा स्वतः. + असेल तर इतरांनी जास्त गुण दिले, \u2212 असेल तर कमी.",
        "how_counts": "उत्तरासमोरचा आकडा म्हणजे ते उत्तर किती जणांनी निवडले.",
        "private": "हा अहवाल गोपनीय आहे. तो फक्त वर नाव असलेली व्यक्ती, मूल्यमापन कार्यालय आणि व्यवस्थापन यांच्यासाठी आहे. कृपया तो इतर कोणाला देऊ नका.",
        "private_names": "मूल्यमापन करणाऱ्या कोणाचेही नाव येथे नाही. शेरे जसे लिहिले तसेच, वर्णमालेच्या क्रमाने दिले आहेत. कोणी काय लिहिले हे शोधण्याचा कृपया प्रयत्न करू नका.",
        "overview": "सर्व प्रश्न एका नजरेत", "question": "प्रश्न",
        "apart": "सर्वात मोठे फरक", "higher": "इतरांनी जास्त गुण दिले", "lower": "इतरांनी कमी गुण दिले", "none": "काही नाही",
        "detail": "प्रत्येक प्रश्नाची उत्तरे", "comments": "शेरे", "self_comment": "स्वतःचा शेरा",
        "cannot_say": "सांगू शकत नाही", "not_applied": "लागू नाही", "not_answered": "उत्तर दिले नाही",
        "only_self": "हा प्रश्न फक्त व्यक्तीला विचारला होता.", "only_others": "हा प्रश्न फक्त इतरांना विचारला होता.", "not_counted": "हा प्रश्न गुणांत धरला जात नाही.",
        "not_made": "अहवाल आत्ता तयार करता आला नाही. कृपया काही मिनिटांनी पुन्हा प्रयत्न करा.", "back": "माझ्या निकालाकडे परत",
        "written": "लेखी उत्तरे", "self_wrote": "स्वतः", "others_wrote": "इतर", "nothing": "काहीही लिहिलेले नाही.",
    },
}


def in_words(name, **values):
    return [{"lang": language, "text": words[name].format(**values)} for language, words in WORDS.items()]


def asked_in(question, name):
    """The title, topic or part of a frozen question in every language it has; the same text only once."""
    found = []
    for language, suffix in SUFFIXES:
        text = (question.get(name + suffix) or "").strip()
        if text and text not in [one["text"] for one in found]:
            found.append({"lang": language, "text": text})
    return found


def option_words(option):
    return asked_in({"option" + suffix: option.get(language) for language, suffix in SUFFIXES}, "option")


def number(value, sign=False):
    """ "3.7", or with a sign "+0.7"; "" for nothing."""
    if value is None:
        return ""
    value = round(float(value), 1)
    return ("\u2212" if value < 0 else "+" if sign and value else "") + "{:.1f}".format(abs(value))


def plain(value):
    """Marks as the office typed them: "3" or "2.5"."""
    return "" if value is None else "{:g}".format(float(value))


def rating(own, others, most):
    """Own marks and the others' average side by side: as text, and as shares of the most marks for the bars."""
    share = lambda value: None if value is None else round(min(100.0, 100 * float(value) / most), 1)
    shown = lambda value: None if value is None else round(float(value), 1)
    difference = None if own is None or others is None else round(shown(others) - shown(own), 1)
    return {"numbers": (shown(own), shown(others), difference), "own": plain(own), "own_share": share(own), "others": number(others), "others_share": share(others), "difference": number(difference, sign=True),
            "apart": None if difference is None else difference / most, "most": plain(most) if most else ""}


def index_of(own, others):
    """Self and others out of 100, each with one decimal."""
    return dict(rating(own, others, 100.0), own=number(own))


def questions_of(form):
    """Everything the person or the others were asked, in order. Questions only for the others stand where they saw them."""
    found = [question for question in form.questions if question["asked"] != c.CHECKERS_ONLY]
    place = 0
    for question in form.feedback_questions:
        places = [number for number, one in enumerate(found) if one["code"] == question["code"]]
        if places:
            place = places[0] + 1
        else:
            found.insert(place, question)
            place += 1
    return found


def answer_words(question, value):
    """One answer in words: a date as people write it, the answer picked, or the text as it is."""
    if question["kind"] in c.PICK_KINDS:
        return next((option_words(option) for option in question["options"] if option["code"] == value), [])
    if question["kind"] == c.DATE:
        try:
            day = datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            return [{"lang": "", "text": value}]
        return [{"lang": language, "text": day_words(day, language)} for language in WORDS]
    return [{"lang": "", "text": value}]


def average(question, counts):
    """The others' average, from the same counts the report shows, so the two always agree."""
    points = [(float(option["points"]), counts.get(option["code"], 0)) for option in question["options"]]
    people = sum(count for _, count in points)
    return sum(mark * count for mark, count in points) / people if people else None


def picked(question, mine, line, people, was_asked):
    """A question with answers to pick from. line: its entry in the result, or None when nothing of the others shows."""
    counts = (line or {}).get("counts", {})
    own = mine.points if mine and not mine.not_applicable else None
    # Answers that all give no marks have no average, only how many chose each.
    row = rating(own, average(question, counts), float(question["most"])) if question["most"] else rating(None, None, 0)
    row.update({
        "own_answer": [] if mine is None else in_words("not_applied") if mine.not_applicable else answer_words(question, mine.value),
        "own_picked": bool(mine and mine.value and not mine.not_applicable), "own_comment": mine.note if mine else "", "asked_others": was_asked, "counted": question["scored"], "line": line is not None,
        "options": [{"said": option_words(option), "count": counts.get(option["code"], 0), "own": bool(mine and not mine.not_applicable and mine.value == option["code"]),
                     "share": round(100.0 * counts.get(option["code"], 0) / people, 1) if people else 0} for option in question["options"]],
        "longest": max([sum(len(one["text"]) for one in option_words(option)) for option in question["options"]] or [0]),
        "cannot_say": (line or {}).get("cannot_say", 0), "comments": (line or {}).get("comments", [])})
    return row


def by_part(rows):
    """[{"part", "rows"}] in the order of the form."""
    parts = OrderedDict()
    for row in rows:
        parts.setdefault(row["part"][0]["text"] if row["part"] else "", []).append(row)
    return [{"part": group[0]["part"], "rows": group} for group in parts.values()]


def letters(*texts):
    """How much room texts take, in letters; a new line counts as half a line."""
    return sum(len(text) + 30 * (1 + text.count("\n")) for text in texts if text)


def in_lines(rows):
    """How the questions stand on paper: two side by side where little was written, else one with its comments beside or below."""
    lines, waiting = [], None
    for row in rows:
        said = row["letters"]
        if said <= FEW_LETTERS:
            if waiting:
                waiting["rows"].append(row)
                waiting.update(pair=True)
                waiting = None
                continue
            waiting = {"rows": [row], "pair": False, "beside": said > 0}
            lines.append(waiting)
            continue
        waiting = None
        lines.append({"rows": [row], "pair": False, "beside": said <= SOME_LETTERS})
    return lines


def data(form):
    """What the report of this form says. The others' part is there only after the round closed, and with enough evaluations."""
    round = form.round
    result = (form.feedback_result or {}) if round.closed_at else {}
    enough = bool(result) and result["sent"] >= round.least
    own = next((review for review in form.reviews.all() if review.step == c.PERSON_STEP and review.state == c.SENT), None)
    mine = {row.code: row for row in own.answers.all()} if own else {}
    lines = {one["code"]: one for one in result["questions"]} if enough else {}
    texts = {one["code"]: one["texts"] for one in result["texts"]} if enough else {}
    to_others = {question["code"] for question in form.feedback_questions}
    to_person = {question["code"] for question in form.questions}
    rated, written = [], []
    for question in questions_of(form):
        code, answer = question["code"], mine.get(question["code"])
        row = {"code": code, "title": asked_in(question, "title"), "topic": asked_in(question, "topic"), "part": asked_in(question, "part"), "asked_person": code in to_person}
        line = lines.get(code, {})
        if answer is None and question["rules"] and not (texts.get(code) or any(line.get("counts", {}).values()) or line.get("cannot_say") or line.get("comments")):
            continue  # depends on another answer, and never showed
        if question["kind"] in c.PICK_KINDS and (question["asked"] == c.BOTH and question["most"] or code in to_others and enough):
            row.update(picked(question, answer, lines.get(code), result.get("sent", 0), code in to_others))
            rated.append(row)
            continue
        value = [] if answer is None else in_words("not_applied") if answer.not_applicable else answer_words(question, answer.value) if answer.value else []
        row.update({"own": value, "own_comment": answer.note if answer else "", "asked_others": code in to_others and question["kind"] not in c.PICK_KINDS,
                    "others": [answer_words(question, text) for text in texts.get(code, [])]})
        written.append(row)
    for row in rated:
        row["stacked"], row["stacked_narrow"] = row["longest"] > WIDE, row["longest"] > NARROW
        row["letters"] = letters(row["own_comment"], *row["comments"])
    for row in written:
        sides = [letters(row["own_comment"], *[one["text"] for one in row["own"]]), sum(letters(*[one["text"] for one in text]) for text in row["others"])]
        row["short"], row["letters"] = max(sides) <= SOME_LETTERS, sum(sides)
    index = index_of(marks.own_percent(form, own), next((one["percent"] for one in result.get("groups", ())), None) if enough else None)
    apart = sorted((row for row in rated if row["apart"] and row["counted"]), key=lambda row: -abs(row["apart"]))
    return {
        "name": form.name, "long_name": len(form.name) > LONG_NAME, "designation": form.designation, "team": form.team_name, "round": round.name, "year": round.year_label, "made": timezone.localdate(),
        "asked": result.get("asked"), "sent": result.get("sent"), "least": round.least, "closed": bool(round.closed_at), "enough": enough, "index": index,
        "rated": [dict(group, lines=in_lines(group["rows"])) for group in by_part(rated)], "overview": by_part([row for row in rated if row["most"]]), "wide": any(row["longest"] > BESIDE for row in rated), "written": written, "written_lines": in_lines(written), "higher": [row for row in apart if row["apart"] > 0][:MOST_APART], "lower": [row for row in apart if row["apart"] < 0][:MOST_APART],
    }


def words(report):
    """The report's own words, with its numbers in them."""
    found = {name: in_words(name) for name in WORDS[c.ENGLISH] if name not in ("few", "people_number")}
    found["few"] = in_words("few", least=report["least"])
    found["people_number"] = in_words("people_number", sent=report["sent"], asked=report["asked"])
    found["made_on"] = [{"lang": language, "text": day_words(report["made"], language)} for language in WORDS]
    return found
