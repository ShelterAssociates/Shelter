"""The usage panel: who used what, in figures and in lines. Lines hold usernames, slums and counts, never a survey answer."""

import datetime
from collections import namedtuple
from functools import lru_cache

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Case, Count, F, Max, Q, Sum, When
from django.utils import timezone
from django.utils.dateformat import format as date_text
from django.utils.dateparse import parse_datetime

from master.models import Slum
from qgis_link import access, activity
from qgis_link.models import (
    Activity, ChangeAccess, ChangeRequest, Download, Laptop, LatestRequest, SignIn, UsageMonth,
)

# What a person does with the plugin. Lines that also stand for an administrator's act are left out.
ACTIVE_KINDS = ("sign_in", "download", "check", "latest", "open_slum", "tool")
SLUM_USE_KINDS = ("download", "open_slum", "tool")
KEPT_KINDS = ("change", "access")
PLUGIN_KINDS = ("open_slum", "tool")
TOOLS = ("attach", "health", "guide", "find", "report", "change", "layers")
TOOL_TITLES = {"attach": "attach data to a layer", "layers": "layers from a question", "health": "slum health", "guide": "column guide",
               "find": "find a house", "report": "report a problem", "change": "change an answer"}
MAX_LINES = 500
DAYS_BACK = 14
CLEAR_BATCH = 2000
QUIET_DAYS = 30

OVERVIEW_TITLES = (
    ("active_today", "People active today"),
    ("active_7", "People active in 7 days"),
    ("active_30", "People active in 30 days"),
    ("laptops_waiting", "Laptops waiting for approval"),
    ("slums_downloaded", "Slums downloaded"),
    ("rows_downloaded", "Household rows downloaded"),
    ("latest_runs", "Get-latest syncs"),
    ("latest_failed", "Get-latest syncs that failed"),
    ("changes_waiting", "Change requests waiting"),
    ("changes_accepted", "Change requests accepted"),
    ("changes_refused", "Change requests refused"),
    ("refused_sign_ins", "Refused sign-ins"),
    ("personal_downloads", "Downloads with personal details"),
    ("quiet_people", "Not used for {} days".format(QUIET_DAYS)),
)

Filters = namedtuple("Filters", "start end city_id user_id kind")
Filters.__doc__ = "What the panel is narrowed to: first and last local day, city, person and kind; None means all."
Filters.__new__.__defaults__ = (None,) * 5

SLUM_CITY = "electoral_ward__administrative_ward__city_id"


def only(field, condition):
    """The field where the condition holds, else nothing, for use inside Count, Sum or Max. Their own `filter` becomes
    FILTER (WHERE ...) in SQL, which production's PostgreSQL 9.3 does not know."""
    return Case(When(condition, then=F(field)))


# -- time ----------------------------------------------------------------------

def iso(moment):
    """A moment as the plugin gets it: local time with its offset, no fractions."""
    return timezone.localtime(moment).replace(microsecond=0).isoformat() if moment else None


def local_day(moment):
    return timezone.localtime(moment).date()


def at(day, hour=0):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour)))


def between(field, filters):
    found = {}
    if filters.start:
        found[field + "__gte"] = at(filters.start)
    if filters.end:
        found[field + "__lt"] = at(filters.end + datetime.timedelta(days=1))
    return found


# -- figures -------------------------------------------------------------------

def narrowed(rows, filters, user_field="user_id", city_field=""):
    if filters.user_id:
        rows = rows.filter(**{user_field: filters.user_id})
    if filters.city_id and city_field:
        rows = rows.filter(**{city_field: filters.city_id})
    return rows


def last_uses(filters):
    """{person: (last use anywhere, last use in the chosen city)}, one query."""
    here = only("happened_on", Q(city_id=filters.city_id)) if filters.city_id else "happened_on"
    rows = narrowed(Activity.objects.filter(kind__in=ACTIVE_KINDS), filters).order_by().values_list(
        "user_id", "username").annotate(last=Max("happened_on"), here=Max(here))
    found = {}
    for user_id, username, last, in_city in rows:
        key = user_id or username
        earlier = found.get(key, (None, None))
        found[key] = tuple(max((moment for moment in pair if moment), default=None)
                           for pair in ((last, earlier[0]), (in_city, earlier[1])))
    return found


