"""When each layer of a slum was uploaded and last modified, read from the change history (ComponentChange). Staff only."""

from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from component.boundaries import BOUNDARY_CODE
from component.models import ComponentChange

SAME_SAVE = timedelta(minutes=5)  # an upload writes its rows just before its history entry


def shown(moment):
    return timezone.localtime(moment).strftime("%d %b %Y")


def touched(row):
    """(codes, names) of the layers one history row is about."""
    details = row.details or {}
    if row.kind != ComponentChange.UPLOAD:
        return [], [row.component_name]
    codes = list(details.get("parsed") or [])
    if (details.get("boundary") or {}).get("layer"):
        codes.append(BOUNDARY_CODE)
    return codes, []


def history_of(slum):
    """The slum's own rows, and the city boundary uploads that included it, oldest first."""
    rows = list(ComponentChange.objects.filter(slum=slum).select_related("changed_by"))
    if slum.electoral_ward and slum.electoral_ward.administrative_ward:
        for row in ComponentChange.objects.filter(
                slum=None, city=slum.electoral_ward.administrative_ward.city, kind=ComponentChange.UPLOAD,
                component_name__startswith="slum boundaries").select_related("changed_by"):
            old = ((row.details or {}).get("boundary") or {}).get("old") or []
            if any(one.get("slum") == slum.id for one in old):
                rows.append(row)
    return sorted(rows, key=lambda row: (row.created_on, row.id))


def layer_dates(slum, layers):
    """{Metadata id: {"uploaded": text, "modified": text}} for the slum's layers."""
    first_record = ComponentChange.objects.order_by("created_on").values_list("created_on", flat=True).first()
    first, last = {}, {}
    ids = {}
    for layer in layers:
        ids[layer.code] = ids[layer.name] = layer.id
    for row in history_of(slum):
        codes, names = touched(row)
        for key in codes + names:
            layer_id = ids.get(key)
            if layer_id is None:
                continue
            # "new" is kept with each upload; without it the layer may have been there before.
            first.setdefault(layer_id, (row, key in ((row.details or {}).get("new") or [])))
            if row.kind != ComponentChange.DELETE:
                last[layer_id] = row

    saved = dict(slum.components.filter(metadata__in=layers).order_by().values_list("metadata").annotate(Max("updated_on")))
    dates = {}
    for layer in layers:
        if layer.id in first:
            row, is_new = first[layer.id]
            uploaded = "Uploaded {}{}".format("" if is_new else "on or before ", shown(row.created_on))
        elif first_record:
            uploaded = "Uploaded before {}".format(shown(first_record))
        else:
            uploaded = "Upload date not recorded"
        row = last.get(layer.id)
        modified = "No change recorded since" if first_record else ""
        if row:
            modified = "Last modified {}{}".format(
                shown(row.created_on), " by {}".format(row.changed_by.get_username()) if row.changed_by else "")
        # A component edited straight in admin has no history entry, only its own date.
        if saved.get(layer.id) and (not row or saved[layer.id] > row.created_on + SAME_SAVE):
            modified = "Last modified {}".format(shown(saved[layer.id]))
        dates[layer.id] = {"uploaded": uploaded, "modified": modified}
    return dates
