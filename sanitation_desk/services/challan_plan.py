"""From what the user asked for on one challan to the exact changes, hard errors and warnings.

Pure: everything it needs is passed in (the challan as just fetched, the live
household records, their tracking entries, the slum's challans). Nothing here
talks to AVNI or the database, so the same plan is built for the preview and
again, from fresh reads, just before the write.

Hard errors protect the data itself and cannot be overridden. Every check the
AVNI form makes is a warning: shown, acknowledged one by one, and logged.
"""

from datetime import datetime, timedelta, timezone

from dateutil import parser

from sanitation_desk.services import days, live, register, register_rules

NUMBER_LABEL = "Challan number"
VOIDED = "Voided"
FIELD_TEAM_DAYS = 2      # the app lets the field team save a challan up to this many days after its delivery date
RECENT_HOURS = 24
MAX_NUMBER = 50
PHONE_LINE = "The field team will not be able to save this challan in the app until this is corrected."


class Plan(object):
    def __init__(self, fetched):
        self.record_uuid = fetched.get("ID") or ""
        self.label = "Challan {}".format((live.number(fetched) or "(no number)")[:MAX_NUMBER + 10])
        self.modified = live.modified(fetched)
        self.changes = {}        # {concept: value}; None removes the answer
        self.top_level = {}      # {"First name": ...}
        self.fields = []         # what the log and the review show
        self.errors = []
        self.warnings = []
        self.notes = []          # said in the review and the log; nothing to tick
        self.household_uuids = []
        self.household_numbers = []

    @property
    def is_empty(self):
        return not self.changes and not self.top_level

    def field(self, concept, old, new, action, automatic=False):
        self.fields.append({"concept": concept, "old": old, "new": new, "action": action, "automatic": automatic})

    def warn(self, code, text, household="", blocks_phone=False):
        key = "{}:{}:{}:{}".format(self.record_uuid, code, household, text)
        self.warnings.append({"code": code, "text": text, "household": household, "blocks_phone": blocks_phone,
                              "key": key})

    def as_dict(self):
        return {
            "record_uuid": self.record_uuid, "label": self.label, "modified": self.modified,
            "changes": self.changes, "top_level": self.top_level, "fields": self.fields,
            "errors": self.errors, "warnings": self.warnings, "notes": self.notes,
            "household_uuids": self.household_uuids, "household_numbers": self.household_numbers,
        }


def build(fetched, wanted, context):
    """`wanted`: any of number, date, phase, materials, add, remove, comment_add, comment_remove; a missing key leaves
    that part alone."""
    plan = Plan(fetched)
    if fetched.get("Subject type") != register.SUBJECT_TYPE:       # before anything else: a void must never reach a household
        plan.errors.append("This record is a {}, not a challan.".format(fetched.get("Subject type") or "record of unknown type"))
        return plan
    if fetched.get("Voided"):
        if wanted.get("unvoid") is True and len(wanted) == 1:      # only as the undo of a void made on the desk
            plan.top_level[VOIDED] = False
            plan.field("Challan", "voided", "in use again", "set")
            plan.warn("V2", "This brings a voided challan back into the app and the mastersheet.")
            back_in_use(plan, fetched, context)
            recently_changed(plan, fetched, context)
            return plan
        plan.errors.append("This challan is voided in AVNI.")
        return plan
    if wanted.get("void") is True:
        if len(wanted) > 1:
            plan.errors.append("Void a challan on its own, not together with other changes.")
            return plan
        plan.top_level[VOIDED] = True
        plan.field("Challan", "in use", "voided", "set")
        plan.warn("V1", "Voiding takes this challan out of the app and the mastersheet for everyone. Use it for a challan "
                        "entered twice or by mistake; it can be brought back only by undoing this change from the change log.")
        recently_changed(plan, fetched, context)
        return plan

    observations = fetched.get("observations") or {}
    form = context["form"]
    today = context.get("today") or days.today()
    numbers = Numbers(context)

    plan_number(plan, observations, wanted)
    new_day, day_changed = plan_date(plan, observations, wanted, today)
    new_phase, new_materials, kind_changed = plan_phase(plan, observations, wanted, form)
    new_households, added = plan_households(plan, fetched, observations, wanted, context, numbers)
    plan_comment(plan, observations, wanted)

    if plan.errors:
        plan.changes, plan.top_level, plan.warnings = {}, {}, []
        return plan
    if plan.is_empty:
        plan.fields, plan.warnings = [], []
        return plan

    judged = new_households if (day_changed or kind_changed) else added
    if new_phase in register.PHASES:
        judge_households(plan, judged, new_phase, new_materials, new_day, context, numbers, today)
    else:
        plan.warn("N2", "This challan has no valid phase, so the household checks cannot run.")
    same_number(plan, observations, new_phase, new_day, context, today)
    if register.items_concept(new_phase) and not new_materials:
        plan.warn("N1", "This challan has no materials recorded, so the per-material checks cannot run.")
    recently_changed(plan, fetched, context)
    return plan


