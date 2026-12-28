"""From what the user asked for on one household entry to the exact changes, hard errors and warnings.

Used for every program-encounter form the desk corrects (see entries.PROFILES): tracking, daily reporting,
the family factsheet. The profile in the context gives the label and the checks.


Pure, like challan_plan. `wanted` is {"set": {concept: value}, "clear": [concept]}: only the answers named are
touched. The form's lock and history fields are moved along by avni_console.services.locks and logged as automatic.
"""

from datetime import datetime, timedelta, timezone

from dateutil import parser

from avni_console.services import locks, payload, values
from sanitation_desk.services import days, live, old_date, tracking, visibility
from sanitation_desk.services.challan_plan import RECENT_HOURS, Plan

PHONE_LINE = "The field team will not be able to save this entry in the app until this is corrected."


def build(fetched, wanted, context):
    number = context.get("household_number") or ""
    profile = context.get("profile")
    label, noun = (profile.label, profile.noun) if profile else ("Tracking", "tracking entry")
    rules = profile.rules if profile else None
    plan = Plan(fetched)
    plan.label = "{}, house {}".format(label, number or fetched.get("Subject ID") or "")
    household = str(fetched.get("Subject ID") or "")
    if fetched.get("Voided"):
        plan.errors.append("This {} is voided in AVNI.".format(noun))
        return plan
    if fetched.get("Cancel date time"):
        plan.errors.append("This {} was cancelled in AVNI.".format(noun))
        return plan
    if not fetched.get("Encounter date time"):
        plan.errors.append("This {} is only scheduled in AVNI; it has not been filled yet.".format(noun))
        return plan

    form = context["form"]
    questions = {row["name"]: row for row in tracking.questions(form)}
    question_map = payload.QuestionMap(form)
    by_name = question_map.questions
    # The entry goes back whole. An answer inside a group that the form cache cannot name would be sent under
    # its uuid, which AVNI does not take, so such an entry is not written until the cache knows the question.
    for group, value in (fetched.get("observations") or {}).items():
        for key in (value if isinstance(value, dict) else ()):
            if key not in question_map.name_by_concept_uuid and key not in by_name:
                plan.errors.append("This entry holds an answer in “{}” that the form cache cannot name ({}). Refresh the AVNI "
                                   "form cache, then open it again.".format(group, key))
    if old_date.asks(wanted):       # "allow old-date corrections": the flag alone, read-only for the field team
        if not plan.errors:
            old_date.build(plan, fetched, wanted, context)
        if not plan.is_empty:
            plan.household_uuids = [household] if household else []
            plan.household_numbers = [number] if number else []
            recently_changed(plan, fetched, context)
        return plan
    asked = {}
    for concept, raw in (wanted.get("set") or {}).items():
        row = questions.get(concept)
        if row is None or not row["editable"]:
            plan.errors.append("{} cannot be changed on the desk.".format(concept))
            continue
        if isinstance(raw, list):
            if not (row["type"] == "Coded" and row["multi"]):
                plan.errors.append("{} takes one answer, not a list.".format(concept))
                continue
            if not raw:
                continue        # nothing ticked changes nothing; a mandatory answer is never emptied this way
        if row["type"] == "Date":
            day = days.strict_day(raw)
            if day is None:
                plan.errors.append("{}: '{}' is not a date. Write it as DD-MM-YYYY.".format(concept, raw))
                continue
            raw = day.isoformat()
        try:
            value = values.coerce(raw, by_name[concept])
        except values.CellError as exc:
            plan.errors.append("{}: {}".format(concept, exc))
            continue
        if value is values.CLEAR:
            plan.errors.append("{}: “{}” cannot be written as an answer. To remove the answer, tick “remove value”.".format(concept, raw))
            continue
        if value is values.NO_CHANGE:
            continue        # an empty value changes nothing; removing is asked for by name in "clear"
        if isinstance(value, list):
            value = [answer for index, answer in enumerate(value) if answer not in value[:index]]
        asked[concept] = value
    # Mandatory means mandatory while the app shows the question. What the entry would hold after the answers
    # being set decides that, so "status back to under construction, remove the cancellation date" is one save.
    removing = [concept for concept in wanted.get("clear") or () if (questions.get(concept) or {}).get("editable")]
    tentative = flat_values(form, fetched, questions)
    tentative.update(asked)
    tentative.update((concept, None) for concept in removing)       # judged on what the entry would hold in the end
    mark_groups(question_map, fetched, questions, tentative)
    hidden_then = visibility.hidden(profile, form, tentative)
    removed_hidden = []
    for concept in wanted.get("clear") or ():
        row = questions.get(concept)
        if row is None or not row["editable"]:
            plan.errors.append("{} cannot be changed on the desk.".format(concept))
        elif row["mandatory"] and concept not in hidden_then:
            plan.errors.append("{} is mandatory while the app shows it: it can be changed, not removed.".format(concept))
        else:
            asked[concept] = values.CLEAR
            if row["mandatory"]:
                removed_hidden.append(concept)
    if plan.errors:
        return plan

    current = payload.current_values(form, fetched, list(asked))
    for concept in list(asked):       # a day already held in the app's stored form is not a change
        if questions[concept]["type"] == "Date" and asked[concept] is not values.CLEAR and current.get(concept) is not None \
                and days.same_day(current[concept], asked[concept]):
            del asked[concept]
    changes = payload.real_changes(form, fetched, asked)
    if not changes:
        return plan
    merged = locks.sync_lock_fields(form, fetched, changes, plan.record_uuid, today=context.get("today"))
    before = payload.current_values(form, fetched, list(merged))
    for concept, value in merged.items():
        cleared = value is values.CLEAR
        plan.changes[concept] = None if cleared else value
        plan.field(concept, shown(before.get(concept), questions.get(concept)), None if cleared else shown(value, questions.get(concept)),
                   "clear" if cleared else "set", automatic=concept not in changes)
    moved = [concept for concept in merged if concept not in changes]
    if moved:
        plan.notes.append("The form's lock fields are moved along with this correction ({}), so the app accepts the entry "
                          "and keeps it locked for the field team.".format(", ".join(sorted(moved))))
    plan.household_uuids = [household] if household else []
    plan.household_numbers = [number] if number else []

    after = flat_values(form, fetched, questions)
    after.update(plan.changes)
    mark_groups(question_map, fetched, questions, after)
    touched = list(changes) + [question_map.parent_of[name] for name in changes if name in question_map.parent_of]
    for code, text in (rules(after, touched, context.get("today")) if rules else ()):
        plan.warn(code, text, household=household, blocks_phone=True)
    hidden_after = visibility.hidden(profile, form, after)
    # A mandatory question this save brings into view (or empties) that has no answer: the app will not save the entry.
    before_values = flat_values(form, fetched, questions)
    mark_groups(question_map, fetched, questions, before_values)
    hidden_before = visibility.hidden(profile, form, before_values)
    for name, row in questions.items():
        if not (row["mandatory"] and row["editable"]) or row["type"] == "QuestionGroup" or name in hidden_after:
            continue
        if visibility.present(after.get(name)):
            continue
        if any(warning["text"].startswith(name + " ") for warning in plan.warnings):
            continue       # the form's own check already says it
        if name in hidden_before or visibility.present(before_values.get(name)):
            plan.warn("M1", "{} is mandatory while the app shows it, and after this change it is shown and empty. "
                            "{}".format(name, PHONE_LINE), household=household, blocks_phone=True)
    for concept in removed_hidden:
        if concept in changes:
            plan.warn("H1", "{} is removed. The app hides this question for this entry now, so it is not mandatory.".format(concept),
                      household=household)
    for concept, value in changes.items():
        if value is not values.CLEAR and concept in hidden_after:
            plan.warn("H2", "{} is not shown in the app for this entry, so the field team will not see it.".format(concept),
                      household=household)
    recently_changed(plan, fetched, context)
    return plan


