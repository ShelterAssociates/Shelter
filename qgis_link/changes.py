"""The one-day switch and the change requests. A request waits for the data team and is never written into AVNI or
into the web app's own data: this module writes only to the tables of qgis_link."""

import datetime
import re
import time
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from avni import mappings
from avni.models import AvniFormQuestion
from graphs.models import HouseholdData
from mastersheet.models import ToiletConstruction
from mastersheet.sheet.columns import sheet_groups
from mastersheet.sheet.legacy import UNOCCUPIED_KEYS
from qgis_link import access, activity, codes, columns, laptops, rows, shapes, usage
from qgis_link.answers import Refused
from qgis_link.models import Activity, ChangeAccess, ChangeRequest, Download
from qgis_link.numbers import in_order, match_key

CHANGE_GROUPS = ("rhs", "followup", "factsheet")
# House numbers, names, what the server works out, and a column that AVNI's answers never reach.
NOT_CHANGED = (
    "house_no", "Household_number", "Parent_household_number", "Name_s_of_the_surveyor_s", "Plus code of the house",
    "Plus Code Part", "group_og5bx85/Type_of_survey", "OnfieldFactsheet", "family_photo_url", "toilet_photo_url",
    "group_oi8ts04/What_kind_of_toilet_would_you_likes",
)
# The mastersheet sets these two itself once a toilet is completed.
SET_WHEN_COMPLETED = ("current place of defecation", "group_oi8ts04/Status_of_toilet_under_SBM")
COMPLETED = "6"
STORED_KEYS = {"current place of defecation": "group_oi8ts04/Current_place_of_defecation"}
EXTRA_ANSWER_CHANGES = {"group_el9cl08/Ownership_status_of_the_house": {"Own house/Shop": "Own house"}}
QUESTION_KINDS = {"Coded": "choice", "Numeric": "number", "Date": "date", "DateTime": "date"}
TYPED_KINDS = ("number", "date", "yes_no")
YES_NO = {"yes": "Yes", "true": "Yes", "no": "No", "false": "No"}
NUMBER = re.compile(r"^[0-9]{1,9}(\.[0-9]{1,2})?$")
DAY = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
MAX_VALUE = 1000
MAX_PARTS = 60
SHOWN_AFTER_ANSWER = datetime.timedelta(days=30)
REPLACED = "Replaced by a newer change"
# Refusals of ask() that are no try: nothing was judged, or the day was over already.
NOT_A_TRY = ("busy", "read_only", "enough_changes")
# Which state a house shows on the page's map when it has several changes.
SHOWN_FIRST = ("data_changed", "waiting", "accepted", "refused", "done", "withdrawn")


# -- the switch ----------------------------------------------------------------

def live_access(user, now):
    return ChangeAccess.objects.filter(user=user, ended_on__isnull=True, given_on__lte=now, ends_on__gt=now)


def access_of(user, now):
    """The ChangeAccess that lets this person send changes at this moment, or None."""
    return live_access(user, now).order_by("-ends_on").first()


def manager_only(by):
    if not access.can_manage(by):
        raise Refused(403, "not_allowed")


def allow(user, by, now):
    """Let the person send changes for QGIS_CHANGE_HOURS from now. A switch still running is replaced."""
    manager_only(by)
    until = now + datetime.timedelta(hours=settings.QGIS_CHANGE_HOURS)
    with transaction.atomic():
        lock_switches(user)
        live_access(user, now).update(ended_on=now, ended_by=by)
        given = ChangeAccess.objects.create(user=user, given_by=by, given_on=now, ends_on=until)
        activity.note("access", user, detail={"until": usage.iso(until), "by": by.pk})
    return given


def end(given, by, now):
    """Stop the person's changes at once, whatever time was left."""
    manager_only(by)
    with transaction.atomic():
        lock_switches(given.user)
        if live_access(given.user, now).update(ended_on=now, ended_by=by):
            activity.note("access", given.user, detail={"ended": True, "by": by.pk})
    given.refresh_from_db()
    return given


def lock_switches(user):
    """Hold every switch row of the person, so two changes, or a change and an end, never pass each other."""
    return list(ChangeAccess.objects.select_for_update().filter(user=user).order_by("pk").values_list("pk", flat=True))


# -- what may be changed -------------------------------------------------------

def shared_groups():
    """The three survey groups with their columns, as the mastersheet lists them. They are the same for every slum."""
    return [group for group in sheet_groups((), (), ()) if group["key"] in CHANGE_GROUPS]


