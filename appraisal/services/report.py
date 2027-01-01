"""Results as rows for the page and as Excel. What a viewer may see is decided in access.py; this file only arranges it."""

import datetime
import statistics
from collections import OrderedDict, defaultdict

import openpyxl
from django.db.models import Prefetch
from django.utils import timezone
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter

from appraisal import access
from appraisal import constants as c
from appraisal.models import Person, Review, Round
from appraisal.services import excel, marks, papers, person_report

PAGE_SIZE = 50


def choices(forms):
    """What the filters offer, taken from the forms this viewer may see, as they were in each round."""
    rows = list(forms.values_list("round_id", "team_name", "level_name", "group_names"))
    rounds = Round.objects.filter(pk__in={row[0] for row in rows}).order_by("-year", "-id")
    return {
        "years": sorted({(round.year, round.year_label) for round in rounds}, reverse=True), "rounds": list(rounds),
        "teams": sorted({row[1] for row in rows if row[1]}), "levels": sorted({row[2] for row in rows if row[2]}),
        "groups": sorted({name for row in rows for name in row[3]}),
        "checkers": list(Person.objects.filter(reviews__form__in=forms, reviews__step__gt=c.PERSON_STEP).distinct().order_by("name")),
    }


def chosen(query):
    """The filters of an address: text as it is, numbers as numbers, nonsense as nothing."""
    def number(name):
        value = query.get(name, "")
        return int(value) if value.isdecimal() and len(value) < 10 else None

    found = {name: query.get(name, "").strip()[:120] for name in ("team", "level", "group", "q", "state", "papers", "mark")}
    found.update({name: number(name) for name in ("year", "round", "checker", "from", "to")})
    if found["mark"] != "360" or found["from"] is None and found["to"] is None:
        found["mark"] = ""
    return found


def narrow(forms, found):
    if found["year"] is not None:
        forms = forms.filter(round__year=found["year"])
    if found["round"] is not None:
        forms = forms.filter(round_id=found["round"])
    if found["team"]:
        forms = forms.filter(team_name=found["team"])
    if found["level"]:
        forms = forms.filter(level_name=found["level"])
    if found["state"] in c.FORM_STATE_NAMES:
        forms = forms.filter(state=found["state"])
    else:
        forms = forms.exclude(state=c.OUT)
    if found["checker"] is not None:
        forms = forms.filter(pk__in=Review.objects.filter(person_id=found["checker"], step__gt=c.PERSON_STEP).values("form_id"))
    if found["q"]:
        forms = forms.filter(name__icontains=found["q"])
    if found["group"]:
        wanted = [pk for pk, names in forms.values_list("pk", "group_names") if found["group"] in names]
        forms = forms.filter(pk__in=wanted)
    return forms


def loaded(forms):
    return list(forms.select_related("round", "person").prefetch_related(
        Prefetch("reviews", queryset=Review.objects.order_by("step").prefetch_related("answers"))).order_by("-round__year", "-round_id", "name"))


def figures_of(forms):
    """Papers of every form, asked once per round."""
    found, by_round = {}, defaultdict(list)
    for form in forms:
        by_round[form.round].append(form)
    for round, rows in by_round.items():
        found.update(papers.for_forms(rows, round))
    return found


def paper_cells(figures):
    """(challans, agreements) as "3 of 40", or why there is no figure."""
    if not figures.get("known"):
        return "not known", "not known"
    if figures.get("nothing_checked"):
        return "not checked", "not checked"
    return tuple("{} of {}".format(figures[name + "_back"], figures[name]) if figures[name] else "none filled"
                 for name in ("challans", "agreements"))


def back_total(figures):
    return figures["challans_back"] + figures["agreements_back"] if figures.get("known") and not figures.get("nothing_checked") else -1


def feedback_of(viewer, form):
    """The 360 part of a row. Empty until this viewer may read it; "feedback_later" then says when that is."""
    round, seen = form.round, access.sees_feedback(viewer, form)
    result = (form.feedback_result or {}) if seen else {}
    weights = {c.SAME: round.weight_same, c.BELOW: round.weight_below, c.MIXED: round.weight_same + round.weight_below}
    groups = [dict(one, name=c.GROUP_NAMES[one["group"]], weight=weights[one["group"]]) for one in result.get("groups", [])]
    there = {one["group"] for one in groups}
    later = "after the evaluation closes" if viewer.management else "when results are shown"
    return {
        "percent_360": form.percent_360 if result else None, "groups": groups, "feedback": result, "least": round.least,
        "no_marks_from": [c.GROUP_NAMES[name] for name in (c.SAME, c.BELOW) if there and not there & {name, c.MIXED}],
        "feedback_later": later if not seen and round.feedback_on and form.feedback_questions else "",
    }


