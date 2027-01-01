"""The one path by which the desk changes AVNI.

preview   read live, plan, check; nothing is written and a draft is kept under a one-time token
confirm   reason and acknowledgements checked, token spent, rows saved as pending, then per record:
          busy? -> read again and compare AVNI's stamp -> plan again -> write -> read back and compare
          every answer -> log -> refresh the web app's copy

A record is never called saved unless the read-back matched. Whatever happens,
the rows written before the first AVNI call say what was attempted.
"""

import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.db.models import Q
from django.utils import timezone

from avni.client import client
from avni_console.services import payload, values
from sanitation_desk import permissions
from sanitation_desk.models import (MIN_REASON_LENGTH, REASON_CATEGORIES, ChangeSet, FieldChange, HouseholdNote,
                                    RecordChange)
from sanitation_desk.services import budget, challan_io, days, entries, live, old_date, register, rule_history

logger = logging.getLogger(__name__)

HANDLERS = dict({"challan": challan_io}, **entries.HANDLERS)
PREVIEW_MINUTES = 30
BUSY_MINUTES = 10
SAVED = ("verified", "unchanged", "dry_run")
WRITTEN = ("verified", "written", "unverified")      # AVNI was (or may have been) changed


class Refused(Exception):
    """The request cannot go ahead; the message is for the user. `redo`: the review itself must be read again."""

    def __init__(self, message, redo=False):
        super().__init__(message)
        self.redo = redo


def writes_enabled(user=None):
    """Whether saves reach AVNI: one switch for everyone (SANITATION_DESK_WRITES_ENABLED). Off, every save is a dry
    run, checked and logged but not sent. Who may save at all is permissions.can_save."""
    return getattr(settings, "SANITATION_DESK_WRITES_ENABLED", False) is True


def inline_limit():
    return int(getattr(settings, "SANITATION_DESK_INLINE_RECORDS", 10))


def default_api():
    return budget.Api(client())


# -- preview ------------------------------------------------------------------

def preview(user, slum, source, items, api=None):
    """Plan every item from live reads. {"token": str | None, "records": [plan dict + uuid]}.

    A token is given only when there is something to change and no hard error.
    """
    if not permissions.can_save(user) or not permissions.slum_allowed(user, slum):
        raise Refused(permissions.READ_ONLY)
    handler = HANDLERS[source]
    uuids = [item.get("uuid") for item in items]
    if len(set(uuids)) != len(uuids):
        raise Refused("The same record is in this review twice. Open it once.")
    if len(items) > inline_limit():
        raise Refused("At most {} records can be saved together here.".format(inline_limit()))
    api = api or default_api()
    try:
        purge_drafts()
    except Exception:  # noqa: BLE001 - housekeeping must never stop a preview
        logger.exception("Sanitation desk: old previews not purged")
    cache, planned = {}, []
    for item in items:
        fetched, plan = plan_item(handler, slum, item, api, cache)
        planned.append((item, fetched, plan))

    records = [dict(plan.as_dict(), empty=plan.is_empty) for item, fetched, plan in planned]
    changing = [(item, fetched, plan) for item, fetched, plan in planned if not plan.is_empty]
    notice = rule_history.notice(handler.FORM_UUID)
    if any(plan.errors for item, fetched, plan in planned) or not changing:
        return {"token": None, "records": records, "rule_notice": notice, "dry_run": not writes_enabled(user)}

    change_set = ChangeSet.objects.create(
        user=user, slum=slum, city=city_of(slum), source=source, token=secrets.token_hex(24),
        record_count=len(changing), rule_notice=notice, dry_run=not writes_enabled(user),
    )
    for item, fetched, plan in changing:
        RecordChange.objects.create(
            change_set=change_set, kind=handler.KIND, record_uuid=plan.record_uuid, form_uuid=handler.FORM_UUID,
            label=plan.label, slum=slum, household_uuids=" ".join(plan.household_uuids),
            household_numbers=", ".join(plan.household_numbers)[:1000],
            plan={"item": item, "planned": plan.as_dict()}, before=fetched,
            avni_modified_before=plan.modified, warnings=plan.warnings,
        )
    return {"token": change_set.token, "records": records, "rule_notice": notice, "dry_run": not writes_enabled(user)}


