"""The staff list from Excel: template, check before saving, and saving. A person is found again by personal email, then
by name. Nobody is removed by an upload, and what has no column in the file stays as it is."""

import openpyxl
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import transaction

from appraisal import constants as c
from appraisal.access import would_be_near
from appraisal.models import Level, PathStep, Person, StaffGroup, Team
from appraisal.services import excel, paths, people
from appraisal.services.excel import Wrong

SHEET = "People"
COLUMNS = [
    ("name", "Name"), ("designation", "Designation"), ("personal_email", "Personal email"), ("mobile", "Personal mobile"), ("level", "Level"),
    ("team", "Team"), ("groups", "Groups"), ("boss", "Reports to"), ("path", "Checked by"), ("user", "Site username"), ("field_names", "AVNI names"),
    ("language", "Language"), ("is_active", "Active"),
]
NEEDED = ("name",)
PRIVATE = ("Personal email", "Personal mobile")
# What the uploader cannot change on their own entry, and of people who could write on their form (access.could_write_on).
OWN_LOCKED = ("Site username", "Reports to", "Level", "Team", "Groups", "Checked by")
NEAR_LOCKED = PRIVATE + ("Site username", "Reports to", "Level", "Active")
LANGUAGE_WORDS = {"": c.ENGLISH, "english": c.ENGLISH, "en": c.ENGLISH, "marathi": c.MARATHI, "mr": c.MARATHI, "मराठी": c.MARATHI, "hindi": c.HINDI, "hi": c.HINDI, "हिन्दी": c.HINDI, "हिंदी": c.HINDI}


def split(text, sign=","):
    return [part.strip() for part in text.split(sign) if part.strip()]


class Names:
    """People by email and by name, those of the sheet included."""

    def __init__(self, rows=()):
        self.by_email, self.by_name = {}, {}
        for person in Person.objects.select_related("level", "team", "boss", "user"):
            self.by_name.setdefault(person.name.lower(), []).append(person)
            if person.personal_email:
                self.by_email[person.personal_email] = person
        self.sheet = {}
        for row in rows:
            for key in {row["name"].lower(), row.get("personal_email", "").lower()} - {""}:
                self.sheet.setdefault(key, []).append(row)

    def existing(self, row):
        """The Person this row changes, or None for a new one."""
        email = row.get("personal_email", "").lower()
        if email in self.by_email:
            return self.by_email[email]
        same = self.by_name.get(row["name"].lower(), [])
        if len(same) > 1:
            raise Wrong("There are {} people called {}. Give the personal email.".format(len(same), row["name"]))
        if same and email and same[0].personal_email:
            raise Wrong("There is already somebody called {} with another personal email. Change the email, or add a second person of this name, "
                        "on the People page.".format(row["name"]))
        return same[0] if same else None

    def known(self, text):
        """Somebody written in Reports to or Checked by exists, here or in the sheet, and only once."""
        key = text.lower()
        if key in self.by_email or ("@" in key and len(self.sheet.get(key, [])) == 1):
            return
        here, rows = self.by_name.get(key, []), self.sheet.get(key, [])
        if not here and not rows:
            raise Wrong("There is nobody called {}.".format(text))
        if len(here) > 1 or len(rows) > 1:
            raise Wrong("More than one person is called {}. Use the personal email.".format(text))

    def find(self, text):
        return self.by_email.get(text.lower()) or self.by_name[text.lower()][0]


def step_of(text):
    """("above", 2), ("level", name) or ("person", name) of one step in Checked by."""
    low = " ".join(text.lower().split())
    if low == "boss":
        return c.ABOVE, 1
    if low.startswith("boss ") and low[5:].isdecimal():
        return c.ABOVE, int(low[5:])
    if low.startswith("level:"):
        return c.NEAREST, text.split(":", 1)[1].strip()
    return c.NAMED, text


def step_text(step):
    """The other way round, for what a person has now."""
    if step.kind == c.ABOVE:
        return "boss" if step.number == 1 else "boss {}".format(step.number)
    return "level: {}".format(step.level) if step.kind == c.NEAREST else step.person.personal_email or step.person.name