def row_of(viewer, form, figures):
    """One line of the results table, holding only what this viewer may read."""
    reviews = list(form.reviews.all())
    own = next((row for row in reviews if row.step == c.PERSON_STEP), None)
    seen = {row.pk for row in access.reviews_seen(viewer, form, reviews)}
    checkers = [{"name": row.name, "state": row.get_state_display(), "sent": row.state == c.SENT, "seen": row.pk in seen,
                 "percent": marks.review_percent(form, own, row) if row.pk in seen and row.state == c.SENT else None,
                 "overall": row.uses_overall, "review": row} for row in reviews if row.step > c.PERSON_STEP]
    final = access.sees_final(viewer, form, reviews)
    percents = [one["percent"] for one in checkers if one["percent"] is not None]
    challans, agreements = paper_cells(figures)
    turn = next((row for row in reviews if row.state == c.OPEN), None)
    row = {
        "form": form, "own": marks.own_percent(form, own) if own and own.pk in seen else None, "checkers": checkers,
        "percent": form.percent if final else None, "core": form.core_percent if final else None, "final_shown": final,
        "few": final and marks.few_answers(form), "overall": bool(final and checkers and percents and form.percent is not None and not form.countable),
        "gap": max(percents) - min(percents) if len(percents) > 1 else None, "challans": challans, "agreements": agreements,
        "papers": figures, "turn": turn, "finished": form.state == c.DONE,
        "with": turn.name if turn and turn.step != c.PERSON_STEP else "",
    }
    row.update(feedback_of(viewer, form))
    if form.round.together:
        row["index"] = person_report.index_of(row["own"], row["percent_360"])
    # Only the office and management get these rows at all (access.results).
    row["report"] = bool(form.round.together and form.round.closed_at and form.state != c.OUT)
    return row


def all_together(rows, rounds):
    """True when the page shows only rounds in which everybody is counted together: these have no seniors and no final mark."""
    rounds = [row["form"].round for row in rows] or rounds
    return bool(rounds) and all(round.together for round in rounds)


def rows_for(viewer, forms, found):
    """Table rows, with the two filters that need worked-out values: mark range and papers sent back."""
    forms = loaded(forms)
    figures = figures_of(forms)
    rows = [row_of(viewer, form, figures[form.pk]) for form in forms]
    mark = lambda row: row["percent_360"] if found["mark"] == "360" or row["form"].round.together else row["percent"]
    if found["from"] is not None:
        rows = [row for row in rows if mark(row) is not None and mark(row) >= found["from"]]
    if found["to"] is not None:
        rows = [row for row in rows if mark(row) is not None and mark(row) <= found["to"]]
    if found["papers"] == "back":
        rows = [row for row in rows if back_total(row["papers"]) > 0]
        rows.sort(key=lambda row: -back_total(row["papers"]))
    return rows


def team_rows(rows):
    """Per round and team: people, finished, middle mark, lowest, highest, papers sent back."""
    teams = OrderedDict()
    for row in rows:
        teams.setdefault((row["form"].round, row["form"].team_name or "No team"), []).append(row)
    found = []
    for (round, team), group in teams.items():
        if round.together:
            percents = [float(row["percent_360"]) for row in group if row["percent_360"] is not None]
        else:
            percents = [float(row["percent"]) for row in group if row["percent"] is not None and row["finished"]]
        known = [row["papers"] for row in group if row["papers"].get("known") and not row["papers"].get("nothing_checked")]
        found.append({
            "round": round, "team": team, "people": len(group), "finished": sum(row["finished"] for row in group),
            "middle": statistics.median(percents) if percents else None, "lowest": min(percents) if percents else None,
            "highest": max(percents) if percents else None, "back": sum(back_total(one) for one in known),
            "filled": sum(one["challans"] + one["agreements"] for one in known), "known": len(known)})
    return found


