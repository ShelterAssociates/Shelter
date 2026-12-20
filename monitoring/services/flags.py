"""The marks an entry carries: its date changed, someone else edited it after the cycle closed, its challan."""

from monitoring import cycles
from verification.models import REJECTED, VERIFIED


def edited_after_close(given, audit, holidays):
    """True when another person than the filler saved the entry after the first mail day of its cycle."""
    if not audit or not audit["modified_by"] or audit["modified_by"] == audit["created_by"] or audit["modified_at"] is None:
        return False
    return cycles.ist_day(audit["modified_at"]) > cycles.mail_days(cycles.cycle_of(given), holidays)[0]


def challan_state(statuses):
    """One word for the challans a house's phase is on: none, checked, sent back, or not checked yet."""
    if not statuses:
        return "no_challan"
    if REJECTED in statuses:
        return "sent_back"
    return "checked" if all(status == VERIFIED for status in statuses) else "not_checked"


def counted_start(given, audit, now, holidays, baseline):
    """First day of the cycle an entry counts in (baseline entries by their date; the rest by the filing rule)."""
    if baseline:
        return cycles.cycle_of(given).start, None
    filed = (audit or {}).get("modified_at") or now
    return cycles.counted_in(given, filed, holidays).start, filed


def date_moved(entry, given, audit, now, holidays):
    """Apply a changed date to an entry: remember the old one, count it again, mark it changed."""
    filed = (audit or {}).get("modified_at") or now
    entry.previous_given, entry.changed_on, entry.changes = entry.given, now, entry.changes + 1
    entry.given = given
    entry.cycle_start = cycles.counted_in(given, filed, holidays).start
    entry.filed_on, entry.baseline = filed, False
    entry.changed = given != entry.first_given
