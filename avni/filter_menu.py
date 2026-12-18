"""The filter menu: one ordered list of every filter a preset offers on the mobile map.

Before this the app decided the order itself: forms first, then pre/post, then "Required forms",
then the answer questions, with the names of its built-in filters fixed in code. A preset with a
menu is drawn exactly as the menu says instead: each line names one filter by a key, and carries
its place, an optional name of its own, an optional heading to sit under, and whether it shows.

The keys, which the app works out the same way for each of its filters (gis/filterMenu.js):

    duplicates              houses registered more than once
    form:<form id>          a form, Filled / Not filled
    stage:<form id>         how far a form's stages have got
    pair:<preset form id>   a pre form and its post form
    followup:<rule id>      a follow-up rule
    required                "Required forms"
    anomaly                 "Filled but not occupied"
    filledby:<form id>      which login filled a required form
    rule:<filter id>        a custom filter
    concept:<concept uuid>  an answer question

A filter the menu does not list still shows, after the listed ones, so a newly added question is
never lost. A preset with no menu lines sends no menu, and the app keeps its own order.
"""

from django.db import IntegrityError, transaction
from django.db.models import Max

from avni.models import (
    AvniFilterMenuItem,
    AvniFilterPreset,
    AvniFollowUpRule,
    AvniMapFilter,
    AvniRuleFilter,
    AvniRuleFilterRow,
    AvniStageFilter,
)

STEP = 10


def has_occupancy(preset):
    answers = [answer for answer in (preset.occupied_answers or []) if str(answer).strip()]
    return preset.occupancy_question_id is not None and bool(answers)


def candidates(preset):
    """[(key, description)] for every filter the preset offers now, in the order the app used before menus."""
    items = list(
        preset.items.select_related("mapping", "mapping__form").prefetch_related("stages").order_by("order", "id"))
    found = [("duplicates", "Duplicates")]
    for item in items:
        if not item.show_as_filter:
            continue
        found.append(("form:" + item.filter_id, "Form: " + item.display_label))
        if item.stages.all():
            found.append(("stage:" + item.filter_id, "Stage: " + item.display_label))
    for item in items:
        if item.pairs_with_id:
            found.append(("pair:{}".format(item.id), "Pre/post: " + item.display_label))
    rules = AvniFollowUpRule.objects.filter(item__preset=preset, is_active=True).order_by("item__order", "id")
    found.extend(("followup:{}".format(rule.id), "Follow-up: " + rule.label) for rule in rules)
    required = [item for item in items if item.is_required]
    if required:
        found.append(("required", "Required forms"))
    if has_occupancy(preset):
        found.append(("anomaly", "Filled but not occupied"))
    if preset.offer_filled_by:
        found.extend(("filledby:" + item.filter_id, "Filled by: " + item.display_label) for item in required)
    custom = AvniRuleFilter.objects.filter(preset=preset, is_active=True).order_by("id")
    found.extend(("rule:{}".format(rule_filter.id), "Custom: " + rule_filter.label) for rule_filter in custom)
    questions = AvniMapFilter.objects.filter(is_active=True).order_by("order", "concept_name")
    found.extend(("concept:" + question.concept_uuid, "Question: " + question.concept_name) for question in questions)
    return found


@transaction.atomic
def sync_menu(preset):
    """Add a line for every filter the menu does not list yet, after the last one. Returns how many were added.

    Never moves, renames, hides or removes a line: the order and names an admin set are theirs.
    """
    existing = {row.key: row for row in AvniFilterMenuItem.objects.filter(preset=preset)}
    last = max([row.order for row in existing.values()] or [0])
    added = 0
    for key, description in candidates(preset):
        row = existing.get(key)
        if row is None:
            last += STEP
            try:
                with transaction.atomic():  # a savepoint: two saves at once may both add this line
                    AvniFilterMenuItem.objects.create(preset=preset, key=key, description=description[:300], order=last)
                added += 1
            except IntegrityError:
                pass  # the other one added it
        elif row.description != description[:300]:
            row.description = description[:300]
            row.save(update_fields=["description"])
    return added


