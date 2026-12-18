"""Custom map filters: the conditions an admin writes in plain words, turned into what the app evaluates.

A legend row's "when" text is one condition per line, and a house must meet every line:

    form "Toilet (old form)" is filled
    "Whether toilet is Completed?" is not "Yes"
    "Date of agreement" is more than 30 days ago

Nothing is worked out here. Each line is only checked against the cached AVNI forms and the
preset (does the question exist, is that one of its answers, does the form have that stage) and
written down as a small dictionary. The phone evaluates those against its own AVNI data, so a
custom filter is as current as the worker's last sync, the same as every other map filter.

The text is compiled whenever the payload is built rather than stored compiled: a stage or a form
renamed later would otherwise leave a stored rule pointing at nothing. A filter with a row that no
longer reads is left out whole and reported in the admin, never sent half-working.
"""

import datetime
import difflib
import logging
import re
from collections import OrderedDict

from django.db.models import Q

from avni.models import AvniFollowUpRule, AvniFormQuestion, AvniRuleFilter

logger = logging.getLogger(__name__)

# The states the app gives a follow-up besides the rule's own two labels (gis/followUps.js).
FOLLOW_UP_STATES = ("Follow-up overdue", "Follow-up due", "Follow-up needed", "Waiting for next cycle")

QUOTED = re.compile(r'"([^"]*)"')
CURLY_QUOTES = dict.fromkeys(map(ord, u"\u201c\u201d\u201e\u201f"), u'"')
NUMBER = r"(-?\d+(?:\.\d+)?)"
DAYS = r"(\d+)"
DATE = r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4})"
LIST = r"@(?:\s*(?:,|or)\s*@)*"

SUBJECTS = (
    ("form", re.compile(r"^form @(?: |$)")),
    ("stage", re.compile(r"^stage of @(?: |$)")),
    ("follow_up", re.compile(r"^follow[- ]?up @(?: |$)")),
    ("question", re.compile(r"^@(?: |$)")),
)

DATE_COMPARISONS = (
    ("before", re.compile(r"^before " + DATE + "$")),
    ("after", re.compile(r"^after " + DATE + "$")),
    ("within_days", re.compile(r"^in the last " + DAYS + " days?$")),
    ("older_days", re.compile(r"^more than " + DAYS + " days? ago$")),
)

NUMBER_COMPARISONS = (
    ("gte", re.compile(r"^(?:is )?(?:at least|>=) ?" + NUMBER + "$")),
    ("lte", re.compile(r"^(?:is )?(?:at most|<=) ?" + NUMBER + "$")),
    ("gt", re.compile(r"^(?:is )?(?:more than|greater than|>) ?" + NUMBER + "$")),
    ("lt", re.compile(r"^(?:is )?(?:less than|<) ?" + NUMBER + "$")),
    ("eq", re.compile(r"^(?:is equal to|equals|is|=) ?" + NUMBER + "$")),
)

MEMBERSHIP = (
    ("not_in", re.compile(r"^is not one of (" + LIST + ")$")),
    ("in", re.compile(r"^is one of (" + LIST + ")$")),
    ("not_in", re.compile(r"^is not (@)$")),
    ("in", re.compile(r"^is (@)$")),
)

# Answers that can be compared with "is": a coded answer by its name, or text as typed. Any other
# kind (a photo, a location, a linked subject) can only be asked whether it was answered.
COMPARABLE = ("Coded", "Text", "Notes", "Id", "PhoneNumber")

HELP = (
    'Write one condition per line, for example: "Question" is "Answer"  |  form "Form name" is filled  |  '
    'stage of "Form name" has reached "Stage"  |  follow-up "Name" is "State"  |  "Date question" is more than 30 days ago'
)


class RuleError(ValueError):
    """A condition that cannot be read, said in words the admin can act on."""


def quoted(names):
    return ", ".join(names)


def squeezed(text):
    return re.sub(r"\s+", "", text or "").lower()


def same(left, right):
    return (left or "").strip().lower() == (right or "").strip().lower()


def canonical(wanted, known, what, owner):
    """Each wanted name as the known list spells it, or a RuleError that lists what is known.

    Capitals and spacing do not count: AVNI writes "Completed ?" in one place and "Completed?" in another.
    """
    found = []
    for name in wanted:
        match = next((one for one in known if same(one, name)), None)
        if match is None:
            match = next((one for one in known if squeezed(one) == squeezed(name)), None)
        if match is None:
            raise RuleError('"{}" is not {} of "{}". It has: {}.'.format(name, what, owner, quoted(known)))
        found.append(match)
    return found