def concepts_of(column_key):
    """AVNI question names whose answers land in this mastersheet column."""
    key = STORED_KEYS.get(column_key, column_key)
    found = [table[key] for table in (mappings.RHS_KEYS, mappings.SANITATION_KEYS, mappings.FACTSHEET_KEYS) if key in table]
    renames = [mappings.KNOWN_QUESTION_MAP] + list(mappings.ENCOUNTER_RENAMES.values())
    found += [concept for table in renames for concept, stored in table.items() if stored == key]
    return found or [key]


def stored_answer(column_key, concept, answer):
    """An answer of the AVNI form, spelled as the sync stores it in the mastersheet."""
    key = STORED_KEYS.get(column_key, column_key)
    for table in (mappings.LEGACY_TWIN_ANSWERS.get(concept, {}), mappings.ANSWER_CONVERSIONS.get(key, {}),
                  EXTRA_ANSWER_CHANGES.get(key, {})):
        answer = table.get(answer, answer)
    return answer


def questions_for(column_keys):
    """{column key: {"kind", "answers", "many"}} for the columns that AVNI's forms, or the column's own type, describe.

    A text column whose form lists no answers is free text and is left out."""
    concepts = {key: concepts_of(key) for key in column_keys}
    asked = {}
    names = {name for found in concepts.values() for name in found}
    for name, data_type, answers, many in AvniFormQuestion.objects.filter(
            is_active=True, form__is_active=True, concept_name__in=names,
    ).order_by("form_id", "display_order", "id").values_list("concept_name", "data_type", "answers", "is_multi_select"):
        asked.setdefault(name, []).append((data_type, answers or [], many))
    found = {}
    for key, names in concepts.items():
        described = [(name, question) for name in names for question in asked.get(name, ())]
        kinds = {QUESTION_KINDS.get(question[0], "text") for _, question in described}
        if "choice" in kinds:
            answers = []
            for name, (_, options, _) in described:
                for value in (stored_answer(key, name, option) for option in options):
                    if value not in answers:
                        answers.append(value)
            if answers:
                found[key] = {"kind": "choice", "answers": answers,
                              "many": any(question[2] for _, question in described)}
        elif kinds and kinds.issubset(TYPED_KINDS):
            found[key] = {"kind": sorted(kinds)[0] if len(kinds) == 1 else "text", "answers": [], "many": False}
        elif not kinds and names != [STORED_KEYS.get(key, key)] and rows.kind_of(key) in TYPED_KINDS:
            found[key] = {"kind": rows.kind_of(key), "answers": [], "many": False}
    return {key: question for key, question in found.items() if question["kind"] != "text"}


def changeable(profile, groups=None):
    """{column key: {"title", "group", "kind", "answers", "many"}} this person may ask to change.

    `groups` are group keys; None means every group that is shared."""
    if profile is None:
        return {}
    shared = [group for group in shared_groups() if groups is None or group["key"] in groups]
    never = set(NOT_CHANGED) | set(rows.FREE_TEXT_KEYS) | set(columns.OWN_TICK_KEYS) | set(columns.NEVER_KEYS)
    allowed = set(columns.allowed_keys(profile, shared)) - never
    found = {}
    for group in shared:
        for column in group["columns"]:
            if column["data"] in allowed:
                found.setdefault(column["data"], {"title": column["title"], "group": group["key"]})
    questions = questions_for(list(found))
    return {key: dict(column, **questions[key]) for key, column in found.items() if key in questions}


def may_change_until(user, now):
    """When this person's switch ends, for the slum list; None while they may only read."""
    given = access_of(user, now) if access.may_see_households(user) else None
    return usage.iso(given.ends_on) if given else None


def for_data(user, profile, groups, now):
    """The `may_change` part of a slum's data: until when, and which columns."""
    given = access_of(user, now)
    if given is None:
        return {"until": None, "columns": []}
    return {"until": usage.iso(given.ends_on), "columns": sorted(changeable(profile, groups))}


# -- values, always as text ----------------------------------------------------

def plain(value):
    """A value for comparing only: spaces, letter case, '3.0', and the order of ticked answers make no difference."""
    return sorted(filter(None, (plain_part(part) for part in str("" if value is None else value).split(","))))


def plain_part(text):
    text = " ".join(text.split()).lower()
    if text in YES_NO:
        return YES_NO[text].lower()
    if re.match(r"^[0-9]{1,20}(\.[0-9]{1,10})?$", text):
        return format(Decimal(text).normalize(), "f")
    return text


