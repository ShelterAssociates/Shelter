"""Building the levels a kind of paper passes: add one anywhere, change it, move it, switch it off and on, and give a city
levels of its own.

Papers keep their place and every decision stays with the level where it was made. History rows (Event) are never edited:
when a level is put in between, only `step_order`, the number of the level in the chain, moves with the levels, through a
queryset update. Each change runs in one transaction with the levels and the waiting papers locked, and writes a LevelChange.
"""

import hashlib
from collections import Counter
from itertools import combinations

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Case, F, Max, PositiveSmallIntegerField, Q, Value, When
from django.utils import timezone

from verification.models import (
    CHALLAN, CHALLAN_HOUSE, KIND_NAMES, OPEN_STATUSES, REJECTED, VERIFIED, WITHDRAWN, CitySetting, Event, Item,
    LevelChange, Responsible, Step,
)
from verification.services import refresh, steps

RULE_WORDS = (("checked", "Visited and checked"), ("visit", "Visited"))
MOST = 10
SPARE = 500         # numbers from here on are never an active level: levels put aside, and checks at a level a chain no longer has
RESTORES = ("changed", "sent_again")
FLAGS = (("allow_exception", "Verify with exception"), ("needs_monitoring", "Monitoring done first"),
         ("needs_agreement", "Agreements verified first"))
STALE = "The levels were changed meanwhile. The page shows how they are now."


class Refused(Exception):
    """Nothing was changed."""


# -- what is there --------------------------------------------------------------

def own_cities(kind):
    return set(Step.objects.filter(kind=kind, is_active=True, city__isnull=False).values_list("city_id", flat=True))


def papers(kind, city_id):
    """The papers that pass this chain: those of the city, or of every city without levels of its own."""
    rows = Item.objects.filter(kind=kind)
    return rows.filter(city_id=city_id) if city_id else rows.exclude(city_id__in=own_cities(kind))


def active(kind, city_id):
    return list(Step.objects.filter(kind=kind, city_id=city_id, is_active=True).select_related("group").prefetch_related(
        "people", "responsible__user").order_by("order", "id"))


def mark(kind, city_id):
    """Changes whenever a level of the chain changes; the page sends it back so that nobody overwrites another's change."""
    rows = Step.objects.filter(kind=kind, city_id=city_id).order_by("id").values_list("id", "order", "is_active", "updated_on")
    return hashlib.sha1(repr([(pk, order, on, str(when)) for pk, order, on, when in rows]).encode()).hexdigest()[:16]


def person(user):
    return user.get_full_name() or user.username


def mailed(step):
    """The people named for every city; those named for one city only are kept and shown beside them."""
    return [row.user for row in step.responsible.all() if row.is_active and row.city_id is None]


def told(step):
    """A level in words, for the log."""
    words = {"Name": step.name, "Team": step.group.name,
             "People": ", ".join(sorted(person(one) for one in step.people.all())) or "everyone in the team",
             "Days allowed": str(step.due_days),
             "Who gets the emails": ", ".join(sorted(person(one) for one in mailed(step))) or "nobody"}
    words.update({name: "yes" if getattr(step, field) else "no" for field, name in FLAGS if step.kind == CHALLAN or field == "allow_exception"})
    return words


def log(user, what, kind, city_id, step=None, **detail):
    detail["chain"] = sentence(kind, active(kind, city_id))
    return LevelChange.objects.create(kind=kind, city_id=city_id, step=step, user=user, what=what[:200], detail=detail)


# -- keeping the papers in step ---------------------------------------------------

def locked(kind, city_id, seen=None):
    """The chain's levels and its waiting papers, locked. Papers first stand at a level that is on."""
    list(Step.objects.select_for_update().filter(kind=kind).order_by("id"))
    if seen is not None and seen != mark(kind, city_id):
        raise Refused(STALE)
    line_up(kind, city_id)
    return active(kind, city_id)


