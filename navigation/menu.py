"""The side menu of the signed-in user: the items of navigation/items.py as Admin → Menu items shows them."""

from django.urls import reverse

from navigation.items import BADGES, ITEMS, SECTIONS, Who, default_position

BADGE_WORDS = dict(BADGES)


def link_of(entry):
    return entry.link if entry.link.startswith("/") else reverse(entry.link)


def shown(entry, row, index):
    badge = row.badge if row else entry.badge
    words = (row.badge_text if badge == "other" else BADGE_WORDS.get(badge, "")) if row else BADGE_WORDS.get(badge, "")
    name = row.name if row and row.name else entry.name
    return {
        "key": entry.key, "name": name, "title": name if row and row.name else entry.title, "href": link_of(entry),
        "icon": row.icon if row else entry.icon, "badge": badge if words else "", "badge_words": words,
        "new_tab": entry.new_tab, "exact": entry.exact, "placement": row.placement if row else entry.placement,
        "section": row.section if row else entry.section,
        "order": (row.position if row else default_position(entry.key), index),
    }


def menu_for(user):
    """{"sections": [(label, [item])], "archived": [item]} with only what the user may see."""
    from django.db import DatabaseError, transaction

    from navigation.models import MenuItem

    try:
        with transaction.atomic():
            rows = {row.key: row for row in MenuItem.objects.all()}
    except DatabaseError:
        rows = {}
    who = Who(user)
    items = []
    for index, entry in enumerate(ITEMS):
        row = rows.get(entry.key)
        if (row.placement if row else entry.placement) == "hidden" or not entry.can_see(who):
            continue
        items.append(shown(entry, row, index))
    sections = []
    for key, label in SECTIONS:
        found = sorted((one for one in items if one["placement"] == "menu" and one["section"] == key), key=lambda one: one["order"])
        if found:
            sections.append(("" if key == "top" else label, found))
    archived = sorted((one for one in items if one["placement"] == "archived"), key=lambda one: one["order"])
    return {"sections": sections, "archived": archived}