@transaction.atomic
def arrange_menu(preset, layout):
    """Put the menu in the order of layout, [(heading, [keys])]. Names and hidden lines are kept.

    A line the layout does not name follows, in the order it had, keeping its heading.
    """
    rows = {row.key: row for row in AvniFilterMenuItem.objects.filter(preset=preset).order_by("order", "id")}
    placed = [(key, heading) for heading, keys in layout for key in keys if key in rows]
    named = {key for key, _ in placed}
    placed += [(key, row.heading) for key, row in sorted(rows.items(), key=lambda pair: (pair[1].order, pair[1].id))
               if key not in named]
    for index, (key, heading) in enumerate(placed, start=1):
        row = rows[key]
        row.order, row.heading = index * STEP, heading
        row.save(update_fields=["order", "heading"])


def stale_keys(preset):
    """Keys of menu lines whose filter no longer exists or is switched off; the app ignores them."""
    current = {key for key, _ in candidates(preset)}
    return set(AvniFilterMenuItem.objects.filter(preset=preset).values_list("key", flat=True)) - current


def sync_existing_menus(preset=None):
    """Bring every menu that already exists up to date; a preset without one is left to the app's own order."""
    presets = AvniFilterPreset.objects.filter(menu_items__isnull=False).distinct()
    if preset is not None:
        presets = presets.filter(id=preset.id)
    for one in presets:
        sync_menu(one)


def menu_of(preset):
    """The menu as the app reads it, or None when the preset has no menu lines."""
    rows = list(AvniFilterMenuItem.objects.filter(preset=preset).order_by("order", "id"))
    if not rows:
        return None
    return [{"key": row.key, "label": row.label.strip(), "heading": row.heading.strip(), "show": row.is_active}
            for row in rows]


@transaction.atomic
def copy_preset(preset):
    """The preset copied whole as its next version, switched off, so it can be changed and tried before it replaces this one."""
    highest = AvniFilterPreset.objects.filter(name=preset.name).aggregate(Max("version"))["version__max"]
    copy = AvniFilterPreset.objects.create(
        name=preset.name, version=highest + 1, is_active=False, notes=preset.notes,
        occupancy_question=preset.occupancy_question, occupied_answers=preset.occupied_answers,
        offer_filled_by=preset.offer_filled_by)
    # Everything below points inside the preset, so each copy is linked to the copies, not the originals.
    items = {}
    originals = list(preset.items.all())
    for item in originals:
        original_id = item.id
        item.pk, item.preset, item.pairs_with = None, copy, None
        item.save()
        items[original_id] = item
    for original in preset.items.exclude(pairs_with__isnull=True):
        if original.pairs_with_id in items:
            new = items[original.id]
            new.pairs_with = items[original.pairs_with_id]
            new.save(update_fields=["pairs_with"])
    for stage in AvniStageFilter.objects.filter(item__preset=preset):
        stage.pk, stage.item = None, items[stage.item_id]
        stage.save()
    renamed = {"pair:{}".format(old): "pair:{}".format(new.id) for old, new in items.items()}
    for rule in AvniFollowUpRule.objects.filter(item__preset=preset):
        old = rule.id
        rule.pk, rule.item = None, items[rule.item_id]
        rule.starts_with = items.get(rule.starts_with_id)
        rule.save()
        renamed["followup:{}".format(old)] = "followup:{}".format(rule.id)
    for rule_filter in AvniRuleFilter.objects.filter(preset=preset):
        old, rows = rule_filter.id, list(rule_filter.rows.all())
        rule_filter.pk, rule_filter.preset = None, copy
        rule_filter.save()
        for row in rows:
            AvniRuleFilterRow.objects.create(
                rule_filter=rule_filter, label=row.label, color=row.color, when=row.when, order=row.order)
        renamed["rule:{}".format(old)] = "rule:{}".format(rule_filter.id)
    lines = list(AvniFilterMenuItem.objects.filter(preset=preset))
    for line in lines:
        line.pk, line.preset, line.key = None, copy, renamed.get(line.key, line.key)
        line.save()
    if lines:
        sync_menu(copy)
    return copy