def checker_rows(rows):
    """Per round and senior: how many forms, the average given, so a strict and a lenient senior can be told apart."""
    seniors = OrderedDict()
    for row in rows:
        for one in row["checkers"]:
            if one["seen"] or not one["sent"]:
                seniors.setdefault((row["form"].round, one["review"].person_id), {"name": one["name"], "all": []})["all"].append(one)
    found = []
    for (round, _), senior in seniors.items():
        percents = [float(one["percent"]) for one in senior["all"] if one["percent"] is not None]
        answers = [row for one in senior["all"] if one["sent"] for row in one["review"].answers.all() if row.value]
        found.append({"round": round, "name": senior["name"], "forms": len(senior["all"]), "sent": sum(one["sent"] for one in senior["all"]),
                      "average": statistics.mean(percents) if percents else None, "lowest": min(percents) if percents else None,
                      "highest": max(percents) if percents else None,
                      "agreed": 100.0 * sum(row.agreed for row in answers) / len(answers) if answers else None,
                      "overall": sum(one["overall"] for one in senior["all"] if one["sent"])})
    return sorted(found, key=lambda row: (-row["round"].year, row["name"]))


# ---------------------------------------------------------------- Excel

def text(value):
    return ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value


def whole(value):
    return None if value is None else round(float(value))


def day(moment):
    return timezone.localtime(moment).date() if moment else None


def sheet(book, title, header, rows, first=False):
    """A sheet with bold headings and a filter. Written straight, because a file can hold fifty thousand marks."""
    made = book.active if first else book.create_sheet()
    made.title = title
    widths = []
    for number, line in enumerate([header] + rows, 1):
        made.append([float(cell) if hasattr(cell, "quantize") else text(cell) for cell in line])
        for place, cell in enumerate(line):
            if number <= 300:
                widths.extend([10] * (place + 1 - len(widths)))
                widths[place] = max(widths[place], len(str(cell if cell is not None else "")) + 2)
            if isinstance(cell, str) and cell.startswith("="):
                made.cell(number, place + 1).data_type = "s"
            elif isinstance(cell, datetime.date):
                made.cell(number, place + 1).number_format = "dd-mm-yyyy"
    for place, width in enumerate(widths, 1):
        made.column_dimensions[get_column_letter(place)].width = min(width, 40)
    excel.head_row(made)
    made.freeze_panes = "A2"
    made.auto_filter.ref = made.dimensions
    return made


TOGETHER_ABOUT = [
    ("Self", "How the person rated themselves, out of 100."),
    ("Others", "The average of everybody who evaluated the person, out of 100. They are always counted together. It shows only after the evaluation is "
               "closed, and only when enough people answered."),
    ("Difference", "Others minus Self. With a minus the others gave a lower rating."),
    ("Self and others: names", "This file never says who evaluated whom or who wrote what. Comments are in the order of the alphabet, as they were written."),
]


def about_rows(viewer, rows, filters):
    rounds = OrderedDict((row["form"].round, None) for row in rows)
    found = [("Made by", viewer.name), ("Made on", timezone.localtime().strftime("%d %b %Y, %H:%M")), ("People in this file", len(rows)),
             ("Filters", ", ".join("{}: {}".format(name, value) for name, value in filters) or "none"),
             ("Not in this file", "People taken out of an evaluation, unless that state was picked, and the appraisal of the person who made the file.")]
    for one in rounds:
        found.append(("Evaluation", "{} {}: {}. Papers from {} to {}.".format(one.name, one.year_label, one.state, one.papers_from, one.papers_until)))
    if any(round.together for round in rounds):
        found += TOGETHER_ABOUT
    if rows and all(round.together for round in rounds):
        return found + [papers_about()]
    for one in OrderedDict((row["form"].round, None) for row in rows if row["feedback"] and not row["form"].round.together):
        found.append(("Weights of the 360 mark", "{} {}: seniors {}, same level {}, below {}. A group needs at least {} colleagues.".format(
            one.name, one.year_label, one.weight_seniors, one.weight_same, one.weight_below, max(one.feedback_least, c.LEAST_GIVERS))))
    found += [
        ("Mark %", "Marks given / most marks possible, over the questions that showed, count and were marked. Blank, hidden and "
                   "does-not-apply questions are left out."),
        ("Final mark", "For each question the highest senior who marked it decides; an overall mark by the highest senior replaces them."),
        ("Common %", "Only questions that everybody gets. Use it to compare people with different questions."),
        ("Own answers %", "How the person marked themselves. It never counts."),
        ("360 %", "The seniors' final mark and the marks of the colleagues' groups, each by its weight in the evaluation. The weight of a group "
                  "without marks is left out. The final mark stays as it is."),
        ("360 groups", "Each colleague counts the same inside a group. A group with too few colleagues is put together with the other one as "
                       "\"Colleagues together\"; if they are still too few, nothing shows."),
        ("360 and names", "This file never says who wrote what. Texts are in the order of the alphabet. 360 figures are in the file only after the evaluation is closed."),
    ]
    return found + [papers_about()]