def city_of(slum):
    try:
        return slum.electoral_ward.administrative_ward.city
    except AttributeError:
        return None


# -- confirm ------------------------------------------------------------------

def confirm(user, token, acknowledged, category, reason, note="", api=None):
    """Save a previewed change. Raises Refused (nothing written, the preview stays usable) or returns the ChangeSet."""
    change_set = ChangeSet.objects.filter(token=token, user=user).first() if token else None
    if change_set is None:
        raise Refused("This review is not yours or no longer exists. Review the changes again.", redo=True)
    if change_set.token_spent or change_set.status != "draft":
        raise Refused("This review was already saved. Nothing was sent again.", redo=True)
    if timezone.now() - change_set.created_on > timedelta(minutes=PREVIEW_MINUTES):
        raise Refused("This review is older than {} minutes. Review the changes again.".format(PREVIEW_MINUTES), redo=True)
    if not permissions.can_save(user) or (change_set.slum and not permissions.slum_allowed(user, change_set.slum)):
        raise Refused(permissions.READ_ONLY)
    reason = (reason or "").strip()
    if category not in dict(REASON_CATEGORIES):
        raise Refused("Choose why this change is needed.")
    if len(reason) < MIN_REASON_LENGTH:
        raise Refused("Write the reason in at least {} characters.".format(MIN_REASON_LENGTH))
    acknowledged = set(acknowledged or ())
    records = list(change_set.records.all())
    missing = [warning["text"] for record in records for warning in record.warnings if warning["key"] not in acknowledged]
    if missing:
        raise Refused("Tick every warning before saving: " + "; ".join(missing))

    if change_set.dry_run != (not writes_enabled(user)):
        # The review promised a dry run (or a real save) and saving was switched since: what was shown is not what
        # would happen now.
        raise Refused("Saving to AVNI was switched {} since you reviewed this. Nothing was sent. Review the changes "
                      "again.".format("off" if change_set.dry_run is False else "on"), redo=True)
    if not ChangeSet.objects.filter(pk=change_set.pk, token_spent=False).update(token_spent=True):
        raise Refused("This review was already saved. Nothing was sent again.", redo=True)
    change_set.token_spent = True
    change_set.reason, change_set.reason_category = reason, category
    change_set.confirmed_on, change_set.status = timezone.now(), "running"
    change_set.dry_run = not writes_enabled(user)
    change_set.save(update_fields=["reason", "reason_category", "confirmed_on", "status", "dry_run"])

    api = api or default_api()
    handler, cache, notes = HANDLERS[change_set.source], {"written_only": not change_set.dry_run}, []
    for record in records:
        record.acknowledged = True
        try:
            process(change_set, record, handler, acknowledged, api, cache)
        except budget.Busy as exc:
            finish(record, "failed" if record.status == "pending" else record.status, str(exc))
        except Exception as exc:  # noqa: BLE001 - one record's failure must not hide the others' outcome
            logger.exception("Sanitation desk: record %s of change %s stopped", record.record_uuid, change_set.pk)
            finish(record, "failed" if record.status == "pending" else record.status,
                   "{}: {}".format(type(exc).__name__, exc))
        if record.status in ("verified", "written", "unverified"):
            try:
                refresh_copy(change_set.source, record)
            except Exception as exc:  # noqa: BLE001 - the change stands; the copy catches up at the next sync
                notes.append("{}: the web app's copy was not refreshed ({}).".format(record.label, exc))
    try:
        leave_notes(change_set, records, user, note)
    except Exception as exc:  # noqa: BLE001 - the writes are done; a note must never hide their outcome
        logger.exception("Sanitation desk: notes of change %s not saved", change_set.pk)
        notes.append("The note was not saved ({}).".format(exc))
    close(change_set, records, notes)
    return change_set