def back_in_use(plan, fetched, context):
    """A challan brought back is counted again: the same checks as a new one, on its number and its households."""
    observations = fetched.get("observations") or {}
    today = context.get("today") or days.today()
    day = days.to_day(observations.get(register.DATE))
    number = str(observations.get(register.NUMBER) or "").strip()
    phase = observations.get(register.PHASE)
    duplicate = register_rules.same_number(context.get("challans") or [], plan.record_uuid, number, phase) if number else None
    if duplicate:
        plan.warn("W8", duplicate)
    if phase in register.PHASES:
        concept = register.items_concept(phase)
        materials = register.as_list(observations.get(concept)) if concept else []
        judge_households(plan, register.as_list(observations.get(register.HOUSEHOLDS)), phase, materials, day, context,
                         Numbers(context), today)


class Numbers(object):
    """Household numbers for display, from the live records where there are any."""

    def __init__(self, context):
        self.records = context.get("households") or {}
        self.known = context.get("numbers") or {}

    def of(self, uuid):
        record = self.records.get(uuid)
        return (live.number(record) if record else "") or self.known.get(uuid) or uuid

    def pair(self, uuid):
        return {"uuid": uuid, "number": self.of(uuid)}


def plan_number(plan, observations, wanted):
    if wanted.get("number") is None:
        return
    old = str(observations.get(register.NUMBER) or "").strip()
    new = str(wanted["number"]).strip()
    if not new:
        plan.errors.append("The challan number cannot be removed.")
    elif len(new) > MAX_NUMBER:
        plan.errors.append("A challan number has at most {} characters.".format(MAX_NUMBER))
    elif "," in new:        # AVNI save rule E7 (2026-12-24): one challan number per entry
        plan.errors.append("A challan number cannot contain a comma. Enter one challan number per entry.")
    elif new != old:
        plan.top_level[register.NUMBER] = new
        plan.field(NUMBER_LABEL, old, new, "set")


def plan_date(plan, observations, wanted, today):
    old = observations.get(register.DATE)
    if wanted.get("date") in (None, ""):
        if wanted.get("date") == "":
            plan.errors.append("The delivery date cannot be removed.")
        return days.to_day(old), False
    new = days.strict_day(wanted["date"])
    if new is None:
        plan.errors.append("'{}' is not a date.".format(wanted["date"]))
        return days.to_day(old), False
    if days.same_day(old, new):
        return new, False
    plan.changes[register.DATE] = new.isoformat()
    plan.changes[register.DATE_LOCK] = new.isoformat()
    plan.field(register.DATE, days.show(old), days.show(new), "set")
    plan.field(register.DATE_LOCK, days.show(observations.get(register.DATE_LOCK)), days.show(new), "set", automatic=True)
    plan.warn("W9", "The delivery date of a saved challan changes from {} to {}.".format(days.show(old), days.show(new)))
    if new > today:
        plan.warn("W10", "Delivery date cannot be in the future")
    return new, True


def plan_phase(plan, observations, wanted, form):
    old_phase = observations.get(register.PHASE)
    asked_phase = wanted.get("phase")
    if asked_phase is None:
        new_phase = old_phase       # an older fault here (no phase, an unknown one) does not block other edits
    elif asked_phase not in register.PHASES:
        plan.errors.append("'{}' is not a phase of the form.".format(asked_phase) if asked_phase
                           else "The phase cannot be removed.")
        return old_phase, [], False
    else:
        new_phase = asked_phase
    phase_changed = new_phase != old_phase
    old_concept, new_concept = register.items_concept(old_phase), register.items_concept(new_phase)
    old_materials = register.as_list(observations.get(new_concept)) if new_concept else []

    asked = wanted.get("materials")
    if asked is not None:
        new_materials = unique(register.as_list(asked))
    elif phase_changed and new_concept:
        plan.errors.append("{} has its own list of materials: choose them again.".format(new_phase))
        return new_phase, [], True
    else:
        new_materials = old_materials if not phase_changed else []

    if new_concept and asked is not None:
        allowed = register.materials(new_phase, form)
        for material in new_materials:
            # a material already stored but since dropped from the form may stay; only new ones are checked
            if material not in allowed and material not in old_materials:
                plan.errors.append("'{}' is not a material of {}.".format(material, new_phase))
        if not new_materials:
            plan.errors.append("{} needs at least one material.".format(new_phase))
    elif not new_concept:
        new_materials = []

    materials_changed = bool(new_concept) and sorted(new_materials) != sorted(old_materials)
    if phase_changed:
        plan.changes[register.PHASE] = new_phase
        plan.field(register.PHASE, old_phase, new_phase, "set")
        # every other phase's list goes, not only the old phase's: a challan holds one phase's materials
        for other in sorted(set(register.ITEMS.values()) - {new_concept}):
            if register.as_list(observations.get(other)):
                plan.changes[other] = None
                plan.field(other, register.as_list(observations.get(other)), None, "clear")
    if materials_changed:
        plan.changes[new_concept] = new_materials
        plan.field(new_concept, old_materials, new_materials, "set")
    return new_phase, new_materials, phase_changed or materials_changed


