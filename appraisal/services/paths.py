"""The checking path: who checks a person's form, in which order, and who is final.

A step is "so many levels above", "the nearest senior of a level", or a named person anywhere in the hierarchy. So a
junior's form can end with a senior in the middle, and levels can be left out. A round copies the path when it starts;
a later change reaches a running form only when the office applies it (rounds.set_path).
"""

from appraisal import constants as c
from appraisal.models import Level, Path, PathStep, Person

ABOVE_WORDS = {1: "Direct boss", 2: "Boss of the boss"}


class Paths:
    """All paths, read once."""

    def __init__(self, tree):
        self.tree = tree
        self.of = {"person": {}, "group": {}, "team": {}, "level": {}}
        for path in Path.objects.prefetch_related("steps__level", "steps__person"):
            for kind in self.of:
                owner = getattr(path, kind + "_id")
                if owner:
                    self.of[kind][owner] = path

    def path_for(self, person, groups):
        """(Path or None, where it comes from). groups: [(id, name)] in name order; the first with a path counts."""
        if person.id in self.of["person"]:
            return self.of["person"][person.id], "own path"
        for group_id, name in groups:
            if group_id in self.of["group"]:
                return self.of["group"][group_id], "path of group {}".format(name)
        if person.team_id in self.of["team"]:
            return self.of["team"][person.team_id], "path of team {}".format(person.team.name)
        if person.level_id in self.of["level"]:
            return self.of["level"][person.level_id], "path of level {}".format(person.level.name)
        return None, "usual way"

    def senior(self, person, step):
        """The Person behind one step, or None when there is nobody."""
        above = self.tree.active_above(person.id)
        if step.kind == c.ABOVE:
            return above[step.number - 1] if 0 < step.number <= len(above) else None
        if step.kind == c.NEAREST:
            return next((one for one in above if one.level_id == step.level_id), None)
        found = self.tree.people.get(step.person_id)
        return found if found and found.is_active else None

    def seniors(self, person, groups, usual):
        """([Person in order], source, [hint]). usual: levels above for somebody without a path.

        Nobody checks their own form and nobody checks twice; such a step is passed over with a hint.
        """
        path, source = self.path_for(person, groups)
        if path is None:
            return self.tree.active_above(person.id)[:usual], source, []
        found, hints = [], []
        for place, step in enumerate(path.steps.all(), 1):
            senior = self.senior(person, step)
            if senior is None:
                hints.append("step {} ({}) has nobody".format(place, step_words(step)))
            elif senior.id == person.id:
                hints.append("step {} would be the person".format(place))
            elif senior in found:
                hints.append("step {} is {} again".format(place, senior.name))
            else:
                found.append(senior)
        return found, source, hints


def step_words(step):
    if step.kind == c.ABOVE:
        return ABOVE_WORDS.get(step.number, "{} levels above".format(step.number))
    if step.kind == c.NEAREST:
        return "Nearest senior of level {}".format(step.level)
    return str(step.person)


def step_value(step):
    """One step as the value of a select box: above:1, level:3 or person:12."""
    return "{}:{}".format(step.kind, {c.ABOVE: step.number, c.NEAREST: step.level_id, c.NAMED: step.person_id}[step.kind])


def choices(without=None):
    """[(heading, [(value, words)])] for the select boxes of a path."""
    people = Person.objects.filter(is_active=True).exclude(pk=without).order_by("name").values_list("id", "name", "designation")
    return [
        ("By place in the hierarchy", [("above:{}".format(number), ABOVE_WORDS.get(number, "{} levels above".format(number)))
                                       for number in range(1, 6)]),
        ("Nearest senior of a level", [("level:{}".format(level.id), level.name) for level in Level.objects.all()]),
        ("A named person", [("person:{}".format(one), name + (", " + title if title else "")) for one, name, title in people]),
    ]


def read(values):
    """Unsaved PathSteps from select box values; blanks are passed over. ValueError for anything else."""
    steps = []
    for value in values:
        if not value:
            continue
        kind, _, number = value.partition(":")
        if not number.isdecimal() or kind not in dict(c.STEP_KINDS):
            raise ValueError("Pick each step from the list.")
        step = PathStep(order=len(steps) + 1, kind=kind)
        if kind == c.ABOVE:
            step.number = int(number)
        elif kind == c.NEAREST:
            step.level = Level.objects.filter(pk=int(number)).first()
        else:
            step.person = Person.objects.filter(pk=int(number)).first()
        if (kind == c.NEAREST and step.level is None) or (kind == c.NAMED and step.person is None) or step.number < 1:
            raise ValueError("Pick each step from the list.")
        if step_value(step) in [step_value(one) for one in steps]:
            raise ValueError("The same step is there twice.")
        steps.append(step)
    if len(steps) > c.MAX_STEPS:
        raise ValueError("A path can have at most {} steps.".format(c.MAX_STEPS))
    return steps


def save(kind, owner, steps):
    """Stores the path of a person, group, team or level; no steps removes it. True when something changed."""
    path = Path.objects.filter(**{kind: owner}).first()
    before = [step_value(step) for step in path.steps.all()] if path else []
    if before == [step_value(step) for step in steps]:
        return False
    if not steps:
        path.delete()
        return True
    path = path or Path.objects.create(**{kind: owner})
    path.steps.all().delete()
    for step in steps:
        step.path = path
        step.save()
    path.save()
    return True