def in_words(person):
    """Everything the sheet can say about a person, in the words of the sheet."""
    path = getattr(person, "path", None)
    boss = person.boss
    return {
        "name": person.name, "designation": person.designation, "personal_email": person.personal_email, "mobile": person.mobile,
        "level": person.level.name if person.level else "", "team": person.team.name if person.team else "", "groups": ", ".join(person.group_names()),
        "boss": (boss.personal_email or boss.name) if boss else "", "path": " > ".join(step_text(step) for step in path.steps.all()) if path else "",
        "user": person.user.get_username() if person.user else "", "field_names": ", ".join(row.name for row in person.field_names.all()),
        "language": {c.MARATHI: "Marathi", c.HINDI: "Hindi"}.get(person.language, "English"), "is_active": "yes" if person.is_active else "no",
    }


def shown(words, names):
    """The same under the headings, with people by name instead of by private email."""
    found = dict(words)
    for key, sign in (("boss", ","), ("path", ">")):
        parts = [names.by_email[part].name if part in names.by_email else part for part in split(words[key], sign)]
        found[key] = " > ".join(parts)
    return {heading: found[key] for key, heading in COLUMNS}


def check_row(row, names, levels):
    if not row["name"] or len(row["name"]) > 120:
        raise Wrong("The name is needed, at most 120 characters.")
    people.clean_email(row["personal_email"])
    people.clean_mobile(row["mobile"])
    if row["language"].lower() not in LANGUAGE_WORDS:
        raise Wrong("Language must be English, Marathi or Hindi.")
    if excel.yes(row["is_active"], True) is None:
        raise Wrong("Active: write yes or no.")
    for key, name in (("level", "Level"), ("team", "Team")):
        if len(row[key]) > 80:
            raise Wrong("{} is longer than 80 characters.".format(name))
    if row["user"] and not User.objects.filter(username=row["user"]).exists():
        raise Wrong("There is no site user {}.".format(row["user"]))
    if row["boss"]:
        names.known(row["boss"])
        if row["boss"].lower() in (row["name"].lower(), row["personal_email"].lower()):
            raise Wrong("A person cannot report to themselves.")
    for part in split(row["path"], ">"):
        kind, value = step_of(part)
        if kind == c.NAMED:
            names.known(value)
        elif kind == c.NEAREST and value.lower() not in levels:
            raise Wrong("There is no level {}.".format(value))


def check(rows, own=None, near=()):
    """(one entry per row: {"row", "name", "action", "changes", "problem"}). Nothing is saved.

    own: the Person who uploads; near: ids of the people who could write on their form."""
    names, nothing = Names(rows), {key: "" for key, _ in COLUMNS}
    levels = {name.lower() for name in Level.objects.values_list("name", flat=True)} | {row["level"].lower() for row in rows if row.get("level")}
    taken, plan = {}, []
    for row in rows:
        entry = {"row": row["row"], "name": row["name"], "action": "", "changes": [], "problem": "", "person": None, "full": None}
        plan.append(entry)
        try:
            person = entry["person"] = names.existing(row)
            full = entry["full"] = dict(in_words(person) if person else nothing, **row)
            check_row(full, names, levels)
            key = person.pk if person else (row["name"].lower(), row.get("personal_email", "").lower())
            if key in taken:
                raise Wrong("This is the same person as row {}.".format(taken[key]))
            taken[key] = row["row"]
            entry["action"] = "change" if person else "add"
        except Wrong as wrong:
            entry["problem"] = str(wrong)
        except ValidationError as wrong:
            entry["problem"] = wrong.messages[0]
    if not any(entry["problem"] for entry in plan):
        before = {entry["person"].pk: shown(in_words(entry["person"]), names) for entry in plan if entry["person"]}
        excel.tried(lambda: (store("check", plan), note_changes(plan, before, own, near)))
    return plan


def refused(person, before, now, own, near):
    """Why the uploader may not change this person like that, or ''."""
    mine = own and person.pk == own.pk
    locked = OWN_LOCKED if mine else NEAR_LOCKED if person.pk in near else ()
    changed = [name for name in locked if before[name] != now[name]]
    return "{}: somebody else of the office has to change this{}.".format(", ".join(changed), " on your own entry" if mine else "") if changed else ""


def note_changes(plan, before, own, near):
    after = Names()
    now = {person.pk: person for person in Person.objects.select_related("level", "team", "boss", "user")}
    for entry in plan:
        if entry["person"] and entry["person"].pk in before and not entry["problem"]:
            old, new = before[entry["person"].pk], shown(in_words(now[entry["person"].pk]), after)
            entry["problem"] = refused(entry["person"], old, new, own, near)
            entry["changes"] = excel.changes(old, new, PRIVATE)
            entry["action"] = "change" if entry["changes"] else "same"
        if not entry["problem"] and entry["saved"] not in near and would_be_near(own, now[entry["saved"]]):
            entry["problem"] = "Would be on your level, or report to you or to your boss: somebody else of the office has to do that."