def line_up(kind, city_id):
    """A paper waiting at a level that is off waits at the next one; past the last level it is settled as every night."""
    cache = steps.chains()
    waiting = list(papers(kind, city_id).select_for_update().filter(status__in=OPEN_STATUSES).order_by("pk"))
    for item in waiting:
        due = steps.due_step(item, cache)
        if due is not None and due.order != item.step_order:
            item.step_order = due.order
            item.save(update_fields=["step_order"])
    refresh.settle(waiting, cache, timezone.now())
    return [item for item in waiting if item.is_open]


def renumber(rows, changed):
    """Give new level numbers to the papers, their history and the state kept to restore when a change is undone.
    `changed(order, status)` gives the new number; status "" = the number of a decision or another line of history."""
    def update(found, status):
        orders = {order: changed(order, status) for order in set(found.order_by().values_list("step_order", flat=True))}
        cases = [When(step_order=order, then=Value(new)) for order, new in orders.items() if new != order]
        if cases:
            found.filter(step_order__in=[order for order, new in orders.items() if new != order]).update(
                step_order=Case(*cases, default=F("step_order"), output_field=PositiveSmallIntegerField()))

    ids = list(rows.values_list("pk", flat=True))
    items, events = Item.objects.filter(pk__in=ids), Event.objects.filter(item__in=ids)
    for status in OPEN_STATUSES + (REJECTED, VERIFIED, WITHDRAWN):
        update(items.filter(status=status), status)
    update(events.exclude(kind="withdrawn"), "")
    for status in OPEN_STATUSES + (REJECTED, VERIFIED, WITHDRAWN, ""):      # a withdrawn paper that returns takes this place
        update(events.filter(kind="withdrawn", category=status), status)
    for pk, points in events.filter(kind__in=RESTORES).values_list("pk", "points"):
        before = (points or {}).get("before") or {}
        if "step_order" in before:
            new = changed(before["step_order"], before.get("status", ""))
            if new != before["step_order"]:
                events.filter(pk=pk).update(points=dict(points, before=dict(before, step_order=new)))


def make_room(kind, city_id, place):
    """Everything at or after `place` moves one number on, the highest level first."""
    for step in Step.objects.filter(kind=kind, city_id=city_id, order__gte=place).order_by("-order"):
        Step.objects.filter(pk=step.pk).update(order=step.order + 1)
    renumber(papers(kind, city_id), lambda order, status: order + 1 if order >= place else order)


# -- the changes ------------------------------------------------------------------

def fill(step, values):
    """Write the form's values on a level."""
    for field in ("name", "group", "due_days", "allow_exception"):
        setattr(step, field, values[field])
    for field in ("needs_monitoring", "needs_agreement"):
        setattr(step, field, step.kind == CHALLAN and values.get(field, False))
    step.save()
    step.people.set(values.get("people") or ())
    wanted = {user.pk for user in values.get("mailed") or ()}
    Responsible.objects.filter(step=step, city=None).exclude(user__in=wanted).delete()
    for pk in wanted:
        Responsible.objects.update_or_create(step=step, user_id=pk, city=None, defaults={"is_active": True})


def check_name(name, chain, own=None):
    if any(step.name.strip().lower() == name.strip().lower() and step.pk != own for step in chain):
        raise Refused("There is already a level called \"{}\" here. Give each level its own name.".format(name))


def fresh(step):
    return Step.objects.select_related("group").prefetch_related("people", "responsible__user").get(pk=step.pk)


