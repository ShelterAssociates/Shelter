"""Everything safe_write needs to change a tracking entry: read it live, plan the change, name the write."""

from avni import paths
from sanitation_desk.services import challan_plan, live, slum_view, tracking, tracking_plan

KIND = "program_encounter"
FORM_UUID = tracking.FORM_UUID
SUBJECT_TYPE = "Household"
SYNC_JOB = "subject_sync"


def form():
    return tracking.form()


def refused(fetched, message):
    plan = challan_plan.Plan(fetched)
    plan.label = "Tracking entry"
    plan.errors.append(message)
    return fetched, plan


def plan_for(slum, item, api, cache):
    """(the entry as AVNI holds it now, the plan). The household is read live to place the entry in this slum."""
    fetched = api.get_json(paths.program_encounter(item["uuid"]))
    if fetched.get("Encounter type") != tracking.ENCOUNTER_TYPE:
        return refused(fetched, "This record is a {} visit, not a tracking entry.".format(fetched.get("Encounter type")))
    household_uuid = str(fetched.get("Subject ID") or "")
    households = cache.setdefault("households", {})
    if household_uuid not in households:
        households[household_uuid] = live.household(household_uuid, api)
    household = households[household_uuid]
    if household.get("Location ID") not in cache.setdefault("locations", slum_view.locations(slum)):
        return refused(fetched, "This tracking entry does not belong to this slum.")
    seen = item.get("seen")
    if seen and seen != live.modified(fetched):
        return refused(fetched, "This entry was changed in AVNI since you opened it ({} at {}). Close it and open it again "
                                "to see the current values.".format(live.modified_by(fetched) or "someone", live.modified(fetched)))
    context = {"form": cache.setdefault("tracking_form", form()), "household_number": live.number(household)}
    return fetched, tracking_plan.build(fetched, item.get("wanted") or {}, context)


def refresh(record):
    """Queue a sync of the household, so the web app's copy and the mastersheet catch up within minutes.

    A household's whole tree is many AVNI calls, so this does not run inside the request.
    """
    from notification.services import queue

    uuids = record.household_uuids.split()
    if uuids:
        queue.enqueue(SYNC_JOB, {"subject_ids": uuids}, record.change_set.user)