def alike(one, other):
    return plain(one) == plain(other)


def checked_value(question, value, today):
    """The new value as it is kept, or Refused 422. An answer cannot be emptied: that is a problem report."""
    text = " ".join(value.split())
    good = None
    if text and len(text) <= MAX_VALUE:
        good = {"choice": chosen, "number": number, "date": day, "yes_no": yes_no}[question["kind"]](question, text, today)
    if good is None:
        raise Refused(422, "wrong_value")
    return good


def number(question, text, today):
    return format(Decimal(text).normalize(), "f") if NUMBER.match(text) else None


def day(question, text, today):
    try:
        found = datetime.datetime.strptime(text, "%Y-%m-%d").date() if DAY.match(text) else None
    except ValueError:
        return None
    return found.isoformat() if found and datetime.date(1900, 1, 1) <= found <= today else None


def yes_no(question, text, today):
    return YES_NO.get(text.lower())


def chosen(question, text, today):
    """One of the form's answers in the form's spelling, or several where the form lets people tick several."""
    known = {" ".join(answer.split()).lower(): answer for answer in question["answers"]}
    if text.lower() in known:
        return known[text.lower()]
    if not question["many"]:
        return None
    parts, found = [part.strip() for part in text.split(",")], []
    if len(parts) > MAX_PARTS:
        return None
    while parts:
        for size in range(len(parts), 0, -1):
            answer = known.get(", ".join(parts[:size]).lower()) or known.get(",".join(parts[:size]).lower())
            if answer:
                break
        else:
            return None
        if answer not in found:
            found.append(answer)
        parts = parts[size:]
    return ", ".join(found)


# -- a member asks -------------------------------------------------------------

def day_count(user, now):
    """How often the person tried today. A try that was not taken counts too: its answer may tell the present value."""
    today = usage.at(usage.local_day(now))
    return (ChangeRequest.objects.filter(user=user, sent_on__gte=today).count()
            + Activity.objects.filter(user=user, kind="change_try", happened_on__gte=today).count())


def under_limit(user, now):
    if day_count(user, now) >= settings.QGIS_CHANGES_A_DAY:
        raise Refused(429, "enough_changes")


def writer(user, now):
    if access_of(user, now) is None:
        raise Refused(403, "read_only")


def set_by_the_server(slum, house_no, column_key):
    """True when the mastersheet fills this column itself, because the toilet of the house is completed."""
    if column_key not in SET_WHEN_COMPLETED:
        return False
    completed = ToiletConstruction.objects.filter(slum=slum, status=COMPLETED).values_list("household_number", flat=True)
    return house_no in {match_key(number) for number in completed}


def left_out_of_the_sheet(slum, house_no, column):
    """True for a registration answer of a shop, a locked house and the like: the mastersheet shows only a few answers of
    those (legacy.registration_row), so a corrected value would never arrive and the request never close."""
    if column["group"] != "rhs" or column["key"] in UNOCCUPIED_KEYS:
        return False
    numbers = HouseholdData.objects.filter(slum=slum).order_by().values_list("pk", "household_number")
    ids = [pk for pk, number in numbers if match_key(number) == house_no]
    kinds = [(answers or {}).get("Type_of_structure_occupancy")
             for answers in HouseholdData.objects.filter(pk__in=ids).values_list("rhs_data", flat=True)]
    return bool(kinds) and "Occupied house" not in kinds


def ask(sign_in, slum, house_no, column_key, old, new, reason, now):
    """Take one change request, or raise Refused. Only for a slum whose household data this person has downloaded. A try that
    is not taken leaves a usage line and counts for the day, unless the server was busy with another."""
    user = sign_in.user
    if not access.may_see_households(user):
        raise Refused(403, "not_allowed")
    writer(user, now)
    if not Download.objects.filter(sign_in__user=user, slum=slum, kind="data").exists():
        raise Refused(403, "not_allowed")
    laptops.check_day_limit(user, slum, now)
    under_limit(user, now)
    try:
        return take(sign_in, slum, house_no, column_key, old, new, reason, now)
    except Refused as refused:
        if refused.kind not in NOT_A_TRY:
            activity.note("change_try", user, laptop=sign_in.laptop, slum=slum, detail={"why": refused.kind}, happened_on=now)
        raise