def papers_about():
    return ("Papers", "Challans and agreements filled by the person in the period, and how many of them the data team sent back at least "
                      "once. Checking began on {}. Never part of a mark.".format(papers.checking_since() or "no day yet"))


def most_checkers(rows):
    return max([len(row["checkers"]) for row in rows] or [0])


def summary_sheet(book, rows):
    seniors = most_checkers(rows)
    header = ["Year", "Evaluation", "Name", "Designation", "Team", "Level", "Groups", "Own questions", "State", "With", "Own answers sent",
              "Questions counted", "Questions that count", "Few answers", "Own answers %"]
    for number in range(1, seniors + 1):
        header += ["Senior {}".format(number), "Senior {} %".format(number)]
    header += ["Gap between seniors", "Final %", "Common %", "One overall mark", "360 %"]
    header += ["{} %".format(name) for name in c.GROUP_NAMES.values()] + ["Colleagues asked", "Colleagues sent"]
    header += ["Challans filled", "Challans sent back", "Agreements filled",
               "Agreements sent back", "Sent back %", "Papers note", "Remarks for the person", "Remarks for management", "Result opened", "Reply of the person"]
    lines = []
    for row in rows:
        form, figures = row["form"], row["papers"]
        known = figures.get("known") and not figures.get("nothing_checked")
        filled = figures["challans"] + figures["agreements"] if known else 0
        own = next((one for one in form.reviews.all() if one.step == c.PERSON_STEP), None)
        line = [form.round.year_label, form.round.name, form.name, form.designation, form.team_name, form.level_name, ", ".join(form.group_names),
                "Yes" if form.own_questions else "", form.get_state_display(), row["with"] or (form.name if row["turn"] else ""),
                day(own.sent_at) if own else None, form.counted, form.countable, "Yes" if row["few"] else "", whole(row["own"])]
        for number in range(seniors):
            one = row["checkers"][number] if number < len(row["checkers"]) else None
            line += [one["name"] if one else "", whole(one["percent"]) if one else None]
        remarks = [one["review"] for one in row["checkers"] if one["seen"] and one["sent"]]
        line += [whole(row["gap"]), whole(row["percent"]), whole(row["core"]), "Yes" if row["overall"] else "", whole(row["percent_360"])]
        line += by_group({one["group"]: whole(one["percent"]) for one in row["groups"]}) + [row["feedback"].get("asked"), row["feedback"].get("sent")]
        line += [figures["challans"], figures["challans_back"], figures["agreements"], figures["agreements_back"]] if known else [None] * 4
        line += [round(100.0 * back_total(figures) / filled) if known and filled >= c.ENOUGH_PAPERS else None,
                 "" if known else "AVNI name not set" if not figures.get("known") else "Nothing was checked in this period",
                 "\n".join("{}: {}".format(one.name, one.remark_person) for one in remarks if one.remark_person),
                 "\n".join("{}: {}".format(one.name, one.remark_office) for one in remarks if one.remark_office), day(form.seen_at), form.reply]
        lines.append(line)
    return sheet(book, "Summary", header, lines)


def by_group(values):
    """One cell for each group, in the order of the headings."""
    return [values.get(group) for group in c.GROUP_NAMES]


def feedback_lines(row):
    """360 question by question, in marks: own, the seniors' final ones, each group's average, and who is furthest from own."""
    form, result = row["form"], row["feedback"]
    if not row["groups"]:
        return []
    reviews = list(form.reviews.all())
    own = next((one for one in reviews if one.step == c.PERSON_STEP and one.state == c.SENT), None)
    mine = {one.code: one.points for one in own.answers.all()} if own else {}
    final, on_form = marks.final_marks(form, reviews), {question["code"] for question in form.questions}
    questions, lines = {question["code"]: question for question in form.feedback_questions}, []
    for one in result["questions"]:
        code, points = one["code"], one["points"]
        line = {"question": questions[code], "own": mine.get(code), "final": final[code][0] if code in final else None, "points": points, "most": one["most"],
                "groups": [(group["name"], points.get(group["group"])) for group in row["groups"]], "only_colleagues": code not in on_form, "apart": None}
        apart = [(round(float(value) - float(line["own"]), 2), name) for name, value in [("Seniors", line["final"])] + line["groups"] if value is not None and line["own"] is not None]
        if any(number for number, _ in apart):
            number, name = max(apart, key=lambda pair: abs(pair[0]))
            line["apart"] = {"number": abs(number), "higher": number > 0, "name": name, "share": abs(number) / float(one["most"])}
        lines.append(line)
    return lines