def find(model, name, cache):
    """A level, team or group by name whatever the capitals; a new one is added."""
    key = (model, name.lower())
    if key not in cache:
        cache[key] = model.objects.filter(name__iexact=name).first() or model.objects.create(name=name)
    return cache[key]


def store(who, plan):
    """First every person, then who they report to and who checks them, because both may stand further down the sheet."""
    cache, saved = {}, []
    for entry in plan:
        row, person = entry["full"], Person.objects.get(pk=entry["person"].pk) if entry["person"] else Person()
        person.name, person.designation = row["name"], row["designation"][:120]
        person.personal_email, person.mobile = people.clean_email(row["personal_email"]), people.clean_mobile(row["mobile"])
        person.level = find(Level, row["level"], cache) if row["level"] else None
        person.team = find(Team, row["team"], cache) if row["team"] else None
        person.language, person.is_active = LANGUAGE_WORDS[row["language"].lower()], excel.yes(row["is_active"], True)
        person.user = User.objects.filter(username=row["user"]).first() if row["user"] else None
        other = Person.objects.filter(user=person.user).exclude(pk=person.pk).first() if person.user else None
        try:
            if other:
                raise ValidationError("The site user {} already belongs to {}.".format(person.user, other.name))
            with transaction.atomic():
                people.save(who, person, [find(StaffGroup, name, cache) for name in split(row["groups"])], people.clean_field_names(row["field_names"]))
        except ValidationError as problem:
            entry["problem"] = problem.messages[0]
            continue
        saved.append((entry, person))
        entry["saved"] = person.pk
    after = Names()
    for entry, person in saved:
        boss = after.find(entry["full"]["boss"]) if entry["full"]["boss"] else None
        try:
            people.check_boss(person.pk, boss.pk if boss else None)
            Person.objects.filter(pk=person.pk).update(boss=boss)
            paths.save("person", person, steps_for(person, entry["full"]["path"], after))
        except ValidationError as problem:
            entry["problem"] = problem.messages[0]


def steps_for(person, text, names):
    steps = []
    for part in split(text, ">"):
        kind, value = step_of(part)
        step = PathStep(order=len(steps) + 1, kind=kind)
        if kind == c.ABOVE:
            step.number = value
        elif kind == c.NEAREST:
            step.level = Level.objects.filter(name__iexact=value).first()
        else:
            step.person = names.find(value)
            if step.person.pk == person.pk:
                raise ValidationError("Nobody checks their own form.")
        steps.append(step)
    if len(steps) > c.MAX_STEPS:
        raise ValidationError("A path can have at most {} steps.".format(c.MAX_STEPS))
    return steps


@transaction.atomic
def save(who, rows, own=None, near=()):
    plan = check(rows, own, near)
    if not any(entry["problem"] for entry in plan):
        store(who, plan)
    if any(entry["problem"] for entry in plan):
        raise excel.SheetProblem("Something changed since the check. Look at the list again.")
    return excel.counted(plan)


READ_ME = [
    "One row is one person. Keep the headings. Upload it under People, Upload Excel: every row is checked before anything is saved.",
    "A person is found again by personal email, then by name. Nobody is deleted; write no under Active for somebody who left.",
    "To change only some things, delete the other columns: what has no column stays as it is. An empty cell empties it. The check shows every change.",
    "Level, Team and Groups: a new name is added by itself. Several groups with a comma between them. Set the order of levels on the page Levels and teams.",
    "Reports to: the name or personal email of the direct boss. Empty for the top.",
    "Checked by: empty for the usual way up. Otherwise the steps with > between them, the last one is final. A step is boss, boss 2 (two levels up), "
    "level: Team leader, or a person's name or personal email. Example: boss > Asha Example.",
    "AVNI names: the name or names this person fills forms under, for the papers sent back. Ask before you add a login that several people share.",
    "This file holds private contact details. Keep it only as long as you need it and do not mail it around.",
]


def template():
    """An empty file: the staff list with personal emails is never handed out as a download."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = SHEET
    sheet.append([heading + (" *" if key in NEEDED else "") for key, heading in COLUMNS])
    excel.head_row(sheet, width=22)
    sheet.freeze_panes = "B2"
    notes = book.create_sheet("Read me")
    for text in READ_ME:
        notes.append([text])
    notes.column_dimensions["A"].width = 140
    return excel.saved(book)
