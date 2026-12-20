"""Fixtures: verification's case (a city, a slum, seeded levels) and helpers that build the monitoring list."""

import datetime

from django.utils import timezone

from monitoring.models import Entry
from monitoring.services import build
from survey.models import Record
from verification.tests.support import DAY, NOW, Case, moment, monitoring_visit  # noqa: F401 (re-exported)


class MonitoringCase(Case):
    def setUp(self):
        super().setUp()
        self.household()

    def build(self, now=NOW):
        return build.refresh_city(self.city, now)

    def entries(self, **filters):
        return {(entry.household_uuid, entry.phase): entry for entry in Entry.objects.filter(**filters)}

    def entry(self, phase="p1", house="hh-42"):
        return Entry.objects.get(household_uuid=house, phase=phase)

    def touch(self, record, by="asha@shelter", modified_by=None, modified=None):
        Record.objects.filter(pk=record.pk).update(
            created_by=by, last_modified_by=modified_by or by, last_modified_at=modified or record.created_at)

    def another_house(self, number="7"):
        """A second household, so the first build is not the one a test cares about."""
        uuid = "hh-" + number
        self.household(uuid, number, "Other Person")
        self.toilet(uuid, p1=DAY(2026, 12, 9))
        return uuid


def at(*parts):
    return timezone.make_aware(datetime.datetime(*parts))


class ListCase(MonitoringCase):
    """Entries written straight into the table, for tests of the list, the page and the mail."""

    def put(self, house, phase, given, number=None, state="missing", slum=None, challan="not_checked", **fields):
        from monitoring import cycles
        defaults = {
            "slum": slum or self.slum, "city": self.city, "house_number": number or house.replace("hh-", ""),
            "given": given, "first_given": given, "cycle_start": cycles.cycle_of(given).start, "state": state,
            "challan_state": challan, "built_on": NOW, "first_seen_on": NOW,
        }
        defaults.update(fields)
        return Entry.objects.create(household_uuid=house, phase=phase, **defaults)

    def sample(self):
        """6-20 Dec cycle: house 12 wants P1+P2, 14 P1, 7 (earlier cycle) P2; 20 is done."""
        self.put("hh-12", "p1", DAY(2026, 12, 8))
        self.put("hh-12", "p2", DAY(2026, 12, 9))
        self.put("hh-14", "p1", DAY(2026, 12, 10))
        self.put("hh-7", "p2", DAY(2026, 12, 4))
        self.put("hh-20", "p1", DAY(2026, 12, 11), state="ok")