def parse_date(text):
    parts = [int(part) for part in re.split(r"[-/]", text)]
    # A four-digit first part is the year (2026-04-01); otherwise the day comes first (01-04-2026).
    year, month, day = parts if len(re.split(r"[-/]", text)[0]) == 4 else reversed(parts)
    try:
        return datetime.date(year, month, day).isoformat()
    except ValueError:
        raise RuleError("{} is not a date that exists. Write dates as 2026-04-01 or 01-04-2026.".format(text))


def parse_number(text):
    return float(text) if "." in text else int(text)


def date_comparison(words):
    """(op, value) for 'before 2026-04-01', 'in the last 30 days', ... or None."""
    for op, pattern in DATE_COMPARISONS:
        match = pattern.match(words)
        if not match:
            continue
        if op in ("before", "after"):
            return op, parse_date(match.group(1))
        days = int(match.group(1))
        if days < 1:
            raise RuleError("Give a number of days of at least 1.")
        return op, days
    return None


class Context(object):
    """What a rule may refer to in one preset, looked up once however many rows are compiled."""

    def __init__(self, preset):
        self.preset = preset
        self._items = None
        self._follow_ups = None
        self._questions = {}

    @property
    def items(self):
        if self._items is None:
            self._items = list(
                self.preset.items.select_related("mapping", "mapping__form").prefetch_related("stages").order_by("order", "id"))
        return self._items

    @property
    def follow_ups(self):
        if self._follow_ups is None:
            self._follow_ups = list(AvniFollowUpRule.objects.filter(item__preset=self.preset, is_active=True).order_by("id"))
        return self._follow_ups

    def item(self, name):
        """The preset form called this: by its label on the map first, then by its AVNI names."""

        def names_of(item):
            mapping = item.mapping
            # A programme's name only means its enrolment form; its visits are named by encounter type.
            return [mapping.encounter_type or mapping.program, mapping.form.name, item.filter_id]

        for matches in (lambda item: same(item.display_label, name),
                        lambda item: any(same(one, name) for one in names_of(item))):
            found = [item for item in self.items if matches(item)]
            if len(found) == 1:
                return found[0]
            if len(found) > 1:
                raise RuleError('"{}" names {} forms of this preset. Use one of: {}.'.format(
                    name, len(found), quoted(item.filter_id for item in found)))
        raise RuleError('No form in this preset is called "{}". Its forms are: {}.'.format(
            name, quoted(item.display_label for item in self.items)))

    def stages(self, item):
        return sorted(item.stages.all(), key=lambda stage: (stage.order, stage.id))

    def follow_up(self, name):
        found = [rule for rule in self.follow_ups if same(rule.label, name)]
        if not found:
            raise RuleError('No follow-up in this preset is called "{}". It has: {}.'.format(
                name, quoted(rule.label for rule in self.follow_ups) or "none"))
        return found[0]

    def question(self, name):
        key = name.strip().lower()
        if key not in self._questions:
            self._questions[key] = self._find_question(name)
        return self._questions[key]

    def _find_question(self, name):
        active = AvniFormQuestion.objects.filter(is_active=True, form__is_active=True).select_related("form")
        rows = list(active.filter(concept_name__iexact=name.strip()))
        if not rows:
            rows = list(active.filter(question_name__iexact=name.strip()))
        if not rows:
            rows = self._find_loosely(name, active)
        concepts = OrderedDict((row.concept_uuid, row.concept_name) for row in rows)
        if len(concepts) > 1:
            raise RuleError('"{}" is the name of {} different questions. Use the concept name instead: {}.'.format(
                name, len(concepts), quoted(concepts.values())))
        top_level = [row for row in rows if not row.parent_uuid]
        if not top_level:
            raise RuleError('"{}" sits inside a question group, which the map cannot read yet.'.format(name))
        self._check_readable(name, top_level)
        answers = []
        for row in top_level:
            for answer in row.answers or []:
                if answer not in answers:
                    answers.append(answer)
        first = top_level[0]
        return {"uuid": first.concept_uuid, "name": first.concept_name, "data_type": first.data_type, "answers": answers}

    def _find_loosely(self, name, active):
        """AVNI names differ in spacing ("Completed ?" and "Completed?"), so spaces are not held against a name."""
        names = set()
        for pair in active.values_list("concept_name", "question_name"):
            names.update(one for one in pair if one)
        wanted = squeezed(name)
        exact = [one for one in names if squeezed(one) == wanted]
        if exact:
            return list(active.filter(Q(concept_name__in=exact) | Q(question_name__in=exact)))
        close = difflib.get_close_matches(name.strip().lower(), sorted(one.lower() for one in names), n=3, cutoff=0.75)
        spelled = sorted(one for one in names if one.lower() in close)
        hint = " Did you mean: {}?".format(quoted('"{}"'.format(one) for one in spelled)) if spelled else ""
        raise RuleError('No question is called "{}". Use the question or concept name as on the AVNI form.{}'.format(name, hint))

    def _check_readable(self, name, rows):
        """The phone reads a house's own registration and the visits of the preset's household forms, nothing else."""
        member_types = {item.mapping.subject_type for item in self.items if item.rollup == "member"}
        household_types = {item.mapping.subject_type for item in self.items if item.rollup != "member"}
        household_forms = {item.mapping.form_id for item in self.items if item.rollup != "member"}
        member_forms = {item.mapping.form_id for item in self.items if item.rollup == "member"}
        asked_of_members = False
        for row in rows:
            form = row.form
            if form.id in household_forms:
                return
            if form.form_type == "IndividualProfile":
                # A registration is read on the map of its own subject type, which the preset must serve.
                subject_types = set(form.mappings.filter(is_active=True).values_list("subject_type", flat=True))
                if subject_types & household_types:
                    return
                if subject_types and subject_types <= member_types:
                    asked_of_members = True
            elif form.id in member_forms:
                asked_of_members = True
        if asked_of_members:
            raise RuleError('"{}" is asked of each member, not of the household. A custom filter reads household answers only.'.format(name))
        raise RuleError(
            '"{}" is on {}, which this preset does not carry, so the phone never reads it. Add that form to the '
            'preset first (switch "offer as a filter" off to keep it out of the list).'.format(
                name, quoted(sorted({row.form.name for row in rows}))))