def take(sign_in, slum, house_no, column_key, old, new, reason, now):
    """The switch and the daily limit are read again, on locked rows, at the moment of saving: reading the present value may
    take seconds, and the switch may end meanwhile."""
    user, started = sign_in.user, time.monotonic()
    column = changeable(access.profile_for(user)).get(column_key)
    house_no = match_key(house_no)
    if column is None or set_by_the_server(slum, house_no, column_key) or left_out_of_the_sheet(
            slum, house_no, dict(column, key=column_key)):
        raise Refused(422, "not_changeable")
    value = checked_value(column, new, usage.local_day(now))
    found, present = rows.value_of(slum, house_no, column_key)
    if not found:
        raise Refused(404, "not_found")
    if not alike(old, present):
        raise Refused(409, "value_changed", now="" if present is None else str(present))
    if alike(value, present):
        raise Refused(422, "wrong_value")
    moment = now + datetime.timedelta(seconds=time.monotonic() - started)
    with transaction.atomic():
        lock_switches(user)
        writer(user, moment)
        under_limit(user, moment)
        ChangeRequest.objects.filter(user=user, slum=slum, house_no=house_no, column_key=column_key,
                                     state__in=ChangeRequest.OPEN).update(
            state="withdrawn", note=REPLACED, answered_on=moment)
        request = ChangeRequest.objects.create(
            user=user, username=user.get_username(), laptop_name=sign_in.laptop.name, slum=slum, house_no=house_no,
            group=column["group"], column_key=column_key, column_title=column["title"],
            old_value="" if present is None else str(present), new_value=value, reason=reason, sent_on=moment)
        activity.note("change", user, laptop=sign_in.laptop, slum=slum, detail={"request": request.pk, "state": "waiting"})
    return request


def withdraw(sign_in, request_id, now):
    """Take back an own request that nobody has answered. Works after the day has ended too."""
    with transaction.atomic():
        request = ChangeRequest.objects.select_for_update().filter(pk=request_id, user=sign_in.user).first()
        if request is None:
            raise Refused(404, "not_found")
        if request.state == "withdrawn":
            return request
        if request.state not in ("waiting", "data_changed"):
            raise Refused(422, "not_changeable")
        moved(request, "withdrawn", now)
        activity.note("change", sign_in.user, laptop=sign_in.laptop, slum=request.slum,
                      detail={"request": request.pk, "state": "withdrawn"})
    return request


def moved(request, state, now, **fields):
    request.state, request.answered_on = state, now
    for name, value in fields.items():
        setattr(request, name, value)
    request.save(update_fields=["state", "answered_on"] + sorted(fields))


# -- who sees them -------------------------------------------------------------

def visible_to(user):
    """A member's own requests, in the cities they still have. Nobody else's is ever sent to a laptop."""
    return ChangeRequest.objects.filter(**{"user": user, "slum__" + usage.SLUM_CITY + "__in": usage.city_ids_of(user)})


def listed(user, profile, now, slum=None):
    """Open requests and those answered in the last 30 days, only in columns that are shared with this person."""
    if profile is None or not access.may_see_households(user):
        return []
    found = visible_to(user).filter(Q(state__in=ChangeRequest.OPEN) | Q(answered_on__gte=now - SHOWN_AFTER_ANSWER))
    if slum is not None:
        found = found.filter(slum=slum)
    allowed = set(columns.allowed_keys(profile, shared_groups()))
    return [as_answer(request) for request in found.order_by("sent_on", "pk") if request.column_key in allowed]


def as_answer(request):
    return {
        "id": request.pk, "slum_id": request.slum_id, "house_no": request.house_no, "column_key": request.column_key,
        "column_title": request.column_title, "old_value": request.old_value, "new_value": request.new_value,
        "reason": request.reason, "state": request.state, "note": request.note, "sent_on": usage.iso(request.sent_on),
        "answered_on": usage.iso(request.answered_on),
    }


def marked_houses(slum_ids):
    """{slum id: house numbers with an open request, by anyone}, in one query. No value, column, name or state is read."""
    found = {}
    rows_of_houses = ChangeRequest.objects.filter(slum_id__in=list(slum_ids), state__in=ChangeRequest.OPEN)
    for slum_id, house_no in rows_of_houses.order_by().values_list("slum_id", "house_no").distinct():
        found.setdefault(slum_id, set()).add(house_no)
    return {slum_id: sorted(houses, key=in_order) for slum_id, houses in found.items()}


def marks(slum):
    """The slum's house numbers with an open request: all that other members of the city learn about it."""
    return marked_houses([slum.pk]).get(slum.pk, [])


def mark_code(houses):
    return codes.short("marks", *houses) if houses else ""