def lock_name(record_uuid):
    return "sanitation-desk:" + record_uuid


def process(change_set, record, handler, acknowledged, api, cache):
    """Write one record, holding a lock on it from the last read to the read-back, so two saves never interleave."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtext(%s))", [lock_name(record.record_uuid)])
        if not cursor.fetchone()[0]:
            return finish(record, "failed", "This record is being saved by someone else right now. Nothing was written. "
                                            "Try again in a minute.")
    try:
        return write_one(change_set, record, handler, acknowledged, api, cache)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtext(%s))", [lock_name(record.record_uuid)])


def write_one(change_set, record, handler, acknowledged, api, cache):
    holder = busy(record.record_uuid, exclude=change_set)
    if holder is not None:
        return finish(record, "failed", "{} is saving this record right now. Try again in a few minutes.".format(holder))
    record.started_on = timezone.now()
    record.save(update_fields=["started_on", "acknowledged"])

    fetched, plan = plan_item(handler, change_set.slum, record.plan["item"], api, cache)
    if live.modified(fetched) != record.avni_modified_before:
        return finish(record, "conflict", "This record was changed in AVNI after you reviewed it ({} at {}). "
                      "Nothing was written. Open it again to see the current values.".format(
                          live.modified_by(fetched) or "someone", live.modified(fetched)))
    if plan.errors:
        return finish(record, "conflict", "This can no longer be saved: " + " ".join(plan.errors))
    fresh = [warning["text"] for warning in plan.warnings if warning["key"] not in acknowledged]
    if fresh:
        return finish(record, "conflict", "The checks changed after you reviewed this: {}. Nothing was written. "
                      "Review the change again.".format("; ".join(fresh)))
    record.before = fetched
    record.save(update_fields=["before"])
    if plan.is_empty:
        return finish(record, "unchanged")
    if change_set.dry_run:
        log_fields(record, plan)       # what would have been written, logged as a dry run
        return finish(record, "dry_run")

    path = payload.PATH_BUILDERS[handler.form().form_type](record.record_uuid)
    reserve = getattr(api, "reserve", None)
    if reserve:
        reserve(3)      # the read below, the write and its read-back: never send a write that cannot be checked
    # Planning read the households and their tracking entries; look once more, right before the write.
    if live.modified(api.get_json(path)) != live.modified(fetched):
        return finish(record, "conflict", "This record was changed in AVNI while it was being checked. "
                      "Nothing was written. Open it again to see the current values.")
    error, uncertain = send(handler, record.record_uuid, fetched, plan, api)
    if error and not uncertain:
        return finish(record, "failed", error)
    log_fields(record, plan)       # sent, or perhaps sent: the field rows say what was asked of AVNI
    record.status = "written"
    record.save(update_fields=["status"])
    try:
        after = api.get_json(path)
    except Exception as exc:  # noqa: BLE001 - the write may have gone through; only the check is missing
        return finish(record, "written", "{}AVNI could not be read back to check it: {}".format(
            "The write did not answer ({}). ".format(error) if error else "Written, but ", exc))
    if uncertain and live.modified(after) == live.modified(fetched):
        # AVNI did not answer, and right after it still shows the earlier version: it may still be applying the
        # write, so this is not a failure yet. "Check against AVNI" on the change log settles it later.
        return finish(record, "written", "{} AVNI did not confirm the write and still shows the earlier version; it may still "
                      "be applying it. Use “check against AVNI” on this change in a few minutes.".format(error))
    settle(record, handler, fetched, after, plan.changes, plan.top_level)
    if record.status in ("verified", "unverified") and hasattr(handler, "accepted"):
        handler.accepted(cache, after)


def log_fields(record, plan):
    for field in plan.fields:
        FieldChange.objects.create(
            record_change=record, concept_name=field["concept"], old_value=field["old"], new_value=field["new"],
            action=field["action"], automatic=field["automatic"],
        )


def send(handler, record_uuid, fetched, plan, api):
    """(error, uncertain). No error on success. `uncertain`: AVNI may have applied the write anyway
    (no answer, or a 5xx from a gateway), so the caller must read the record back before believing either way."""
    changes = {concept: values.CLEAR if value is None else value for concept, value in plan.changes.items()}
    write = payload.build_write(handler.form(), handler.SUBJECT_TYPE, record_uuid, fetched, changes, dict(plan.top_level))
    try:
        response = api.patch(write.path, write.body) if write.method == "PATCH" else api.put(write.path, write.body)
    except budget.Busy:
        raise
    except Exception as exc:  # noqa: BLE001 - no answer is not proof that nothing was written
        return "{}: {}.".format(type(exc).__name__, exc), True
    if response.status_code >= 300:
        message = "AVNI {} {}: {}".format(write.method, response.status_code, (response.text or "")[:500])
        return message, response.status_code >= 500
    return "", False


def settle(record, handler, before, after, changes, top_level):
    """Compare the read-back with what was meant, answer by answer, and set the final status."""
    record.after = after
    record.avni_modified_after = live.modified(after)
    record.save(update_fields=["after", "avni_modified_after"])
    differences = compare(handler.form(), before, after, changes, top_level)
    if differences:
        return finish(record, "unverified", "AVNI does not hold what was sent: " + "; ".join(differences))
    return finish(record, "verified")


def compare(form, before, after, changes, top_level):
    """What differs between the read-back and (the record before + the planned changes). Empty when it matches."""
    questions = payload.QuestionMap(form)
    dates = date_names(form)
    differences = []

    def check(concept, wanted, held):
        if not same(wanted, held, concept in dates):
            differences.append("{} (expected {}, AVNI has {})".format(concept, show(wanted), show(held)))

    # What was changed: read by name, so an answer inside a question group is found whichever way AVNI keys it.
    held_changed = payload.current_values(form, after, list(changes))
    for concept, value in changes.items():
        check(concept, value, held_changed.get(concept))
    for field, value in top_level.items():
        check(field, value, (after.get("observations") or {}).get(field, after.get(field)))
    # A program encounter is replaced whole, so the visit itself is compared too: its date, whether it is voided
    # or cancelled, its cancel answers. Only AVNI's audit stamps may differ.
    for key in sorted(before):
        if key not in ("audit", "observations") and key not in top_level:
            check(key, before.get(key), after.get(key))
    # Everything else must be exactly as it was. A group is compared child by child, without the changed children.
    was, now = before.get("observations") or {}, after.get("observations") or {}
    parents = {questions.parent_of[concept] for concept in changes if concept in questions.parent_of}
    for concept in sorted(set(was) | set(now)):
        if concept in changes or concept in top_level:
            continue
        if concept in parents:
            old_group, new_group = questions.group_by_name(was.get(concept) or {}), questions.group_by_name(now.get(concept) or {})
            for child in sorted(set(old_group) | set(new_group)):
                if child not in changes:
                    check(child, old_group.get(child), new_group.get(child))
        else:
            check(concept, questions.group_by_name(was.get(concept)), questions.group_by_name(now.get(concept)))
    return differences


def date_names(form):
    """The form's date questions by name, and the old-date flag, which is a day even before the form cache knows it."""
    return set(form.questions.filter(data_type="Date").values_list("concept_name", flat=True)) | {old_date.FLAG}