def form_condition(context, name, words):
    item = context.item(name)
    if words in ("is filled", "filled"):
        return {"type": "form", "form_id": item.filter_id, "op": "filled"}
    if words in ("is not filled", "not filled"):
        return {"type": "form", "form_id": item.filter_id, "op": "not_filled"}
    when = date_comparison(re.sub(r"^(?:is |was )?filled ", "", words)) if "filled " in words else None
    if when:
        return {"type": "form_date", "form_id": item.filter_id, "op": when[0], "value": when[1]}
    raise RuleError('After a form write "is filled", "is not filled", "filled before 2026-04-01", '
                    '"filled after 2026-04-01", "filled in the last 30 days" or "filled more than 30 days ago".')


def membership(words, values):
    """(op, the quoted values) for is / is not / is one of / is not one of, or None."""
    for op, pattern in MEMBERSHIP:
        if pattern.match(words):
            return op, values
    return None


def stage_condition(context, name, words, values):
    item = context.item(name)
    stages = context.stages(item)
    if not stages:
        raise RuleError('"{}" has no stages. Add them on its preset form first.'.format(item.display_label))
    labels = [stage.label for stage in stages]
    reached = re.match(r"^has (not )?reached @$", words)
    if reached:
        label = canonical(values, labels, "a stage", item.display_label)[0]
        if next(stage for stage in stages if stage.label == label).kind == "cancelled":
            raise RuleError('"{}" is a cancelled stage; write: stage of "{}" is "{}".'.format(label, name, label))
        return {"type": "stage", "form_id": item.filter_id, "op": "not_reached" if reached.group(1) else "reached", "stages": [label]}
    member = membership(words, values)
    if member:
        return {"type": "stage", "form_id": item.filter_id, "op": member[0],
                "stages": canonical(member[1], labels, "a stage", item.display_label)}
    raise RuleError('After a stage write: is "Stage", is one of "A", "B", has reached "Stage" or has not reached "Stage".')


def follow_up_condition(context, name, words, values):
    rule = context.follow_up(name)
    member = membership(words, values)
    if not member:
        raise RuleError('After a follow-up write: is "State", is not "State" or is one of "A", "B".')
    states = [rule.stop_label, rule.done_label] + list(FOLLOW_UP_STATES)
    return {"type": "follow_up", "rule_id": "followup:{}".format(rule.id), "op": member[0],
            "states": canonical(member[1], states, "a state", rule.label)}