def quiet_people(uses, filters, now):
    """Usernames of active people with a sharing profile and no use in the last 30 days."""
    since = now - datetime.timedelta(days=QUIET_DAYS)
    people = User.objects.filter(is_active=True, qgis_profiles__isnull=False)
    if filters.user_id:
        people = people.filter(pk=filters.user_id)
    shared = {name.lower() for name in settings.QGIS_SHARED_LOGINS}
    quiet = []
    for pk, username in people.order_by("username").values_list("pk", "username").distinct():
        last = uses.get(pk, (None, None))[0]
        if username.strip().lower() not in shared and (last is None or last < since):
            quiet.append(username)
    return quiet


def latest_figures(filters):
    rows = narrowed(LatestRequest.objects.filter(**between("created_on", filters)), filters, "sign_in__user_id")
    wanted = set(Slum.objects.filter(**{SLUM_CITY: filters.city_id}).order_by().values_list("pk", flat=True)) \
        if filters.city_id else None
    runs, failed = set(), set()
    for pk, slum_ids, job_id, status in rows.values_list("pk", "slum_ids", "job_request_id", "job_request__status"):
        if wanted is not None and not wanted.intersection(slum_ids or ()):
            continue
        run = job_id or "request {}".format(pk)
        runs.add(run)
        if status in ("failed", "cancelled"):
            failed.add(run)
    return len(runs), len(failed)


def overview(filters, now):
    """The figures of the first screen, in a fixed number of queries.

    People and waiting work are as of now; the rest follows the chosen dates. The kind filter only narrows the lines."""
    uses = last_uses(filters)
    here = [moment for _, moment in uses.values() if moment]
    today = at(local_day(now))
    downloads = narrowed(Download.objects.filter(**between("created_on", filters)), filters, "sign_in__user_id",
                         "slum__" + SLUM_CITY).aggregate(
        slums=Count("slum_id", distinct=True), rows=Sum(only("rows", Q(kind="data"))),
        personal=Count(only("id", Q(has_personal=True))))
    answered = Q(**between("sent_on", filters))
    changes = narrowed(ChangeRequest.objects.order_by(), filters, city_field="slum__" + SLUM_CITY).aggregate(
        waiting=Count(only("id", Q(state__in=("waiting", "data_changed")))),
        accepted=Count(only("id", Q(state__in=("accepted", "done")) & answered)),
        refused=Count(only("id", Q(state="refused") & answered)))
    latest_runs, latest_failed = latest_figures(filters)
    return {
        "active_today": sum(moment >= today for moment in here),
        "active_7": sum(moment >= now - datetime.timedelta(days=7) for moment in here),
        "active_30": sum(moment >= now - datetime.timedelta(days=30) for moment in here),
        "laptops_waiting": narrowed(Laptop.objects.filter(state="waiting"), filters).count(),
        "slums_downloaded": downloads["slums"] or 0,
        "rows_downloaded": downloads["rows"] or 0,
        "latest_runs": latest_runs,
        "latest_failed": latest_failed,
        "changes_waiting": changes["waiting"] or 0,
        "changes_accepted": changes["accepted"] or 0,
        "changes_refused": changes["refused"] or 0,
        "refused_sign_ins": narrowed(Activity.objects.filter(kind="refused", **between("happened_on", filters)),
                                     filters).count(),
        "personal_downloads": downloads["personal"] or 0,
        "quiet_people": quiet_people(uses, filters, now),
    }


def lines(filters):
    """Usage lines, newest first. Outlines of slums and cities are not loaded."""
    rows = narrowed(Activity.objects.filter(**between("happened_on", filters)), filters, city_field="city_id")
    if filters.kind:
        rows = rows.filter(kind=filters.kind)
    return rows.select_related("slum", "city__name").defer("slum__shape", "city__shape").order_by("-happened_on", "-id")


@lru_cache(maxsize=1)
def group_titles():
    """{group key: title} of the mastersheet's groups; they are fixed in its code."""
    from qgis_link import columns

    return {group["key"]: group["title"] for group in columns.fixed_groups()}