def plan_households(plan, fetched, observations, wanted, context, numbers):
    current = register.as_list(observations.get(register.HOUSEHOLDS))
    for uuid in set(unique(wanted.get("add"))) & set(unique(wanted.get("remove"))):
        plan.errors.append("{} is both added and taken off. Choose one.".format(numbers.of(uuid)))
    removed = [uuid for uuid in unique(wanted.get("remove")) if uuid in current]
    added = [uuid for uuid in unique(wanted.get("add")) if uuid not in current]
    records = context.get("households") or {}
    for uuid in added:
        problem = household_problem(records.get(uuid), fetched, uuid, numbers)
        if problem:
            plan.errors.append(problem)
    new = [uuid for uuid in current if uuid not in removed] + added
    if not new:
        plan.errors.append("A challan must keep at least one household.")
    if added or removed:
        plan.changes[register.HOUSEHOLDS] = new
        for uuid in removed:
            plan.field(register.HOUSEHOLDS, numbers.pair(uuid), None, "remove")
        for uuid in added:
            plan.field(register.HOUSEHOLDS, None, numbers.pair(uuid), "add")
        plan.household_uuids = removed + added
        plan.household_numbers = [numbers.of(uuid) for uuid in removed + added]
    return new, added


def plan_comment(plan, observations, wanted):
    """`comment_add` puts a line under what is there, whole, and only together with another change, so the same change
    asked for twice adds nothing. `comment_remove` (its undo) takes out that line and leaves the rest as it is."""
    old = observations.get(register.COMMENTS)
    new = old
    lines = str(old or "").split("\n")
    if wanted.get("comment_remove") in lines:
        del lines[len(lines) - 1 - lines[::-1].index(wanted["comment_remove"])]
        new = "\n".join(lines) or None
    elif wanted.get("comment_add") and not plan.is_empty and wanted["comment_add"] not in str(old or "").splitlines():
        new = "{}\n{}".format(old, wanted["comment_add"]) if str(old or "").strip() else wanted["comment_add"]
    if new != old:
        plan.changes[register.COMMENTS] = new
        plan.field(register.COMMENTS, old, new, "clear" if new is None else "set")


def household_problem(record, challan, uuid, numbers):
    """Why this subject cannot go on the challan at all, or None."""
    if not record or record.get("ID") != uuid:      # AVNI must answer with the very subject that was asked for
        return "{}: not found in AVNI.".format(uuid)
    name = numbers.of(uuid)
    if record.get("Voided"):
        return "{}: this household is voided in AVNI.".format(name)
    if record.get("Subject type") != register.HOUSEHOLD_TYPE:
        return "{}: this is a {}, not a Household.".format(name, record.get("Subject type"))
    if record.get("Location ID") != challan.get("Location ID"):
        return "{}: not a household of this slum.".format(name)
    return None


def judge_households(plan, uuids, phase, materials, day, context, numbers, today):
    """The form's eligibility checks for these households, as warnings."""
    if not uuids or day is None:
        return
    others = register_rules.OtherChallans(context.get("challans") or [], plan.record_uuid, phase, materials)
    tracking = context.get("tracking") or {}
    blocks_phone = (today - day).days <= FIELD_TEAM_DAYS
    for uuid in uuids:
        reason = register_rules.household_reason(tracking.get(uuid), phase, materials, day, uuid=uuid, others=others)
        if reason:
            plan.warn(reason.code, "{}: {}".format(numbers.of(uuid), reason.text), household=uuid, blocks_phone=blocks_phone)


def same_number(plan, observations, phase, day, context, today):
    """The form's check that a challan number is entered once per phase in a slum, when the number or the phase changes."""
    number = plan.top_level.get(register.NUMBER)
    if not number and register.PHASE in plan.changes:
        number = str(observations.get(register.NUMBER) or "").strip()
    if not number:
        return
    duplicate = register_rules.same_number(context.get("challans") or [], plan.record_uuid, number, phase)
    if duplicate:
        plan.warn("W8", duplicate, blocks_phone=day is not None and (today - day).days <= FIELD_TEAM_DAYS)


def recently_changed(plan, fetched, context):
    """A phone holding an unsynced edit of this challan would overwrite the desk's change when it syncs."""
    stamp, who = context.get("last_change") or (live.modified(fetched), live.modified_by(fetched))
    if not stamp:
        return
    try:
        changed = parser.isoparse(stamp)
    except ValueError:
        return
    now = context.get("now") or datetime.now(timezone.utc)
    if changed.tzinfo and now - changed < timedelta(hours=RECENT_HOURS):
        plan.warn("P1", "This challan was changed in AVNI in the last {} hours ({}). A phone with an edit that has "
                        "not synced yet would overwrite this change.".format(RECENT_HOURS, who or "in the app"))


def unique(values):
    seen, kept = set(), []
    for value in values or ():
        value = str(value).strip()
        if value and value not in seen:
            seen.add(value)
            kept.append(value)
    return kept