def feedback_texts(row):
    """[(heading, [texts])] of the 360 feedback, without any order that could tell whose they are."""
    result = row["feedback"]
    titles = {question["code"]: question["title"] for question in row["form"].feedback_questions}
    found = [("Goes well", result.get("good")), ("Could be better", result.get("better"))]
    return [(name, texts) for name, texts in found + [(titles[one["code"]], one["texts"]) for one in result.get("texts", [])] if texts]


def feedback_sheets(book, rows):
    """Left out of a file in which nobody has a 360 result to show."""
    rows = [row for row in rows if row["feedback"]]
    if not rows:
        return
    who = lambda row: [row["form"].round.year_label, row["form"].round.name, row["form"].name]
    sheet(book, "360 by question", ["Year", "Evaluation", "Name", "Question", "Question text", "Own marks", "Seniors' final marks"] + list(c.GROUP_NAMES.values()) + ["Out of"],
          [who(row) + [line["question"]["code"], line["question"]["title"], line["own"], line["final"]] + by_group(line["points"]) + [line["most"]]
           for row in rows for line in feedback_lines(row)])
    sheet(book, "360 texts", ["Year", "Evaluation", "Name", "Kind", "Text"],
          [who(row) + [name, one] for row in rows for name, texts in feedback_texts(row) for one in texts])


# ---------------------------------------------------------------- Excel of rounds where everybody is counted together

def together_sheets(book, rows):
    """Results, every question, and everything written. The same figures as in each person's report."""
    who = lambda row: [row["form"].round.year_label, row["form"].round.name, row["form"].name]
    results, lines, texts = [], [], []
    for row in rows:
        form, figures, found = row["form"], row["papers"], person_report.data(row["form"])
        known = figures.get("known") and not figures.get("nothing_checked")
        own = next((one for one in form.reviews.all() if one.step == c.PERSON_STEP), None)
        results.append(who(row) + [form.designation, form.team_name, form.level_name, ", ".join(form.group_names), day(own.sent_at) if own else None]
                       + list(found["index"]["numbers"]) + [found["asked"], found["sent"], "" if found["enough"] else "Too few answers" if found["closed"] else "Shows after the evaluation closes"]
                       + ([figures[name] for name in ("challans", "challans_back", "agreements", "agreements_back")] if known else [None] * 4) + [day(form.seen_at), form.reply])
        for one in (one for group in found["rated"] for one in group["rows"]):
            lines.append(who(row) + [one["code"], first(one["part"]), first(one["topic"]), first(one["title"]), first(one["own_answer"])] + list(one["numbers"]) + [float(one["most"] or 0)]
                         + ["\n".join("{}: {}".format(first(option["said"]), option["count"]) for option in one["options"]) if one["line"] else "", one["cannot_say"] if one["line"] else None, "" if one["counted"] else "Does not count in the mark"])
            texts += [who(row) + [one["code"], first(one["title"]), "Comment", side, text] for side, said in (("Self", [one["own_comment"]]), ("Others", one["comments"])) for text in said if text]
        for one in found["written"]:
            texts += [who(row) + [one["code"], first(one["title"]), "Answer", side, text] for side, said in (("Self", [first(one["own"]), one["own_comment"]]), ("Others", [first(answer) for answer in one["others"]]))
                      for text in said if text]
    head = ["Year", "Evaluation", "Name"]
    sheet(book, "Self and others", head + ["Designation", "Team", "Level", "Groups", "Own answers sent", "Self", "Others", "Difference", "Evaluators asked", "Evaluators who sent", "Note",
                                          "Challans filled", "Challans sent back", "Agreements filled", "Agreements sent back", "Result opened", "Reply of the person"], results)
    sheet(book, "Self and others by question", head + ["Question", "Part", "Topic", "Question text", "Own answer", "Self", "Others", "Difference", "Out of", "Answers of the others", "Could not say", "Note"], lines)
    sheet(book, "Comments and texts", head + ["Question", "Question text", "Kind", "From", "Text"], texts)