def same(wanted, held, is_date):
    if is_date and wanted is not None and held is not None:
        return days.same_day(wanted, held)
    return payload.same(wanted, held) if not isinstance(wanted, dict) else wanted == held


def show(value):
    return "nothing" if value is None else str(value)[:120]


def finish(record, status, error=""):
    record.status, record.error, record.finished_on = status, error, timezone.now()
    record.save(update_fields=["status", "error", "finished_on"])
    return status


def close(change_set, records, notes):
    counts = {}
    for record in records:
        counts[record.status] = counts.get(record.status, 0) + 1
    good = sum(counts.get(status, 0) for status in SAVED)
    unchecked = sum(counts.get(status, 0) for status in ("written", "unverified"))
    if good == len(records):
        change_set.status = "done"
    elif good == 0 and unchecked == len(records):
        change_set.status = "unchecked"        # AVNI was changed; what it holds was not confirmed
    else:
        change_set.status = "failed" if good + unchecked == 0 else "partly_failed"
    labels = dict(RecordChange._meta.get_field("status").choices)
    parts = ["{} {}".format(count, labels[status].lower()) for status, count in sorted(counts.items())]
    change_set.summary = "; ".join(parts + notes)
    change_set.finished_on = timezone.now()
    change_set.save(update_fields=["status", "summary", "finished_on"])