def question_condition(context, name, words, values):
    question = context.question(name)
    base = {"concept_uuid": question["uuid"], "concept_name": question["name"]}
    data_type = question["data_type"]
    if words in ("is answered", "is not answered"):
        return dict(base, type="answer", op="answered" if words == "is answered" else "unanswered", answers=[])
    when = date_comparison(re.sub(r"^is ", "", words))
    if when:
        if data_type not in ("Date", "DateTime"):
            raise RuleError('"{}" is not a date question (it is {}).'.format(name, data_type))
        return dict(base, type="date", op=when[0], value=when[1])
    for op, pattern in NUMBER_COMPARISONS:
        match = pattern.match(words)
        if match:
            if data_type != "Numeric":
                raise RuleError('"{}" is not a number question (it is {}).'.format(name, data_type))
            return dict(base, type="number", op=op, value=parse_number(match.group(1)))
    member = membership(words, values)
    if member:
        if data_type == "Numeric":
            raise RuleError('"{}" is a number: write it without quotes, e.g. is 5 or is more than 5.'.format(name))
        if data_type in ("Date", "DateTime"):
            raise RuleError('"{}" is a date: write is before 2026-04-01, is after 2026-04-01, '
                            'is in the last 30 days or is more than 30 days ago.'.format(name))
        if data_type not in COMPARABLE:
            raise RuleError('"{}" is a {} question; it can only be checked with is answered or is not answered.'.format(
                name, data_type))
        answers = member[1]
        if data_type == "Coded":
            answers = canonical(answers, question["answers"], "an answer", name)
        return dict(base, type="answer", op=member[0], answers=answers)
    raise RuleError('After a question write: is "Answer", is not "Answer", is one of "A", "B", is answered, '
                    'is not answered, or a comparison such as is more than 5 or is before 2026-04-01.')


def compile_line(line, context):
    if line.count('"') % 2:
        raise RuleError('A quote is left open. Names and answers go inside "double quotes".')
    values = QUOTED.findall(line)
    if "@" in QUOTED.sub("", line):
        raise RuleError('"@" can only be used inside quotes.')
    if any(not value.strip() for value in values):
        raise RuleError('Empty quotes "" name nothing. Put the name or answer between them.')
    skeleton = re.sub(r"\s+", " ", QUOTED.sub("@", line)).strip().lower()
    for kind, pattern in SUBJECTS:
        subject = pattern.match(skeleton)
        if not subject:
            continue
        words = skeleton[subject.end():].strip()
        name, rest = values[0], values[1:]
        if kind == "form":
            return form_condition(context, name, words)
        if kind == "stage":
            return stage_condition(context, name, words, rest)
        if kind == "follow_up":
            return follow_up_condition(context, name, words, rest)
        return question_condition(context, name, words, rest)
    raise RuleError("This line is not a condition. " + HELP)


def compile_rule(text, preset, context=None):
    """The conditions of one legend row. Blank text is no conditions: every house matches."""
    context = context or Context(preset)
    conditions = []
    for number, raw in enumerate((text or "").translate(CURLY_QUOTES).splitlines(), start=1):
        line = re.sub(r"^and\s+", "", raw.strip(), flags=re.IGNORECASE)
        if not line or line.startswith("#"):
            continue
        try:
            conditions.append(compile_line(line, context))
        except RuleError as problem:
            raise RuleError("Line {}: {}".format(number, problem))
    return conditions


def compiled_rows(rule_filter, context):
    """([row dictionaries], [problems]) for one filter."""
    rows, problems = [], []
    for row in rule_filter.rows.all():
        try:
            rows.append({"label": row.label, "color": row.color, "all": compile_rule(row.when, context.preset, context)})
        except RuleError as problem:
            problems.append('Legend row "{}": {}'.format(row.label, problem))
    if not rows and not problems:
        problems.append("It has no legend rows yet.")
    return rows, problems


def problems_of(rule_filter, context=None):
    """Why this filter is not being sent to the phones, in words for the admin; empty when it is."""
    return compiled_rows(rule_filter, context or Context(rule_filter.preset))[1]


def rule_filters_of(preset):
    """The custom filters of a preset, each with its legend rows in the order they are tried."""
    context = Context(preset)
    sent = []
    for rule_filter in AvniRuleFilter.objects.filter(preset=preset, is_active=True).prefetch_related("rows").order_by("id"):
        rows, problems = compiled_rows(rule_filter, context)
        if problems:
            logger.warning("Custom map filter %s (%s) is not sent: %s", rule_filter.id, rule_filter.label, " | ".join(problems))
            continue
        sent.append({"id": "rule:{}".format(rule_filter.id), "label": rule_filter.label, "rows": rows})
    return sent