@transaction.atomic
def add(user, kind, city_id, before, values, seen=None):
    """Put a level in front of the level `before`, or after the last one (None). Papers that waited at the place or later
    stay where they were; papers still on their way to it, and new ones, pass the new level too."""
    chain = locked(kind, city_id, seen)
    if city_id and not chain:
        raise Refused("This city uses the levels of every city. Give it its own levels first.")
    if len(chain) >= MOST:
        raise Refused("{} levels are the most a paper can have.".format(MOST))
    check_name(values["name"], chain)
    following = next((step for step in chain if step.pk == before), None)
    if before is not None and following is None:
        raise Refused(STALE)
    place = following.order if following else (chain[-1].order if chain else 0) + 1
    make_room(kind, city_id, place)
    step = Step(kind=kind, city_id=city_id, order=place)
    fill(step, values)
    log(user, "Added \"{}\" as level {}".format(step.name, chain.index(following) + 1 if following else len(chain) + 1),
        kind, city_id, step, after=told(fresh(step)))
    return step


def own_level(chain, step_id):
    step = next((one for one in chain if one.pk == step_id), None)
    if step is None:
        raise Refused(STALE)
    return step


def place_of(step_id):
    """(kind, city id) of a level."""
    found = Step.objects.filter(pk=step_id).values_list("kind", "city_id").first()
    if found is None:
        raise Refused(STALE)
    return found


@transaction.atomic
def change(user, step_id, values, seen=None):
    kind, city_id = place_of(step_id)
    chain = locked(kind, city_id, seen)
    step = own_level(chain, step_id)
    check_name(values["name"], chain, step.pk)
    before = told(step)
    fill(step, values)
    after = told(fresh(step))
    lines = {name: [before[name], after[name]] for name in after if before[name] != after[name]}
    if lines:
        log(user, "Changed \"{}\": {}".format(before["Name"], ", ".join(name.lower() for name in lines)), kind, city_id, step,
            changes=lines)
    return step


def move_block(chain, step, up, waiting):
    """Why two neighbouring levels cannot change places now, or "". `waiting`: {level id: papers waiting there}. A paper at
    the second of the two has passed the first, so it would be asked for the same check again."""
    position = chain.index(step)
    other = position - 1 if up else position + 1
    if not 0 <= other < len(chain):
        return "first" if up else "last"
    second = chain[max(position, other)]
    count = waiting.get(second.pk, 0)
    return "{} paper{} at {}: levels change places only when none waits there".format(
        count, " waits" if count == 1 else "s wait", second.name) if count else ""


@transaction.atomic
def move(user, step_id, up, seen=None):
    kind, city_id = place_of(step_id)
    chain = locked(kind, city_id, seen)
    step = own_level(chain, step_id)
    why = move_block(chain, step, up, waiting_at(chain, kind, city_id))
    if why:
        raise Refused("Not moved: {}.".format({"first": "it is already the first level", "last": "it is already the last level"}.get(why, why)))
    other = chain[chain.index(step) + (-1 if up else 1)]
    first, second = sorted((step.order, other.order))
    swap = {first: second, second: first}

    def changed(order, status):
        if status in OPEN_STATUSES:         # has passed at most one of the two: both look at it again
            return first if order in swap else order
        return order if status == VERIFIED else swap.get(order, order)

    Step.objects.filter(pk=step.pk).update(order=Step.objects.filter(kind=kind, city_id=city_id).aggregate(top=Max("order"))["top"] + SPARE)
    Step.objects.filter(pk=other.pk).update(order=step.order)
    Step.objects.filter(pk=step.pk).update(order=other.order)
    renumber(papers(kind, city_id), changed)
    log(user, "Moved \"{}\" {} \"{}\"".format(step.name, "before" if up else "after", other.name), kind, city_id, step)
    return step


@transaction.atomic
def switch_off(user, step_id, seen=None):
    """The papers waiting at the level move on to the next one; at the last level they become verified."""
    kind, city_id = place_of(step_id)
    chain = locked(kind, city_id, seen)
    step = own_level(chain, step_id)
    if len(chain) == 1:
        raise Refused("\"{}\" is the last level of {}. {}".format(
            step.name, KIND_NAMES[kind].lower(), "Go back to the levels of every city instead." if city_id else "A paper needs at least one level."))
    count = waiting_at(chain, kind, city_id).get(step.pk, 0)
    Step.objects.filter(pk=step.pk).update(is_active=False)
    line_up(kind, city_id)
    log(user, "Switched off \"{}\" ({} paper{} moved on)".format(step.name, count, "" if count == 1 else "s"), kind, city_id, step)
    return count