def in_use(filters):
    """Cities, slums and data groups, each with how many people used it and when last."""
    used = narrowed(Activity.objects.filter(kind__in=SLUM_USE_KINDS, slum__isnull=False,
                                            **between("happened_on", filters)), filters, city_field="city_id").order_by()
    figures = {"people": Count("username", distinct=True), "last": Max("happened_on")}
    cities = used.filter(city__isnull=False).values("city_id", "city__name__city_name").annotate(**figures)
    slums = used.values("slum_id", "slum__name", "city__name__city_name").annotate(**figures)
    titles = group_titles()
    groups = {}
    downloads = narrowed(Download.objects.filter(kind="data", **between("created_on", filters)), filters,
                         "sign_in__user_id", "slum__" + SLUM_CITY).order_by()
    for keys, user_id, last in downloads.values_list("groups", "sign_in__user_id").annotate(last=Max("created_on")):
        for key in keys or ():
            people, latest = groups.get(key, (set(), last))
            groups[key] = (people | {user_id}, max(latest, last))
    return {
        "cities": sorted(({"name": row["city__name__city_name"], "people": row["people"], "last": row["last"]}
                          for row in cities), key=lambda row: row["name"] or ""),
        "slums": sorted(({"name": row["slum__name"], "city": row["city__name__city_name"] or "", "people": row["people"],
                          "last": row["last"]} for row in slums), key=lambda row: row["last"], reverse=True),
        "groups": sorted(({"key": key, "title": titles.get(key, key), "people": len(people), "last": last}
                          for key, (people, last) in groups.items()), key=lambda row: row["title"]),
    }


def person(user, now):
    """Everything the page of one person shows besides the lines."""
    profile = access.profile_for(user)
    return {
        "cities": list(access.cities_for(user).values_list("name__city_name", flat=True)),
        "profile": profile.name if profile else "",
        "laptops": Laptop.objects.filter(user=user).select_related("decided_by"),
        "sign_ins": SignIn.objects.filter(user=user).select_related("laptop", "ended_by"),
        "access": ChangeAccess.objects.filter(user=user, ended_on__isnull=True, ends_on__gt=now).first(),
        "requests": ChangeRequest.objects.filter(user=user).select_related("slum").defer("slum__shape").order_by("-sent_on"),
    }


# -- one line in words ---------------------------------------------------------

REFUSALS = {
    "wrong_password": "wrong password", "locked": "locked after too many wrong tries", "shared_login": "shared login",
    "no_profile": "no sharing profile", "weak_password": "password too short", "laptop_waiting": "laptop waits for approval",
    "laptop_refused": "laptop was refused", "update_plugin": "plugin too old", "enough_today": "daily limit of slums reached",
    "other_machine": "sign-in used on another computer, so it was ended",
    "password_changed": "password was changed, so the laptop must sign in again",
}
LAPTOP_STATES = {"waiting": "asked for approval", "approved": "approved", "refused": "refused", "ended": "ended"}
CHANGE_STATES = {"waiting": "sent", "accepted": "accepted by {by}", "done": "closed, the new value has arrived",
                 "refused": "refused by {by}", "withdrawn": "withdrawn", "data_changed": "the field data has changed since"}
CHANGE_REFUSALS = {"value_changed": "the old value was not the present one", "not_found": "no such house",
                   "not_changeable": "this answer can't be changed here", "wrong_value": "the new value does not fit"}
REPORT_STATES = {"open": "sent", "fixed": "answered by {by}, fixed", "not_a_problem": "answered by {by}, not a problem"}
RELEASE_STAGES = {"pilot": "offered to pilot people only", "everyone": "offered to everyone", "withdrawn": "withdrawn"}
DATA_TEAM = "the data team"


def usernames():
    """{account id: username}, for `sentence`: a line keeps only the id of who decided."""
    return dict(User.objects.order_by().values_list("pk", "username"))


def slum_of(line):
    return line.slum.name if line.slum_id else "a slum that is no longer listed"


def count_of(number, one, many):
    return "{} {}".format(number, one if number == 1 else many)


def in_slum(line, before=" in "):
    return before + line.slum.name if line.slum_id else ""


def numbered(title, number, state, line, actor):
    """'Change request 12 in Shivaji Nagar: accepted by data.team'"""
    title = "{} {}".format(title, number) if number else title
    return "{}{}: {}".format(title, in_slum(line), state.format(by=actor or DATA_TEAM))


def by_whom(actor):
    return " by {}".format(actor) if actor else ""


def download_words(line, detail, actor):
    if detail.get("what") == "houses":
        text = "Downloaded the houses of {}, {}".format(slum_of(line), count_of(detail.get("rows", 0), "house", "houses"))
    else:
        text = "Downloaded household data of {}, {}".format(slum_of(line), count_of(detail.get("rows", 0), "row", "rows"))
        if detail.get("groups"):
            text += " ({})".format(", ".join(group_titles().get(key, str(key)) for key in detail["groups"]))
    return text + (", with personal columns" if detail.get("personal") else "")