def leave_notes(change_set, records, user, note):
    note = (note or "").strip()
    if not note:
        return
    for record in records:
        if record.status not in WRITTEN:
            continue
        uuids = record.household_uuids.split()
        numbers = list((record.plan.get("planned") or {}).get("household_numbers") or [])
        for index, uuid in enumerate(uuids):
            number = numbers[index] if index < len(numbers) else ""
            if number == uuid or len(number) > 30:      # a household the copy does not know has no number yet
                number = ""
            HouseholdNote.objects.create(
                slum=change_set.slum, household_uuid=uuid, household_number=number,
                author=user, text=note, record_uuid=record.record_uuid, change_set=change_set,
            )


# -- undo, and forgotten previews ---------------------------------------------------

def revert_item(record):
    """(source, item) that asks for the opposite of a saved change; it goes through preview and confirm like any other.

    Built from what AVNI held before and after, not from the request, so it undoes what really happened.
    """
    change_set = record.change_set
    if record.status != "verified" or not record.before or not record.after:
        raise Refused("Only a change that was saved and checked can be undone.")
    before, after = record.before, record.after
    if change_set.source == "challan":
        return "challan", {"uuid": record.record_uuid, "wanted": challan_opposite(before, after), "undo_of": record.pk}
    form = HANDLERS[change_set.source].form()
    names = [field.concept_name for field in record.fields.filter(automatic=False)]
    was = payload.current_values(form, before, names)
    dates = date_names(form)
    wanted = {"set": {}, "clear": []}
    for name in names:
        if was.get(name) is None:
            wanted["clear"].append(name)
        else:
            wanted["set"][name] = days.iso(was[name]) if name in dates else was[name]
    return change_set.source, {"uuid": record.record_uuid, "wanted": wanted, "undo_of": record.pk}


def plan_item(handler, slum, item, api, cache):
    """The handler's plan; for an undo, also what only the change being undone can tell."""
    fetched, plan = handler.plan_for(slum, item, api, cache)
    undone = RecordChange.objects.filter(pk=item["undo_of"], record_uuid=item["uuid"]).first() if item.get("undo_of") else None
    if undone is not None and not plan.errors and not plan.is_empty:
        finish_undo(undone, handler, fetched, plan)
    return fetched, plan