@transaction.atomic
def switch_on(user, step_id, seen=None):
    """The level is back at its place. Papers that are already past it, and verified ones, stay as they are."""
    kind, city_id = place_of(step_id)
    chain = locked(kind, city_id, seen)
    step = Step.objects.get(pk=step_id)
    if step.is_active:
        raise Refused(STALE)
    if city_id and not chain:
        raise Refused("This city uses the levels of every city. Give it its own levels first.")
    if len(chain) >= MOST:
        raise Refused("{} levels are the most a paper can have.".format(MOST))
    check_name(step.name, chain)
    Step.objects.filter(pk=step.pk).update(is_active=True)
    log(user, "Switched on \"{}\" again".format(step.name), kind, city_id, step)
    return step


@transaction.atomic
def own_chain(user, kind, city_id, seen=None):
    """A copy of the common levels for one city, with the same numbers, so nothing changes for its papers until a level is
    changed. Levels the city had before are used again."""
    if locked(kind, city_id, seen):
        raise Refused(STALE)
    common = active(kind, None)
    if not common:
        raise Refused("There are no levels to copy.")
    old = list(Step.objects.filter(kind=kind, city_id=city_id).order_by("order"))
    top = max([step.order for step in old + common]) + SPARE
    for number, step in enumerate(old):
        Step.objects.filter(pk=step.pk).update(order=top + number)
    for level in common:
        step = old.pop(0) if old else Step(kind=kind, city_id=city_id)
        step.order, step.is_active = level.order, True
        fill(step, dict({field: getattr(level, field) for field in ("name", "group", "due_days", "allow_exception", "needs_monitoring",
                                                                   "needs_agreement")},
                        people=list(level.people.all()), mailed=steps.responsible(level, city_id) if level.responsible.all() else ()))
    log(user, "Given levels of its own, copied from those of every city", kind, city_id)


def same_levels(own, common):
    """{order in the city's chain: order in the common one}: the same name and team, else the same team."""
    pairs, free = {}, list(common)
    for alike in (lambda one, other: (one.name.lower(), one.group_id) == (other.name.lower(), other.group_id),
                  lambda one, other: one.group_id == other.group_id):
        for step in own:
            other = next((level for level in free if alike(step, level)), None) if step.order not in pairs else None
            if other is not None:
                pairs[step.order] = other.order
                free.remove(other)
    return pairs


@transaction.atomic
def common_chain(user, kind, city_id, seen=None):
    """Back to the levels of every city. Each waiting paper keeps the checks it has and waits at the first common level
    that has not passed it; nothing is verified without every common level."""
    own, common = locked(kind, city_id, seen), active(kind, None)
    if not own or not common:
        raise Refused(STALE)
    rows, pairs = papers(kind, city_id), same_levels(own, common)
    orders = [step.order for step in common]

    def changed(order, status):
        if status in OPEN_STATUSES:
            return orders[0]                # put right below for the papers that wait now
        if status == VERIFIED:
            return pairs.get(order) or orders[-1]
        return pairs.get(order) or (orders[0] if status else order if order >= SPARE else order + SPARE)

    renumber(rows, changed)
    Step.objects.filter(kind=kind, city_id=city_id).update(is_active=False)
    waiting = list(Item.objects.filter(kind=kind, city_id=city_id, status__in=OPEN_STATUSES))
    passed = steps.passed_now(waiting)
    for item in waiting:
        left = [order for order in orders if order not in passed.get(item.pk, ())]
        item.step_order = left[0] if left else orders[-1] + 1
        item.save(update_fields=["step_order"])
    line_up(kind, None)
    log(user, "Back to the levels of every city", kind, city_id)


