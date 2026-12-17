"""The household's program-encounter forms the desk can correct, and how each is read and planned.

Three forms hang off a household in the Sanitation program: the Toilet Material & Construction Tracking entry,
the older Household Level Daily Reporting entry, and the Family factsheet. All three are corrected the same way
(read live, plan, PUT, read back); a profile says what differs: the form, the visit type, the checks, the label.
"""

from collections import OrderedDict

from avni import paths
from avni.models import AvniForm
from avni_console.services import locks
from sanitation_desk.services import challan_plan, daily_rules, live, register, slum_view, tracking, tracking_plan, tracking_rules

SYNC_JOB = "subject_sync"
FACTSHEET_FORM = "2160b4e1-cfb4-4eb3-a838-3569f86dd70f"


class Profile(object):
    def __init__(self, key, label, title, noun, form_uuid, encounter_type, rules=None, phases=None):
        self.key, self.label, self.title, self.noun = key, label, title, noun
        self.form_uuid, self.encounter_type, self.rules, self.phases = form_uuid, encounter_type, rules, phases or []


PROFILES = OrderedDict((profile.key, profile) for profile in (
    Profile("tracking", "Tracking", "Toilet tracking", "tracking entry", tracking.FORM_UUID, register.TRACKING,
            rules=tracking_rules.warnings),
    Profile("daily", "Daily reporting", "Daily reporting", "daily reporting entry", locks.DAILY, "Daily Reporting",
            rules=daily_rules.warnings, phases=daily_rules.PHASES),
    Profile("factsheet", "Family factsheet", "Family factsheet", "family factsheet", FACTSHEET_FORM, "Family factsheet"),
))
BY_ENCOUNTER_TYPE = {profile.encounter_type: profile for profile in PROFILES.values()}


class Handler(object):
    """What safe_write needs for one of these forms."""

    KIND = "program_encounter"
    SUBJECT_TYPE = register.HOUSEHOLD_TYPE

    def __init__(self, profile):
        self.profile = profile
        self.FORM_UUID = profile.form_uuid

    def form(self):
        return AvniForm.objects.get(uuid=self.FORM_UUID)

    def refused(self, fetched, message):
        plan = challan_plan.Plan(fetched)
        plan.label = self.profile.label
        plan.errors.append(message)
        return fetched, plan

    def plan_for(self, slum, item, api, cache):
        """(the entry as AVNI holds it now, the plan). The household is read live to place the entry in this slum."""
        profile = self.profile
        fetched = api.get_json(paths.program_encounter(item["uuid"]))
        if fetched.get("Encounter type") != profile.encounter_type:
            return self.refused(fetched, "This record is a {} visit, not a {}.".format(fetched.get("Encounter type"), profile.noun))
        household_uuid = str(fetched.get("Subject ID") or "")
        households = cache.setdefault("households", {})
        if household_uuid not in households:
            households[household_uuid] = live.household(household_uuid, api)
        household = households[household_uuid]
        if household.get("Location ID") not in cache.setdefault("locations", slum_view.locations(slum)):
            return self.refused(fetched, "This {} does not belong to this slum.".format(profile.noun))
        seen = item.get("seen")
        if seen and seen != live.modified(fetched):
            return self.refused(fetched, "This entry was changed in AVNI since you opened it ({} at {}). Close it and open it "
                                "again to see the current values.".format(live.modified_by(fetched) or "someone", live.modified(fetched)))
        context = {"form": cache.setdefault("form:" + profile.key, self.form()), "household_number": live.number(household),
                   "profile": profile}
        return fetched, tracking_plan.build(fetched, item.get("wanted") or {}, context)

    def refresh(self, record):
        """Queue a sync of the household, so the web app's copy and the mastersheet catch up within minutes.

        A household's whole tree is many AVNI calls, so this does not run inside the request.
        """
        from notification.services import queue

        uuids = record.household_uuids.split()
        if uuids:       # one request for the whole save: requests still waiting are merged into one
            queue.enqueue(SYNC_JOB, {"subject_ids": uuids}, record.change_set.user, dedupe_key="sanitation-desk-households")


HANDLERS = OrderedDict((key, Handler(profile)) for key, profile in PROFILES.items())


def available():
    """The profiles whose form is in the form cache (a form not synced yet is simply not offered)."""
    cached = set(AvniForm.objects.filter(uuid__in=[profile.form_uuid for profile in PROFILES.values()]).values_list("uuid", flat=True))
    return [profile for profile in PROFILES.values() if profile.form_uuid in cached]