def finish_undo(undone, handler, fetched, plan):
    """Warn about answers changed again since, and put the form's own lock and history fields back as they were.

    The locks are worked out from the answers on every save, which is right for a correction, but that would leave
    an undo with a shortened delivery history. When nothing was changed since, the earlier text is the true one.
    """
    form = handler.form()
    dates = date_names(form)
    if undone.change_set.source == "challan":
        was, left = undone.before.get("observations") or {}, undone.after.get("observations") or {}
        names = sorted(name for name in set(was) | set(left) if was.get(name) != left.get(name) and not name.endswith("(locked)"))
        left, held = {name: left.get(name) for name in names}, {name: (fetched.get("observations") or {}).get(name) for name in names}
    else:
        names = [field.concept_name for field in undone.fields.filter(automatic=False)]
        left, held = payload.current_values(form, undone.after, names), payload.current_values(form, fetched, names)
    since = [name for name in names if not same(left[name], held[name], name in dates)]
    for name in since:
        def told(value):
            return "empty" if value is None else "“{}”".format(days.show(value) if name in dates else ", ".join(map(str, value)) if isinstance(value, list) else value)
        if name == register.HOUSEHOLDS:
            plan.warn("U1", "The households on this challan were changed again after the change being undone. Only the households "
                            "that change added or took off are put back; check the list below.")
        elif name == register.COMMENTS:
            plan.warn("U1", "The comment was changed again after the change being undone. Only the line that change added or "
                            "took out is put back; the rest of the comment stays.")
        else:
            plan.warn("U1", "{} was changed again after the change being undone: it is now {}, that change had left it as {}. "
                            "Undoing replaces the newer answer too.".format(name, told(held[name]), told(left[name])))
    if since or undone.change_set.source == "challan":
        return
    automatic = {field.concept_name for field in undone.fields.filter(automatic=True)} | {f["concept"] for f in plan.fields if f["automatic"]}
    names = sorted(automatic)
    was, left = payload.current_values(form, undone.before, names), payload.current_values(form, undone.after, names)
    held = payload.current_values(form, fetched, names)
    if any(not same(left[name], held[name], name in dates) for name in names):
        return       # the app has moved the locks since: the ones worked out for this save stand
    plan.fields = [field for field in plan.fields if not field["automatic"]]
    for name in names:
        plan.changes.pop(name, None)
        if not same(was[name], held[name], name in dates):
            plan.changes[name] = was[name]
            plan.field(name, held[name], was[name], "clear" if was[name] is None else "set", automatic=True)


def challan_opposite(before, after):
    if after.get("Voided") and not before.get("Voided"):
        return {"unvoid": True}
    if before.get("Voided") and not after.get("Voided"):
        return {"void": True}
    was, now = before.get("observations") or {}, after.get("observations") or {}
    wanted = {}
    if was.get(register.NUMBER) != now.get(register.NUMBER):
        wanted["number"] = was.get(register.NUMBER) or ""
    if not days.same_day(was.get(register.DATE), now.get(register.DATE)):
        wanted["date"] = days.iso(was.get(register.DATE)) or ""
    phase = was.get(register.PHASE)
    blank = [what for what, old, new in (("had no challan number", was.get(register.NUMBER), now.get(register.NUMBER)),
                                         ("had no delivery date", was.get(register.DATE), now.get(register.DATE)),
                                         ("had no phase", phase, now.get(register.PHASE))) if not old and new]
    if blank:
        raise Refused("This change cannot be undone: before it the challan {}, and the desk cannot remove that again. "
                      "Correct the challan instead.".format(" and ".join(blank)))
    concept = register.items_concept(phase)
    old_items = register.as_list(was.get(concept)) if concept else []
    new_items = register.as_list(now.get(concept)) if concept else []
    if phase != now.get(register.PHASE):
        wanted["phase"] = phase
    if concept and (phase != now.get(register.PHASE) or sorted(old_items) != sorted(new_items)):
        if not old_items:
            raise Refused("This change cannot be undone: before it the challan had no materials, and the desk cannot "
                          "remove them again. Correct the challan instead.")
        wanted["materials"] = old_items
    old_houses, new_houses = register.as_list(was.get(register.HOUSEHOLDS)), register.as_list(now.get(register.HOUSEHOLDS))
    added_back = [uuid for uuid in old_houses if uuid not in new_houses]
    taken_off = [uuid for uuid in new_houses if uuid not in old_houses]
    if added_back:
        wanted["add"] = added_back
    if taken_off:
        wanted["remove"] = taken_off
    if was.get(register.COMMENTS) != now.get(register.COMMENTS):
        wanted.update(comment_opposite(was.get(register.COMMENTS), now.get(register.COMMENTS)))
    return wanted