def flat_values(form, fetched, questions):
    """{concept: value} for every question the entry answers, group children by their own names."""
    return payload.current_values(form, fetched, [name for name, row in questions.items() if row["type"] != "QuestionGroup"])


def mark_groups(question_map, fetched, questions, values):
    """Add each question group's name to `values` when any answer in it remains: the app's rules ask for that."""
    observations = fetched.get("observations") or {}
    for group, row in questions.items():
        if row["type"] != "QuestionGroup":
            continue
        held = question_map.group_by_name(observations.get(group) or {})
        remaining = [value for name, value in held.items() if (questions.get(name) or {}).get("repeated", True)]
        remaining += [values.get(name) for name, child in questions.items() if child["parent"] == group and not child["repeated"]]
        values[group] = True if any(visibility.present(value) for value in remaining) else None


def shown(value, row):
    """A value for the log and the review: a date as its day, everything else as it is."""
    if value is not None and row is not None and row["type"] == "Date":
        return days.show(value) or value
    return value


def recently_changed(plan, fetched, context):
    stamp = live.modified(fetched)
    try:
        changed = parser.isoparse(stamp) if stamp else None
    except ValueError:
        changed = None
    now = context.get("now") or datetime.now(timezone.utc)
    if changed is not None and changed.tzinfo and now - changed < timedelta(hours=RECENT_HOURS):
        plan.warn("P1", "This entry was changed in AVNI in the last {} hours ({}). A phone with an edit that has not synced "
                        "yet would overwrite this change.".format(RECENT_HOURS, live.modified_by(fetched) or "in the app"))
