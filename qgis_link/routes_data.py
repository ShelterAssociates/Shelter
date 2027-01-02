"""Cities, slums, houses, household data and health."""

import datetime

from django.conf.urls import url
from django.db.models import Count, Max
from django.utils import timezone
from rest_framework.response import Response

from component.area_summary import SKIP_STATUSES
from master.models import Slum
from qgis_link import access, activity, alerts, changes, city_map, codes, columns, gaps, health, laptops, rows, shapes
from qgis_link.answers import Refused
from qgis_link.api import KeyView
from qgis_link.models import Download, SlumVerdict
from survey.models import Record

CHECK_NOTED_EVERY = 60 * 60


def iso(moment):
    """ISO 8601 with the offset, or None."""
    return timezone.localtime(moment).replace(microsecond=0).isoformat() if moment else None


def day(moment):
    return timezone.localtime(moment).date().isoformat() if isinstance(moment, datetime.datetime) else None


def note_download(request, slum, kind, now, count, groups=(), personal=False):
    Download.objects.create(sign_in=request.auth, slum=slum, slum_name=slum.name[:300], kind=kind, groups=list(groups),
                            rows=count, has_personal=personal, created_on=now)
    activity.note("download", request.user, laptop=request.auth.laptop, slum=slum,
                  detail={"what": kind, "groups": list(groups), "rows": count, "personal": personal})


class Cities(KeyView):
    def get(self, request):
        cities = list(access.cities_for(request.user).values_list("id", "name__city_name"))
        ids = [city_id for city_id, _ in cities]
        ward_city = "electoral_ward__administrative_ward__city_id"
        slums = dict(Slum.objects.filter(**{ward_city + "__in": ids}).order_by().values_list(ward_city).annotate(Count("pk")))
        synced = dict(Record.objects.filter(city_id__in=ids).order_by().values_list("city_id").annotate(Max("synced_on")))
        return Response([{"id": city_id, "name": name.strip(), "slums": slums.get(city_id, 0),
                          "synced_on": iso(synced.get(city_id))} for city_id, name in cities])


class Slums(KeyView):
    """Without the mastersheet permission a member gets the houses, and no count of households."""

    def get(self, request, city_id):
        city = access.city_for(request.user, city_id)
        found = list(Slum.objects.filter(electoral_ward__administrative_ward__city=city).order_by("name", "pk").values_list(
            "pk", "name", "shelter_slum_code", "electoral_ward__administrative_ward__name", "electoral_ward__name", "status",
            "current_status"))
        ids = [row[0] for row in found]
        profile, sees = access.profile_for(request.user), access.may_see_households(request.user)
        synced = codes.synced(ids)
        code = codes.codes_for(ids, profile, synced)
        counted = gaps.kept_city_gaps(ids, codes.gap_code(ids, synced, {pk: code[pk]["shape"] for pk in ids}))
        marks = changes.mark_codes(ids) if sees else {}
        verdicts = dict(SlumVerdict.objects.filter(slum_id__in=ids).values_list("slum_id", "verdict"))
        if alerts.first_time("check-{}".format(request.auth.laptop_id), CHECK_NOTED_EVERY):
            activity.note("check", request.user, laptop=request.auth.laptop, city=city, detail={"slums": len(ids)})
        until = changes.may_change_until(request.user, timezone.now())
        return Response({"ward_code": codes.ward_code(city), "may_change_until": until, "households": sees,
                         "may_make_maps": bool(profile and profile.may_make_maps), "shared": columns.shared_now(profile), "slums": [dict(
            code[pk], id=pk, marks=marks.get(pk, ""), name=name, code=slum_code or "", admin_ward=admin_ward,
            electoral_ward=electoral_ward, active=bool(status) and current_status not in SKIP_STATUSES, houses=counted[pk]["houses"],
            households=counted[pk]["households"] if sees else None, synced_on=iso(synced.get(pk)),
            verdict=verdicts.get(pk, "not_reviewed"),
            gaps={key: counted[pk][key] for key in ("surveyed_not_on_map", "on_map_not_surveyed")} if sees else None,
        ) for pk, name, slum_code, admin_ward, electoral_ward, status, current_status in found]})


class Boundaries(KeyView):
    def get(self, request, city_id):
        city = access.city_for(request.user, city_id)
        return Response(dict(shapes.boundaries(city), ward_code=codes.ward_code(city)))


class CityMap(KeyView):
    """Everything the city map needs in one answer: outlines and figures of the slums and wards, no household."""

    def get(self, request, city_id):
        return Response(city_map.city_map(access.city_for(request.user, city_id), access.may_see_households(request.user)))


class Houses(KeyView):
    def get(self, request, slum_id):
        slum = access.slum_for(request.user, slum_id)
        # The code is read before the houses: a change in between is then fetched again, not missed.
        shape = codes.shape_codes([slum.pk])[slum.pk]
        found = shapes.houses(slum)
        note_download(request, slum, "houses", timezone.now(), found["total"])
        return Response(dict(found, site=shapes.site(slum), slum_id=slum.pk, slum_name=slum.name, shape=shape))


class Groups(KeyView):
    def get(self, request):
        titles = columns.group_titles()
        return Response([{"key": key, "title": titles[key], "default": key in columns.STARTING_GROUPS}
                         for key in columns.shared_groups(access.profile_for(request.user))])


class Data(KeyView):
    def get(self, request, slum_id):
        now = timezone.now()
        slum = access.slum_for(request.user, slum_id)
        if not access.may_see_households(request.user):
            raise Refused(403, "not_allowed")
        laptops.check_day_limit(request.user, slum, now)
        profile = access.profile_for(request.user)
        asked = request.query_params.get("groups")
        shared = columns.shared_groups(profile)
        groups = shared if asked is None else [key for key in shared if key in asked.split(",")]
        code = codes.codes_for([slum.pk], profile)[slum.pk]["data"]
        table, values = rows.household_table(slum, profile, groups, now, changes.open_keys(slum))
        if values:
            changes.settle(slum, values)
        note_download(request, slum, "data", now, len(table["rows"]), groups, table["personal"])
        return Response(dict(table, slum_id=slum.pk, data=code,
                             may_change=changes.for_data(request.user, profile, groups, now)))


class Health(KeyView):
    def get(self, request, slum_id):
        slum = access.slum_for(request.user, slum_id)
        found = health.slum_health(slum, access.may_see_households(request.user))
        found["verdict"]["set_on"] = iso(found["verdict"]["set_on"])
        return Response(dict(found, slum_id=slum.pk, synced_on=iso(found["synced_on"]),
                             version_started_on=day(found["version_started_on"])))


urlpatterns = [
    url(r"^cities/$", Cities.as_view(), name="cities"),
    url(r"^cities/(?P<city_id>\d{1,9})/slums/$", Slums.as_view(), name="slums"),
    url(r"^cities/(?P<city_id>\d{1,9})/boundaries/$", Boundaries.as_view(), name="boundaries"),
    url(r"^cities/(?P<city_id>\d{1,9})/map/$", CityMap.as_view(), name="city_map"),
    url(r"^slums/(?P<slum_id>\d{1,9})/houses/$", Houses.as_view(), name="houses"),
    url(r"^slums/(?P<slum_id>\d{1,9})/data/$", Data.as_view(), name="data"),
    url(r"^slums/(?P<slum_id>\d{1,9})/health/$", Health.as_view(), name="health"),
    url(r"^groups/$", Groups.as_view(), name="groups"),
]