def mark_codes(slum_ids):
    """{slum id: short code of its marked houses, "" when none}"""
    slum_ids = list(slum_ids)
    found = marked_houses(slum_ids)
    return {slum_id: mark_code(found.get(slum_id)) for slum_id in slum_ids}


def overview(filters, user, now):
    """The requests this person may read on the control page, newest first: all for a manager, those of the own cities
    for the data team, none for anybody else. `filters` is usage.Filters; a state given as its kind narrows too."""
    found = ChangeRequest.objects.filter(**usage.between("sent_on", filters))
    if not access.can_manage(user):
        if not access.can_review(user):
            return ChangeRequest.objects.none()
        found = found.filter(**{"slum__" + usage.SLUM_CITY + "__in": usage.city_ids_of(user)})
    found = usage.narrowed(found, filters, city_field="slum__" + usage.SLUM_CITY)
    if filters.kind in dict(ChangeRequest.STATES):
        found = found.filter(state=filters.kind)
    ward = "slum__electoral_ward"
    return found.select_related("user", "answered_by", ward + "__administrative_ward__city__name").defer(
        "slum__shape", ward + "__shape", ward + "__administrative_ward__shape",
        ward + "__administrative_ward__city__shape").order_by("-sent_on", "-pk")


def map_data(slum, requests):
    """What the page draws of one slum: its outline, its houses, and the state of each house's changes.

    A house with several changes shows the state that needs work first. A changed household whose number is not drawn is
    not in "houses". "bounds" is None when nothing is drawn."""
    states = {}
    for request in requests:
        if request.slum_id == slum.pk:
            states.setdefault(request.house_no, set()).add(request.state)
    outline = [{"type": "Polygon", "coordinates": found} for found in shapes.polygons(slum.shape)]
    houses = [{
        "no": house["properties"]["house_no"], "shape": house["geometry"]["coordinates"][0],
        "changed": next((state for state in SHOWN_FIRST if state in states.get(house["properties"]["house_no"], ())), ""),
    } for house in shapes.houses(slum)["features"]]
    points = [point for part in outline for point in part["coordinates"][0]] + [
        point for house in houses for point in house["shape"]]
    across, up = [point[0] for point in points], [point[1] for point in points]
    return {"slum": slum.name, "bounds": [min(across), min(up), max(across), max(up)] if points else None,
            "outline": outline[0] if outline else None, "houses": houses}


# -- the data team answers, and the sync closes ----------------------------------

def answer(request, by, state, note, now):
    """Accept or refuse a request. Only this table changes: the data team corrects AVNI in its usual way."""
    if not access.can_review(by):
        raise Refused(403, "not_allowed")
    access.slum_for(by, request.slum_id)
    note = (note or "").strip()
    if state not in ("accepted", "refused"):
        raise ValueError("A change request is either accepted or refused.")
    if state == "refused" and not note:
        raise ValueError("Write why the change is refused. The member sees this note.")
    if len(note) > 1000:
        raise ValueError("The note is longer than 1000 characters.")
    with transaction.atomic():
        locked = ChangeRequest.objects.select_for_update().get(pk=request.pk)
        if locked.state not in ChangeRequest.OPEN:
            raise ValueError("This change request is already closed.")
        moved(locked, state, now, note=note, answered_by=by)
        activity.note("change", locked.user, slum=locked.slum, detail={"request": locked.pk, "state": state, "by": by.pk})
    return locked


def open_keys(slum):
    """{(house number, column key)} of the slum's open requests."""
    return set(ChangeRequest.objects.filter(slum=slum, state__in=ChangeRequest.OPEN).order_by()
               .values_list("house_no", "column_key").distinct())


def settle(slum, values):
    """After a build: the asked value has arrived, the request is done; another value has, it is marked for the data team.

    `values` is {(house number, column key): text now}. A house that is not in it is left as it is."""
    now = timezone.now()
    for request in ChangeRequest.objects.filter(slum=slum, state__in=ChangeRequest.OPEN).select_related("user"):
        key = (request.house_no, request.column_key)
        if key not in values:
            continue
        if alike(values[key], request.new_value):
            state, fields = "done", {"state": "done", "answered_on": now}
        elif request.state != "data_changed" and not alike(values[key], request.old_value):
            state, fields = "data_changed", {"state": "data_changed"}
        else:
            continue
        with transaction.atomic():
            if ChangeRequest.objects.filter(pk=request.pk, state=request.state).update(**fields):
                activity.note("change", request.user, slum=slum, detail={"request": request.pk, "state": state, "by": 0})