def latest_words(line, detail, actor):
    return "Asked for the latest field data of {}".format(
        line.slum.name if line.slum_id else count_of(detail.get("slums", 1), "slum", "slums"))


def access_words(line, detail, actor):
    if detail.get("ended"):
        return "Sending changes was switched off" + by_whom(actor)
    until = parse_datetime(str(detail.get("until") or "")) if detail.get("until") else None
    if until is None:
        return "Sending changes was switched on" + by_whom(actor)
    until = timezone.localtime(until) if timezone.is_aware(until) else until
    return "Sending changes was switched on{} until {}".format(by_whom(actor), date_text(until, "j M Y, g:i A"))


def laptop_words(line, detail, actor):
    if detail.get("state") == "limit_lifted":
        return "The daily limit of slums was lifted for that day" + by_whom(actor)
    state = LAPTOP_STATES.get(detail.get("state"), detail.get("state") or "changed") + by_whom(actor)
    return "Laptop {} {}".format(line.laptop_name, state) if line.laptop_name else "Laptop {}".format(state)


def sign_out_words(line, detail, actor):
    text = "Was signed out" if detail.get("by") == "manager" else "Signed out"
    text += " on {}".format(line.laptop_name) if line.laptop_name else ""
    return text + ((by_whom(actor) or " by an administrator") if detail.get("by") == "manager" else "")


def sharing_words(line, detail, actor):
    if detail.get("act") == "checks":
        changed = detail.get("changed")
        return "Changed which data checks are shown" + (" ({})".format(count_of(changed, "check", "checks")) if changed else "")
    return "Sharing profile {}: {}{}".format(detail.get("profile", ""), detail.get("act") or "changed", by_whom(actor))


WORDS = {
    "sign_in": lambda line, detail, actor: "Signed in" + (" on {}".format(line.laptop_name) if line.laptop_name else ""),
    "sign_out": sign_out_words,
    "refused": lambda line, detail, actor: "Refused: {}".format(REFUSALS.get(detail.get("why"), detail.get("why") or "no reason noted")),
    "laptop": laptop_words,
    "download": download_words,
    "check": lambda line, detail, actor: "Checked for updates",
    "latest": latest_words,
    "report": lambda line, detail, actor: numbered(
        "Problem report", detail.get("report"), REPORT_STATES.get(detail.get("status"), "sent"), line, actor),
    "change": lambda line, detail, actor: numbered(
        "Change request", detail.get("request"), CHANGE_STATES.get(detail.get("state"), "sent"), line, actor),
    "change_try": lambda line, detail, actor: "A change{} was not taken: {}".format(
        in_slum(line), CHANGE_REFUSALS.get(detail.get("why"), "the server could not read the value")),
    "access": access_words,
    "sharing": sharing_words,
    "release": lambda line, detail, actor: "Plugin version {} {}{}".format(
        detail.get("version", ""), RELEASE_STAGES.get(detail.get("stage"), "changed"), ", compulsory" if detail.get("compulsory") else ""),
    "open_slum": lambda line, detail, actor: "Had {} open in a project".format(slum_of(line)),
    "tool": lambda line, detail, actor: "Used the tool: {}{}".format(TOOL_TITLES.get(detail.get("tool"), "unknown"), in_slum(line, ", ")),
}


def sent_later(line):
    """A line the plugin kept while it was offline."""
    return line.source == "plugin" and local_day(line.received_on) > local_day(line.happened_on)


def sentence(line, names=None):
    """The line in one plain sentence. Escape it on a page: names in it were typed by people.

    `names` is `usernames()`: with it the sentence says who approved, switched on or answered."""
    detail = line.detail if isinstance(line.detail, dict) else {}
    actor = (names or {}).get(whole(detail.get("by_id") or detail.get("by")))
    words = WORDS.get(line.kind)
    text = words(line, detail, actor) if words else activity.TITLES.get(line.kind, line.kind)
    return text + (" (sent later)" if sent_later(line) else "")


# -- lines from the plugin -----------------------------------------------------

