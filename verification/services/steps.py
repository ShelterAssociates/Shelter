"""The chain of levels an item passes through, and who may decide at each."""

from verification.models import PASSES, Event, Responsible, Step


def chains():
    """{(kind, city id or None): [Step]} of the active levels, in order."""
    found = {}
    for step in Step.objects.filter(is_active=True).select_related("group").order_by("order", "id"):
        found.setdefault((step.kind, step.city_id), []).append(step)
    return found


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


def holds(user, step):
    return bool(user.is_superuser or step.group_id in group_ids(user))


def passed_other_level(user, item, step):
    """True when this user already passed this version of the item at another level."""
    return Event.objects.filter(
        item=item, user=user, kind__in=PASSES, fingerprint=item.fingerprint
    ).exclude(step_order=step.order).exists()


def may_decide(user, item, cache=None):
    """(allowed, reason). The user must hold the level, cover the city and not have passed another level."""
    step = due_step(item, cache)
    if step is None or not item.is_open:
        return False, "Nothing is waiting here"
    if not holds(user, step):
        return False, "This is waiting for {}".format(step.name)
    if not item.slum.has_permission(user):
        return False, "This slum is outside your cities"
    if passed_other_level(user, item, step):
        return False, "You already checked this at another level; a second person must do this one"
    return True, ""


def my_steps(user, cache=None):
    """Ids of the levels the user may decide at."""
    cache = cache if cache is not None else chains()
    return {step.id for steps in cache.values() for step in steps if holds(user, step)}


def responsible(step, city_id):
    """Users mailed for a level in a city: those named for the city, else those named for every city."""
    rows = Responsible.objects.filter(step=step, is_active=True, user__is_active=True).select_related("user")
    named = [row.user for row in rows if row.city_id == city_id]
    return named or [row.user for row in rows if row.city_id is None]