def first(said):
    """A text of the report in English, or as it was written."""
    return said[0]["text"] if said else ""


def words_of(question, row):
    """(answer in words, state) of one stored answer."""
    if row.not_applicable:
        return "", "Does not apply"
    if question["kind"] in c.PICK_KINDS:
        for option in question["options"]:
            if option["code"] == row.value:
                return option["en"], "Answered"
    return ("Checked" if row.value == "seen" else row.value), "Answered" if row.value else "Only a remark"


def question_rows(row):
    """Every answer and mark of one form that the viewer may read, one line each."""
    form = row["form"]
    questions = {question["code"]: (place, question) for place, question in enumerate(form.questions)}
    reviews = [(review, "The person" if review.step == c.PERSON_STEP else "Senior {}".format(review.step)) for review in row["reviews"]]
    lines = []
    for review, role in reviews:
        for answer in review.answers.all():
            if answer.code not in questions:
                continue
            place, question = questions[answer.code]
            words, state = words_of(question, answer)
            lines.append((place, review.step, [
                form.round.year_label, form.round.name, form.name, form.team_name, form.level_name, question["code"], question["part"],
                question["topic"], question["title"], c.KIND_NAMES[question["kind"]], review.name, role, words, answer.points,
                question["most"] if question["scored"] and answer.points is not None else None, state, "Yes" if answer.agreed else "", answer.note,
                day(answer.saved_at)]))
    return [line for _, _, line in sorted(lines, key=lambda one: one[:2])]


QUESTION_HEADER = ["Year", "Evaluation", "Name", "Team", "Level", "Question", "Part", "Topic", "Question text", "Type", "Given by", "Role", "Answer",
                   "Marks", "Out of", "State", "One tap Agree", "Remark", "Day"]


def with_reviews(viewer, rows):
    for row in rows:
        row["reviews"] = [one for one in access.reviews_seen(viewer, row["form"], list(row["form"].reviews.all())) if one.state == c.SENT]
    return rows


def counted_questions(form):
    return {(question["code"], question["title"]) for question in form.questions if question["scored"]}


def year_rows(rows):
    """People with more than one year in the file: final and common % side by side, and whether they compare."""
    people = OrderedDict()
    for row in rows:
        if row["percent"] is not None:
            people.setdefault(row["form"].person_id, []).append(row)
    lines = []
    for group in people.values():
        group.sort(key=lambda row: (row["form"].round.year, row["form"].round_id))
        for before, after in zip(group, group[1:]):
            same = counted_questions(before["form"]) == counted_questions(after["form"])
            last = lambda row: next((one["name"] for one in reversed(row["checkers"]) if one["sent"]), "")
            lines.append([after["form"].name, before["form"].round.year_label, whole(before["percent"]), whole(before["core"]),
                          after["form"].round.year_label, whole(after["percent"]), whole(after["core"]),
                          whole(after["core"]) - whole(before["core"]) if after["core"] is not None and before["core"] is not None else None,
                          "Yes" if same else "No", "Yes" if last(before) == last(after) else "No", whole(before["percent_360"]), whole(after["percent_360"])])
    return lines


def senior_sheets(book, rows):
    sheet(book, "Seniors", ["Year", "Evaluation", "Senior", "Forms", "Sent", "Average % given", "Lowest %", "Highest %", "Marks by one tap Agree %", "One overall mark"],
          [[row["round"].year_label, row["round"].name, row["name"], row["forms"], row["sent"], whole(row["average"]), whole(row["lowest"]),
            whole(row["highest"]), whole(row["agreed"]), row["overall"]] for row in checker_rows(rows)])
    sheet(book, "Year to year", ["Name", "Year before", "Final %", "Common %", "Year after", "Final % after", "Common % after", "Change in common %",
                                 "Same questions", "Same last senior", "360 %", "360 % after"], year_rows(rows))


