"""What a GIS member should know before trusting a slum: counts, switches and house numbers, nothing about a household."""

from component.area_summary import in_progress
from qgis_link import codes, gaps
from qgis_link.models import ProblemReport, SlumVerdict
from survey.models import SlumDataVersion, SlumSyncSetting, SyncDuplicate

PROVIDER = "avni"
NUMBER_LISTS = gaps.LISTS + ("on_shop_layer",)


def verdict_of(slum):
    found = SlumVerdict.objects.filter(slum=slum).first() or SlumVerdict(slum=slum)
    return {"key": found.verdict, "title": found.get_verdict_display(), "note": found.note, "set_on": found.set_on}


def open_duplicates(slum):
    """House numbers two households claim in AVNI. The second one is not in the household table until it is solved."""
    return SyncDuplicate.objects.filter(provider=PROVIDER, kind=SyncDuplicate.HOUSEHOLD, status=SyncDuplicate.OPEN,
                                        slum=slum).order_by()


def slum_health(slum, households=True):
    """Times are datetimes; the route writes them out. "survey_in_progress" is kept per city, not per slum.

    `households` False: the person may not see households, so nothing counts or lists them."""
    found = gaps.house_gaps(slum) if households else None
    version = SlumDataVersion.objects.filter(slum=slum).order_by("-version").first()
    setting = SlumSyncSetting.objects.filter(slum=slum).first()
    return dict(
        {key: found[key] if found else [] for key in NUMBER_LISTS},
        verdict=verdict_of(slum),
        survey_in_progress=in_progress(slum.electoral_ward.administrative_ward.city_id),
        sync_enabled=setting.sync_enabled if setting else True,
        version_started_on=version.started_on if version else None,
        version_waiting=version.is_waiting if version else False,
        open_duplicates=open_duplicates(slum).count(),
        open_reports=ProblemReport.objects.filter(slum=slum, status="open").count(),
        synced_on=codes.synced([slum.pk]).get(slum.pk),
        gaps=gaps.counts(found) if found else None,
    )
