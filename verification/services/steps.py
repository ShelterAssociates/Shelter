"""The chain of levels an item passes through, and who may decide at each."""

from verification.models import CHALLAN, CHALLAN_HOUSE, FACTSHEET, MONITORING, PASSES, REJECTED, Event, Item, Responsible, Step

HELD = "The challan was sent back to the field team; its houses are checked when it comes again"


def chains():
    """{(kind, city id or None): [Step]} of the active levels, in order."""
    found = {}
    for step in Step.objects.filter(is_active=True).select_related("group").order_by("order", "id"):
        found.setdefault((step.kind, step.city_id), []).append(step)
    return found


def accepts_gaps(user, cache=None):
    """Whether the user holds a first level of household checks, the level that accepts a missing paper."""
    cache = cache if cache is not None else chains()
    return any(levels and kind in (CHALLAN_HOUSE, FACTSHEET, MONITORING) and holds(user, levels[0])
               for (kind, city), levels in cache.items())


def notes_gaps(user):
    """Whether the user may write to the city team about a missing paper: those who accept one, and superusers."""
    return user.is_superuser or accepts_gaps(user)


def chain(kind, city_id, cache=None):
    """A city with levels of its own uses those; every other city uses the levels of no city."""
    cache = cache if cache is not None else chains()
    return cache.get((kind, city_id)) or cache.get((kind, None)) or []


def due_step(item, cache=None):
    """The level the item waits at: the first one at or after its step order. None when no level is left."""
    for step in chain(item.kind, item.city_id, cache):
        if step.order >= item.step_order:
            return step
    return None


def next_step(item, step, cache=None):
    later = [other for other in chain(item.kind, item.city_id, cache) if other.order > step.order]
    return later[0] if later else None


def group_ids(user):
    if not hasattr(user, "vf_group_ids"):
        user.vf_group_ids = set(user.groups.values_list("id", flat=True))
    return user.vf_group_ids


def covers(user, slum):
    """The slum is in the user's cities; worked out once per slum and request."""
    if not hasattr(user, "vf_slums"):
        user.vf_slums = {}
    if slum.pk not in user.vf_slums:
        user.vf_slums[slum.pk] = slum.has_permission(user)
    return user.vf_slums[slum.pk]


def holds(user, step):
    return step.group_id in group_ids(user)


def passed_other_level(user, item, step):
    """True when this user already passed this version of the item at another level."""
    return Event.objects.filter(
        item=item, user=user, kind__in=PASSES, fingerprint=item.fingerprint
    ).exclude(step_order=step.order).exists()


def sent_back_challans(record_uuids=None):
    """Record ids of challans now sent back: their houses wait for the challan to come again."""
    rows = Item.objects.filter(kind=CHALLAN, status=REJECTED)
    if record_uuids is not None:
        rows = rows.filter(record_uuid__in=list(record_uuids))
    return set(rows.values_list("record_uuid", flat=True))


def held(item, sent_back=None):
    """True for a house on a challan that is sent back."""
    if item.kind != CHALLAN_HOUSE:
        return False
    found = sent_back if sent_back is not None else sent_back_challans([item.record_uuid])
    return item.record_uuid in found


def passed_by(user, items):
    """{item id: {(fingerprint, level)}} the user passed, for many items in one query."""
    found = {}
    rows = Event.objects.filter(user=user, kind__in=PASSES, item__in=[item.pk for item in items])
    for item_id, print_of, order in rows.values_list("item_id", "fingerprint", "step_order"):
        found.setdefault(item_id, set()).add((print_of, order))
    return found


def may_decide(user, item, cache=None, sent_back=None):
    """(allowed, reason). The user must hold the level, cover the city and not have passed another level."""
    step = due_step(item, cache)
    if step is None or not item.is_open:
        return False, "Nothing is waiting here"
    if held(item, sent_back):
        return False, HELD
    if not holds(user, step):
        return False, "This is waiting for {}".format(step.name)
    if not covers(user, item.slum):
        return False, "This slum is outside your cities"
    if passed_other_level(user, item, step):
        return False, "You already checked this at another level; a second person must do this one"
    return True, ""


def my_steps(user, cache=None):
    """Ids of the levels whose lists the user works through: the levels of their groups, nobody else's."""
    cache = cache if cache is not None else chains()
    every = [step for steps in cache.values() for step in steps]
    return {step.id for step in every if step.group_id in group_ids(user)}


def responsible(step, city_id):
    """Users mailed for a level in a city: those named for the city, else those named for every city."""
    rows = Responsible.objects.filter(step=step, is_active=True, user__is_active=True).select_related("user")
    named = [row.user for row in rows if row.city_id == city_id]
    return named or [row.user for row in rows if row.city_id is None]
