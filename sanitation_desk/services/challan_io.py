"""Everything safe_write needs to change a challan: read it live, plan the change, name the write."""

from avni.client import client
from sanitation_desk.services import budget, challan_plan, live, register, slum_view

KIND = "subject"
FORM_UUID = register.FORM_UUID
SUBJECT_TYPE = register.SUBJECT_TYPE
JUDGES_EVERYONE = ("date", "phase", "materials", "unvoid")


def form():
    return register.form()


def plan_for(slum, item, api, cache):
    """(the challan as AVNI holds it now, the plan for `item["wanted"]`). `cache` is shared across one preview."""
    wanted = item.get("wanted") or {}
    fetched = live.challan(item["uuid"], api)
    if fetched.get("ID") != item["uuid"]:
        plan = challan_plan.Plan(fetched)
        plan.errors.append("AVNI answered with another record. Nothing can be planned for it.")
        return fetched, plan
    slum_locations = cache.setdefault("locations", slum_view.locations(slum))
    if fetched.get("Location ID") not in slum_locations:
        plan = challan_plan.Plan(fetched)
        plan.errors.append("This challan does not belong to this slum.")
        return fetched, plan

    seen = item.get("seen")
    if seen and seen != live.modified(fetched):
        plan = challan_plan.Plan(fetched)
        plan.errors.append("This challan was changed in AVNI since you opened it ({} at {}). Close it and open it "
                           "again to see the current values.".format(live.modified_by(fetched) or "someone", live.modified(fetched)))
        return fetched, plan

    current = register.as_list((fetched.get("observations") or {}).get(register.HOUSEHOLDS))
    needed = challan_plan.unique(wanted.get("add"))
    if any(wanted.get(key) is not None for key in JUDGES_EVERYONE):
        needed = challan_plan.unique(current + needed)
    households, tracking = cache.setdefault("households", {}), cache.setdefault("tracking", {})
    for uuid in needed:
        if uuid in households:
            continue
        try:
            households[uuid] = live.household(uuid, api)
        except Exception as exc:  # noqa: BLE001 - an unknown uuid is a planning error, not a crash
            if getattr(exc, "status_code", None) not in (400, 404):
                raise
            households[uuid] = None
            continue
        tracking[uuid] = live.latest_tracking(households[uuid], api)
    if "challans" not in cache:
        cache["challans"] = live.challans_at(slum_locations, api)
    context = {
        "form": cache.setdefault("form", form()), "households": households, "tracking": tracking,
        "challans": cache["challans"], "last_change": last_change_by_others(fetched), "numbers": copy_numbers(current + challan_plan.unique(wanted.get("remove"))),
    }
    plan = challan_plan.build(fetched, wanted, context)
    if item.get("shift"):       # set by shifted_challans only: the shift itself is checked again on AVNI's own records
        from sanitation_desk.services import shifted_challans

        plan.errors.extend(shifted_challans.live_problems(item["shift"], fetched, cache, api))
    if not plan.errors and not plan.is_empty and not cache.get("written_only"):
        overlay(cache["challans"], fetched, plan)
    return fetched, plan


def last_change_by_others(fetched):
    """(AVNI's stamp, who) of the last change of this challan that was not the desk's own logged save. A phone's change
    that a desk save came after still counts: the way back goes through what each save found in AVNI."""
    from sanitation_desk.models import RecordChange

    stamp, who = live.modified(fetched), live.modified_by(fetched)
    own = {record.avni_modified_after: record for record in RecordChange.objects.filter(
        record_uuid=fetched.get("ID"), status="verified").exclude(avni_modified_after="").order_by("id")}
    newest = stamp, who
    while stamp in own:
        before = own.pop(stamp).before
        if not live.modified(before):
            return newest       # what was there before that save is not known: AVNI's own stamp, so that the warning is given
        stamp, who = live.modified(before), live.modified_by(before)
    return stamp, who


def accepted(cache, after):
    """While saving, the slum's challan list takes a challan only once AVNI holds it (`after`, the read-back), so a
    record that failed never changes how the later records of the same save are judged."""
    challans = cache.get("challans")
    if challans is None or not after:
        return
    kept = [challan for challan in challans if challan.get("ID") != after.get("ID")]
    if not after.get("Voided"):
        kept.append(after)
    challans[:] = kept


def overlay(challans, fetched, plan):
    """Put a planned result into the slum's challan list, so later items of the same save are judged against it."""
    after = dict(fetched, observations=dict(fetched.get("observations") or {}))
    for concept, value in plan.changes.items():
        if value is None:
            after["observations"].pop(concept, None)
        else:
            after["observations"][concept] = value
    for key, value in plan.top_level.items():
        if key == challan_plan.VOIDED:
            after[key] = value         # a void is on the record itself, not among its answers
        else:
            after["observations"][key] = value
    for index, challan in enumerate(challans):
        if challan.get("ID") == after.get("ID"):
            challans[index] = after
            return
    challans.append(after)


def copy_numbers(uuids):
    """{household uuid: number} from the synced copy, for households the plan names but does not read live."""
    from survey.models import Record

    rows = Record.objects.filter(kind="subject", external_id__in=list(uuids)).order_by("version")
    return {uuid: number for uuid, number in rows.values_list("external_id", "household_number") if number}


def refresh(record):
    """Bring the web app's copy of this challan up to date (one AVNI call)."""
    from sanitation_desk.services import copy_sync

    api = budget.Api(client())
    copy_sync.store("subject", [live.challan(record.record_uuid, api)], api)