@transaction.atomic
def set_rules(user, rows):
    """{city id: (monitoring rule, bill needs agreement)}: save the cities whose rules changed; returns how many."""
    names, done = dict(RULE_WORDS), 0
    for setting in CitySetting.objects.select_for_update().filter(city__in=list(rows)).order_by("id"):
        rule, needs = rows[setting.city_id]
        if rule not in names:
            raise Refused("Choose when a visit counts as monitored.")
        lines = {}
        if rule != setting.monitoring_rule:
            lines["A phase is monitored when"] = [names[setting.monitoring_rule], names[rule]]
        if needs != setting.bill_needs_agreement:
            lines["Agreement verified before a bill"] = ["yes" if setting.bill_needs_agreement else "no", "yes" if needs else "no"]
        if lines:
            setting.monitoring_rule, setting.bill_needs_agreement, setting.updated_by = rule, needs, user
            setting.save()
            log(user, "Changed the rules of the city", CHALLAN, setting.city_id, changes=lines)
            done += 1
    return done


# -- the page -----------------------------------------------------------------------

def waiting_at(chain, kind, city_id):
    """{level id: papers waiting there}."""
    found = Counter()
    for order in papers(kind, city_id).filter(status__in=OPEN_STATUSES).values_list("step_order", flat=True):
        step = next((step for step in chain if step.order >= order), None)
        if step is not None:
            found[step.pk] += 1
    return found


def held_at(chain, city_id):
    """{level id: house lines that wait for their challan to come again}."""
    rows = papers(CHALLAN_HOUSE, city_id).filter(status__in=OPEN_STATUSES, record_uuid__in=steps.sent_back_challans())
    return Counter(next((step.pk for step in chain if step.order >= order), None) for order in rows.values_list("step_order", flat=True))


def sentence(kind, chain):
    """The chain in one line: "Challan: Data team, then Accounts 1 (monitoring first), then Accounts 2"."""
    def words(step):
        first = [name for field, name in (("needs_monitoring", "monitoring"), ("needs_agreement", "agreements")) if getattr(step, field)]
        return step.name + (" ({} first)".format(" and ".join(first)) if first and kind == CHALLAN else "")

    return "{}: {}".format(KIND_NAMES[kind], ", then ".join(words(step) for step in chain)) if chain else ""


class Staff:
    """Everybody who can sign in, with their teams, read once for a page."""

    def __init__(self):
        self.users = list(User.objects.filter(is_active=True).prefetch_related("groups").order_by("first_name", "username"))

    def deciding(self, step):
        people = steps.chosen(step)
        return [user for user in self.users if (user.pk in people if people else
                                                step.group_id in {group.pk for group in user.groups.all()})]

    @staticmethod
    def covers(user, city_name):
        return user.is_superuser or city_name.strip() in {group.name.split(":")[-1].strip() for group in user.groups.all()}


def short_cities(chain, deciding, cities):
    """Cities where the levels cannot be passed by different people: some of them have fewer people than levels."""
    short = []
    for name in cities:
        sets = [{user.pk for user in deciding[step.pk] if Staff.covers(user, name)} for step in chain]
        if any(len(set().union(*some)) < len(some) for size in range(2, len(sets) + 1) for some in combinations(sets, size)):
            short.append(name)
    return short


def warnings(step, deciding, cities, every_city):
    """What is wrong with one level, in plain words. `cities`: names of those whose papers pass it."""
    if not deciding:
        return ["Nobody who can sign in decides here, so papers stop at this level."]
    found = []
    nowhere = [person(user) for user in deciding if not any(Staff.covers(user, name) for name in every_city)]
    if nowhere:
        found.append("{} cover{} no city, so nothing reaches them. Add a city to their teams in admin.".format(
            ", ".join(nowhere), "s" if len(nowhere) == 1 else ""))
    empty = [name for name in cities if not any(Staff.covers(user, name) for user in deciding)]
    if empty:
        found.append("Nobody decides here for {}.".format(", ".join(empty)))
    outside = [person(user) for user in mailed(step) if user.pk not in {one.pk for one in deciding}]
    if outside:
        found.append("{} get{} the emails but cannot decide here.".format(", ".join(outside), "s" if len(outside) == 1 else ""))
    return found