def read_day(value):
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def whole(value):
    """A database id from JSON, or None. True is an int in Python and is no id."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2 ** 31 else None


def read_line(item, today):
    """(kind, slum id, tool, day) of one line a plugin sent, or None when it is wrong or unknown."""
    if not isinstance(item, dict):
        return None
    kind, tool, day = item.get("kind"), item.get("tool") or "", read_day(item.get("day"))
    slum_id = whole(item.get("slum_id"))
    if kind not in PLUGIN_KINDS or day is None or not today - datetime.timedelta(days=DAYS_BACK) <= day <= today:
        return None
    if item.get("slum_id") is not None and slum_id is None:
        return None
    if kind == "open_slum":
        return (kind, slum_id, "", day) if slum_id else None
    return (kind, slum_id, tool, day) if tool in TOOLS else None


def slums_by_id(slum_ids, **limits):
    """{id: Slum} with ward and city, without outlines."""
    rows = Slum.objects.select_related("electoral_ward__administrative_ward__city__name").defer(
        "shape", "electoral_ward__shape", "electoral_ward__administrative_ward__shape",
        "electoral_ward__administrative_ward__city__shape")
    return {slum.pk: slum for slum in rows.filter(pk__in=list(slum_ids), **limits)}


def city_ids_of(user):
    return list(access.cities_for(user).values_list("pk", flat=True))


def save_lines(sign_in, items, now):
    """Keep the plugin's lines for the signed-in person: one per kind, slum, tool and day. Returns how many are new."""
    today = local_day(now)
    wanted = []
    for item in items[:MAX_LINES]:
        line = read_line(item, today)
        if line and line not in wanted:
            wanted.append(line)
    if not wanted:
        return 0
    slums = slums_by_id({slum_id for _, slum_id, _, _ in wanted if slum_id},
                        **{SLUM_CITY + "__in": city_ids_of(sign_in.user)})
    added = 0
    with transaction.atomic():
        list(SignIn.objects.select_for_update().filter(user=sign_in.user).order_by("pk").values_list("pk", flat=True))
        first = min(day for _, _, _, day in wanted)
        kept = {
            (kind, slum_id, (detail or {}).get("tool", ""), local_day(happened_on))
            for kind, slum_id, detail, happened_on in Activity.objects.filter(
                user=sign_in.user, source="plugin", kind__in=PLUGIN_KINDS, happened_on__gte=at(first),
            ).values_list("kind", "slum_id", "detail", "happened_on")
        }
        for line in wanted:
            kind, slum_id, tool, day = line
            if line in kept or (slum_id and slum_id not in slums):
                continue
            activity.note(kind, sign_in.user, laptop=sign_in.laptop, slum=slums.get(slum_id),
                          detail={"tool": tool} if tool else {}, happened_on=now if day == today else at(day, 12),
                          source="plugin")
            added += 1
    return added


# -- old lines -----------------------------------------------------------------

def months_back(day, months):
    """First day of the month `months` before the month of `day`."""
    index = day.year * 12 + day.month - 1 - months
    return datetime.date(index // 12, index % 12 + 1, 1)


def clear_old(now):
    """Turn whole months older than QGIS_USAGE_MONTHS into monthly totals. Returns how many lines went.

    Lines about change requests and the change switch stay for good. The totals and the deletion of a batch are one
    transaction on locked lines, so running twice, or twice at once, counts nothing twice."""
    before = at(months_back(local_day(now), settings.QGIS_USAGE_MONTHS))
    cleared = 0
    while True:
        batch = clear_batch(before)
        if not batch:
            return cleared
        cleared += batch


def clear_batch(before):
    with transaction.atomic():
        rows = list(Activity.objects.select_for_update().filter(happened_on__lt=before).exclude(kind__in=KEPT_KINDS)
                    .order_by("pk").values_list("pk", "username", "city_id", "happened_on", "kind")[:CLEAR_BATCH])
        totals = {}
        for _, username, city_id, happened_on, kind in rows:
            key = (username, city_id, local_day(happened_on).replace(day=1), kind)
            totals[key] = totals.get(key, 0) + 1
        for (username, city_id, month, kind), count in totals.items():
            total, _ = UsageMonth.objects.get_or_create(username=username, city_id=city_id, month=month, kind=kind)
            UsageMonth.objects.filter(pk=total.pk).update(count=F("count") + count)
        Activity.objects.filter(pk__in=[row[0] for row in rows]).delete()
    return len(rows)