def comment_opposite(was, now):
    """The desk only ever adds one line to a comment or takes it out again, so an undo touches that line and nothing else."""
    was, now = (str(text or "").split("\n") if str(text or "").strip() else [] for text in (was, now))
    for longer, shorter, key in ((now, was, "comment_remove"), (was, now, "comment_add")):
        for index, line in enumerate(longer):
            if longer[:index] + longer[index + 1:] == shorter:
                return {key: line}
    raise Refused("This change cannot be undone here: it changed the comment in more than one place. Correct the challan instead.")


def purge_drafts(now=None):
    """Drop previews that were never confirmed and are more than a day old. A saved change is never touched."""
    stale = ChangeSet.objects.filter(status="draft", token_spent=False,
                                     created_on__lt=(now or timezone.now()) - timedelta(days=1))
    count = stale.count()
    if count:
        RecordChange.objects.filter(change_set__in=stale).delete()
        stale.delete()
    return count


# -- helpers the views use ------------------------------------------------------

def busy(record_uuid, exclude=None):
    """The user whose write to this record is under way, or None."""
    recent = timezone.now() - timedelta(minutes=BUSY_MINUTES)
    rows = RecordChange.objects.filter(record_uuid=record_uuid, status__in=("pending", "written"), started_on__gte=recent)
    if exclude is not None:
        rows = rows.exclude(change_set=exclude)
    row = rows.select_related("change_set__user").first()
    return row.change_set.user if row else None


def recheck(record, api=None):
    """Read a record whose outcome is unknown and settle it. Returns the status."""
    change_set = record.change_set
    if change_set.status == "draft" or not change_set.token_spent:
        raise Refused("This change was only reviewed, never saved. There is nothing to check.")
    in_flight = record.started_on and timezone.now() - record.started_on < timedelta(minutes=BUSY_MINUTES)
    if change_set.status == "running" and (in_flight or record.started_on is None and change_set.confirmed_on
                                           and timezone.now() - change_set.confirmed_on < timedelta(minutes=BUSY_MINUTES)):
        raise Refused("This save is still under way. Try again in a few minutes.")
    if change_set.status == "running":
        recent = timezone.now() - timedelta(minutes=BUSY_MINUTES)
        if change_set.records.filter(Q(started_on__gte=recent) | Q(finished_on__gte=recent)).exists():
            raise Refused("This save is still working through its records. Try again in a few minutes.")
    if record.status not in ("pending", "written", "unverified"):
        return record.status
    notes = [part for part in (change_set.summary or "").split("; ") if part and not part[0].isdigit()]
    if record.status == "pending" and record.started_on is None:
        status = finish(record, "failed", "Not written: the save stopped before this record was sent, so it was never sent.")
        close(change_set, list(change_set.records.all()), notes)
        return status
    handler = HANDLERS[change_set.source]
    api = api or default_api()
    after = api.get_json(payload.PATH_BUILDERS[handler.form().form_type](record.record_uuid))
    planned = record.plan.get("planned") or {}
    if live.modified(after) == record.avni_modified_before:
        if record.status == "written" and record.started_on and timezone.now() - record.started_on < timedelta(minutes=BUSY_MINUTES):
            return record.status       # AVNI may still be applying it: too early to call it either way
        status = finish(record, "failed", "Not written: AVNI still holds the version from before this change.")
    else:
        status = settle(record, handler, record.before or {}, after, planned.get("changes") or {}, planned.get("top_level") or {})
    close(change_set, list(change_set.records.all()), notes)
    return status


def refresh_copy(source, record):
    HANDLERS[source].refresh(record)