def workbook(viewer, rows, filters):
    """(file name, bytes) of the full report."""
    with_reviews(viewer, rows)
    together, stepwise = [row for row in rows if row["form"].round.together], [row for row in rows if not row["form"].round.together]
    book = openpyxl.Workbook()
    sheet(book, "About", ["What", "Text"], about_rows(viewer, rows, filters), first=True)
    if together:
        together_sheets(book, together)
    if stepwise or not together:
        summary_sheet(book, stepwise)
        sheet(book, "Marks by question", QUESTION_HEADER, [line for row in stepwise for line in question_rows(row)])
        feedback_sheets(book, stepwise)
    middle = ["Own answers sent", "Middle of Others"] if together and not stepwise else ["Finished", "Middle final %"]
    sheet(book, "Teams", ["Year", "Evaluation", "Team", "People"] + middle + ["Lowest %", "Highest %", "Papers filled", "Papers sent back",
                          "People with known papers"],
          [[row["round"].year_label, row["round"].name, row["team"], row["people"], row["finished"], whole(row["middle"]), whole(row["lowest"]),
            whole(row["highest"]), row["filled"], row["back"], row["known"]] for row in team_rows(rows)])
    if stepwise or not together:
        senior_sheets(book, stepwise)
    sheet(book, "Still open", ["Year", "Evaluation", "Name", "Team", "Waiting for", "Step", "Since", "Reminders"],
          [[row["form"].round.year_label, row["form"].round.name, row["form"].name, row["form"].team_name, row["turn"].name,
            "Own answers" if row["turn"].step == c.PERSON_STEP else "Senior {}".format(row["turn"].step), since(row), row["turn"].reminders]
           for row in rows if row["turn"] and row["form"].round.is_open])
    return "staff-appraisal-{}.xlsx".format(timezone.localdate().isoformat()), excel.saved(book)


def since(row):
    sent = [one.sent_at for one in row["form"].reviews.all() if one.sent_at and one.step < row["turn"].step]
    return day(max(sent) if sent else row["form"].round.started_at)


def compared(viewer, row):
    """One form question by question: the person's answer, each senior's mark, the mark that counts."""
    form = row["form"]
    with_reviews(viewer, [row])
    reviews = row["reviews"]
    final = marks.final_marks(form, list(form.reviews.all())) if row["final_shown"] else {}
    steps = [review for review in reviews if review.step > c.PERSON_STEP]
    for review in steps:
        review.office_remark = review.remark_office if access.reads_office_remark(viewer, list(form.reviews.all()), review) else ""
    own = next((review for review in reviews if review.step == c.PERSON_STEP), None)
    answers = {review.pk: {one.code: one for one in review.answers.all()} for review in reviews}
    lines = []
    for question in form.questions:
        code = question["code"]
        mine = answers[own.pk].get(code) if own else None
        cells = []
        for review in steps:
            given = answers[review.pk].get(code)
            words, state = words_of(question, given) if given else ("", "")
            cells.append({"words": words or (state if given else ""), "points": given.points if given else None, "note": given.note if given else "",
                          "agreed": bool(given and given.agreed), "name": review.name})
        if mine is None and not any(answers[review.pk].get(code) for review in steps):
            continue
        words, state = words_of(question, mine) if mine else ("", "")
        lines.append({"question": question, "own": words or (state if mine else "") or ("No answer" if own and question["asked"] != c.CHECKERS_ONLY else ""), "cells": cells,
                      "final": final[code][0] if code in final and question["scored"] else None})
    return {"lines": lines, "steps": steps, "own": own}


def one_workbook(viewer, row):
    """(file name, bytes) for one person."""
    found = compared(viewer, row)
    form = row["form"]
    book = openpyxl.Workbook()
    sheet(book, "About", ["What", "Text"], about_rows(viewer, [row], []), first=True)
    name = "appraisal-{}-{}.xlsx".format(form.round.year_label, form.pk)
    if form.round.together:
        together_sheets(book, [row])
        return name, excel.saved(book)
    summary_sheet(book, [row])
    header = ["Question", "Topic", "Question text", "Own answer"]
    for review in found["steps"]:
        header += [review.name, "Marks of {}".format(review.name), "Remark of {}".format(review.name)]
    lines = []
    for line in found["lines"]:
        cells = [line["question"]["code"], line["question"]["topic"], line["question"]["title"], line["own"]]
        for cell in line["cells"]:
            cells += [cell["words"], cell["points"], cell["note"]]
        lines.append(cells + [line["final"], line["question"]["most"] if line["final"] is not None else None])
    sheet(book, "Questions", header + ["Final marks", "Out of"], lines)
    feedback_sheets(book, [row])
    return name, excel.saved(book)
