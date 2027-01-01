"""Who reports to whom. The whole list is read once; an NGO's staff is small enough for that."""

import re
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction

from appraisal.models import FieldName, Membership, Person
from appraisal.services import links
from appraisal.services.audit import note

MOBILE = re.compile(r"^\d{10,15}$")
INDIA = "91"


class Tree:
    def __init__(self):
        self.people = {person.id: person for person in Person.objects.select_related("level", "team")}
        self.reports = defaultdict(list)
        for person in self.people.values():
            self.reports[person.boss_id].append(person)

    def above(self, person_id):
        """Ids of everybody above, nearest first. A loop, should one ever be stored, ends the walk."""
        found, seen = [], {person_id}
        person = self.people.get(person_id)
        while person and person.boss_id and person.boss_id not in seen:
            found.append(person.boss_id)
            seen.add(person.boss_id)
            person = self.people.get(person.boss_id)
        return found

    def below(self, person_id):
        found, waiting = set(), [person_id]
        while waiting:
            for person in self.reports[waiting.pop()]:
                if person.id not in found and person.id != person_id:
                    found.add(person.id)
                    waiting.append(person.id)
        return found

    def active_above(self, person_id):
        """The seniors above, nearest first; people who have left are passed over."""
        return [self.people[one] for one in self.above(person_id) if self.people[one].is_active]

    def rows(self):
        """Everybody as an indented list: (depth, person), each boss before their people."""
        found, seen = [], set()

        def walk(person, depth):
            if person.id in seen:
                return
            seen.add(person.id)
            found.append((depth, person))
            for one in sorted(self.reports[person.id], key=lambda row: row.name.lower()):
                walk(one, depth + 1)

        for person in sorted(self.reports[None], key=lambda row: (row.level.rank if row.level else 99, row.name.lower())):
            walk(person, 0)
        for person in self.people.values():
            walk(person, 0)
        return found


def clean_mobile(text):
    """Digits with the country code; a 10 digit number is taken as Indian."""
    digits = re.sub(r"\D", "", text or "")
    if not digits:
        return ""
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        digits = INDIA + digits
    if not MOBILE.match(digits):
        raise ValidationError("The mobile number must have 10 digits, or the country code and the number.")
    return digits


def clean_email(text):
    text = (text or "").strip().lower()
    if text:
        validate_email(text)
    return text


def clean_field_names(text):
    """The AVNI names typed by the office, one or several with commas or new lines between."""
    found = []
    for part in re.split(r"[,\n;]+", text or ""):
        name = part.strip().lower()
        if name and name not in found:
            found.append(name)
    return found


def check_boss(person_id, boss_id, tree=None):
    if not boss_id or not person_id:
        return
    if boss_id == person_id:
        raise ValidationError("A person cannot report to themselves.")
    if person_id in (tree or Tree()).above(boss_id):
        raise ValidationError("This would make a circle: that person already reports to this one.")


@transaction.atomic
def save(who, person, groups, field_names):
    """Saves a person with groups and AVNI names. A changed email ends the links sent before."""
    before = Person.objects.filter(pk=person.pk).values("personal_email", "mobile", "boss_id", "user_id", "is_active").first()
    check_boss(person.pk, person.boss_id)
    taken = Person.objects.filter(personal_email=person.personal_email).exclude(pk=person.pk).first() if person.personal_email else None
    if taken:
        raise ValidationError("This personal email already belongs to {}.".format(taken.name))
    other = FieldName.objects.filter(name__in=field_names).exclude(person_id=person.pk).select_related("person").first()
    if other:
        raise ValidationError("The AVNI name {} already belongs to {}.".format(other.name, other.person.name))
    person.save()
    wanted = {group.id for group in groups}
    person.memberships.exclude(group_id__in=wanted).delete()
    have = set(person.memberships.values_list("group_id", flat=True))
    for group_id in sorted(wanted - have):
        Membership.objects.create(person=person, group_id=group_id)
    person.field_names.exclude(name__in=field_names).delete()
    have = set(person.field_names.values_list("name", flat=True))
    for name in field_names:
        if name not in have:
            FieldName.objects.create(person=person, name=name)
    if before is None:
        note(who, "person added", person=person)
        return person
    changed = [name for name, value in before.items() if getattr(person, name) != value]
    if changed:
        note(who, "person changed", person=person, fields=sorted(changed))
    if {"personal_email", "is_active"} & set(changed):
        links.end_all(person, other_email="personal_email" in changed)
    return person
