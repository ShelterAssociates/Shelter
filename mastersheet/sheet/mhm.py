"""Menstrual hygiene (MHM) figures of a slum, per household and per member, from the AVNI survey tables.

Every follow-up visit is read from survey.Record, not from graphs.MemberEncounterData: that table keeps only one
encounter per member and programme, so it cannot tell how many follow-ups were made or what each one answered.

The cup rule is the team's (docs/menstrual-cup-follow-up.md): two "Yes" answers in a row finish the follow-up,
three "No" answers in total mean the cup is taken back. The numbers and labels come from the active cup
follow-up rule in the AVNI admin when there is one.
"""

import datetime
from collections import defaultdict

from mastersheet.sheet import visits

MEMBER = "Family Member"
PROGRAM = "Menstrual hygiene"
FOLLOW_UP = "Menstrual hygiene Follow-up"
PRE = "MHM Pre Impact Assessment"
POST = "MHM Post Impact Assessment"
CUP_QUESTION = "Did you use cup in the previous menstruation?"
CUP_GIVEN = "Date of menstrual cup giving"
QUESTIONS = (CUP_QUESTION, CUP_GIVEN)
OVERDUE_DAYS = 35

TAKE_BACK = "Take cup back"
OVERDUE = "Follow-up overdue"
NEEDED = "Follow-up needed"
DONE = "Done - using"
# Most urgent first: a house shows its most urgent member.
URGENCY = (TAKE_BACK, OVERDUE, NEEDED, DONE)


class Rule(object):
    def __init__(self, done_after=2, stop_after=3, stop_label=TAKE_BACK, done_label=DONE, positive=("Yes",)):
        self.done_after = done_after or 2
        self.stop_after = stop_after or 3
        self.stop_label = stop_label or TAKE_BACK
        self.done_label = done_label or DONE
        self.positive = tuple(positive or ("Yes",))


def active_rule():
    """The cup rule set in Shelter admin -> Avni -> Follow-up rules, else the documented defaults."""
    try:
        from avni.models import AvniFollowUpRule
        found = AvniFollowUpRule.objects.filter(is_active=True, label__icontains="cup").order_by("id").first()
    except Exception:  # the AVNI tables may be missing on a fresh database
        found = None
    if found is None:
        return Rule()
    return Rule(found.done_after, found.stop_after, found.stop_label, found.done_label, found.positive_answers)


def verdict(answers, rule):
    """'done', 'stop' or None for a member's follow-up answers in date order (blanks skipped)."""
    run = refusals = 0
    for answer in answers:
        if answer in (None, ""):
            continue
        if answer in rule.positive:
            run += 1
        else:
            run = 0
            refusals += 1
        if run >= rule.done_after:
            return "done"
        if refusals >= rule.stop_after:
            return "stop"
    return None


def member_status(cup_given, followups, rule, today=None):
    """The cup status of one member. `followups` are (day, answer) pairs; `cup_given` a day or None.

    Members who were never given a cup and never followed up are not counted (empty status)."""
    followups = sorted((f for f in followups if f[0]), key=lambda f: f[0])
    if not cup_given and not followups:
        return ""
    found = verdict([answer for _, answer in followups], rule)
    if found == "stop":
        return rule.stop_label
    if found == "done":
        return rule.done_label
    last = followups[-1][0] if followups else cup_given
    today = today or datetime.date.today()
    if last and (today - last).days > OVERDUE_DAYS:
        return OVERDUE
    return NEEDED


def most_urgent(statuses, rule):
    order = {label: i for i, label in enumerate((rule.stop_label, OVERDUE, NEEDED, rule.done_label))}
    found = [status for status in statuses if status in order]
    return min(found, key=lambda status: order[status]) if found else ""


def as_day(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return datetime.datetime.strptime(value[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def members_of(slum_id, today=None, rule=None):
    """{member uuid: facts} for every member with an MHM enrolment or visit in the slum's current data."""
    rule = rule or active_rule()
    records = visits.live(slum_id, subject_type=MEMBER, program=PROGRAM)
    enrolments = [row for row in records if row["kind"] == "enrolment"]
    found = visits.answers([row["id"] for row in records if row["kind"] in ("enrolment", "program_encounter")],
                           QUESTIONS)
    members = defaultdict(lambda: {
        "house": None, "enrolled": False, "exited": False, "cup_given": None, "followups": [], "pre": 0, "post": 0,
    })
    for row in enrolments:
        if row["cancel_datetime"] is not None:
            continue
        member = members[row["subject_external_id"]]
        member["house"] = member["house"] or row["house"]
        member["enrolled"] = True
        member["exited"] = member["exited"] or row["exit_datetime"] is not None
        given = as_day(visits.first(found[row["id"]].get(CUP_GIVEN, [])))
        if given and (member["cup_given"] is None or given < member["cup_given"]):
            member["cup_given"] = given
    for row in visits.done([row for row in records if row["kind"] == "program_encounter"]):
        member = members[row["subject_external_id"]]
        member["house"] = member["house"] or row["house"]
        kind = row["encounter_type"] or ""
        if kind.startswith(FOLLOW_UP):
            member["followups"].append(
                (visits.visit_day(row["record_datetime"]), visits.first(found[row["id"]].get(CUP_QUESTION, []))))
        elif kind == PRE:
            member["pre"] += 1
        elif kind == POST:
            member["post"] += 1
    for member in members.values():
        member["followups"].sort(key=lambda f: f[0])
        member["status"] = member_status(member["cup_given"], member["followups"], rule, today)
        answered = [answer for _, answer in member["followups"] if answer not in (None, "")]
        member["last_answer"] = answered[-1] if answered else ""
        member["last_followup"] = member["followups"][-1][0] if member["followups"] else None
    return dict(members)


def impact(pre, post):
    if pre and post:
        return "Pre and post"
    if pre:
        return "Pre only"
    if post:
        return "Post only"
    return ""


def by_house(members, rule=None):
    """{house: MHM columns of the household row} from members_of()."""
    rule = rule or Rule()
    houses = defaultdict(list)
    for member in members.values():
        if member["house"]:
            houses[member["house"]].append(member)
    found = {}
    for house, people in houses.items():
        statuses = [person["status"] for person in people]
        answers = [person["last_answer"] for person in people if person["last_answer"]]
        last = max((person["last_followup"] for person in people if person["last_followup"]), default=None)
        yes = sum(1 for answer in answers if answer in rule.positive)
        found[house] = {
            "mhm_enrolled": sum(1 for p in people if p["enrolled"] and not p["exited"]) or "",
            "mhm_exited": sum(1 for p in people if p["exited"]) or "",
            "mhm_cup_given": sum(1 for p in people if p["cup_given"]) or "",
            "mhm_first_cup": min((p["cup_given"] for p in people if p["cup_given"]), default=None),
            "mhm_followups": sum(len(p["followups"]) for p in people) or "",
            "mhm_last_followup": last,
            "mhm_last_answers": "{} Yes, {} No".format(yes, len(answers) - yes) if answers else "",
            "mhm_cup_status": most_urgent(statuses, rule),
            "mhm_take_back": statuses.count(rule.stop_label) or "",
            "mhm_overdue": statuses.count(OVERDUE) or "",
            "mhm_done": statuses.count(rule.done_label) or "",
            "mhm_impact": impact(sum(p["pre"] for p in people), sum(p["post"] for p in people)),
        }
    return found