def card(step, chain, kind, city_id, counts, held, deciding, cities, every_city):
    count, position = counts.get(step.pk, 0), chain.index(step)
    following = chain[position + 1] if position + 1 < len(chain) else None
    mail = mailed(step)
    blocks = {up: move_block(chain, step, up, counts) for up in (True, False)}
    return {
        "step": step, "key": str(step.pk), "position": position + 1, "chosen": sorted(person(user) for user in step.people.all()),
        "team": sorted(person(user) for user in deciding), "waiting": count, "held": held.get(step.pk, 0),
        "mailed": sorted(person(user) for user in mail),
        "mailed_city": sorted("{} ({})".format(person(row.user), row.city) for row in step.responsible.all() if row.is_active and row.city_id),
        "mail_falls_to": "" if mail else "the people chosen above" if step.people.all() else "the To contacts of the daily email",
        "asks": [words for field, words in (("needs_monitoring", "monitoring done"), ("needs_agreement", "agreements verified"))
                 if kind == CHALLAN and getattr(step, field)],
        "up": not blocks[True], "down": not blocks[False],
        "blocked": sorted({why for why in blocks.values() if why not in ("", "first", "last")}),
        "only": len(chain) == 1, "moves_to": following.name if following else "",
        "warnings": warnings(step, deciding, cities, every_city),
    }


def put_aside(kind, city_id, chain):
    """The levels that are off, each with the place it would take again."""
    rows = list(Step.objects.filter(kind=kind, city_id=city_id, is_active=False).select_related("group").order_by("order"))
    for step in rows:
        before = [level.name for level in chain if level.order < step.order]
        step.place = "after {}".format(before[-1]) if before else "before {}".format(chain[0].name) if chain else ""
    return rows


def picture(kind, city_id):
    """Everything the page shows of one kind, for every city or for one."""
    from master.models import City

    chain = active(kind, city_id)
    own = bool(chain) or not city_id
    chain_city = city_id if own else None
    chain = chain or active(kind, None)
    names = {city.id: city.name.city_name for city in City.objects.select_related("name")}
    with_papers = set(papers(kind, chain_city).order_by().values_list("city_id", flat=True).distinct())
    cities = sorted(names[pk] for pk in ({city_id} if city_id else with_papers))
    staff, counts = Staff(), waiting_at(chain, kind, city_id)
    deciding = {step.pk: staff.deciding(step) for step in chain}
    held = held_at(chain, city_id) if kind == CHALLAN_HOUSE else {}
    return {
        "own": own, "sentence": sentence(kind, chain), "mark": mark(kind, city_id),
        "cards": [card(step, chain, kind, chain_city, counts, held, deciding[step.pk], cities, names.values()) for step in chain],
        "short": short_cities(chain, deciding, cities), "full": len(chain) >= MOST,
        "off": put_aside(kind, chain_city, chain) if own else [],
        "others": [{"id": pk, "name": names[pk]} for pk in sorted(own_cities(kind), key=names.get)] if not city_id else [],
        "waiting": sum(counts.values()),
    }


def changes(kind, city_id, shown=30):
    """The last changes of these levels, newest first: of every city and, for one city, its own beside them."""
    rows = LevelChange.objects.filter(kind=kind).select_related("user", "city__name")
    return [{"when": row.created_on, "who": person(row.user) if row.user else "Deploy step", "what": row.what,
             "where": str(row.city) if row.city_id else "", "chain": row.detail.get("chain", ""),
             "lines": [{"name": name, "before": pair[0], "after": pair[1]} for name, pair in (row.detail.get("changes") or {}).items()]}
            for row in (rows.filter(Q(city=city_id) | Q(city=None)) if city_id else rows)[:shown]]
