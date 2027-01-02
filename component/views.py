import math
from urllib import request

import logging
import threading
import uuid
from types import SimpleNamespace
from django.shortcuts import render, get_object_or_404
from django.http import HttpResponse, JsonResponse
from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test, permission_required
from django.contrib.admin.views.decorators import staff_member_required
from django.conf import settings
from django.contrib.auth.models import User
from itertools import groupby
from collections import OrderedDict
import json
import os
import subprocess
import tempfile
import zipfile
import time as pytime
from concurrent.futures import ThreadPoolExecutor
from calendar import monthrange
from datetime import date, datetime as DateTime
from django.contrib.auth.decorators import login_required
from .kobotoolbox import *
from .forms import KMLUpload
from .kmlparser import KMLParser, KMLValidationError
from utils.kml import UnsafeKMLError
from .models import Metadata
from .cipher import *
from master.models import Slum, Rapid_Slum_Appraisal, drainage
from photos.views import permitted_cities
from sponsor.models import SponsorProject, SponsorProjectDetails
from avni.client import client as avni_client
from utils.utils_permission import (
    apply_permissions_ajax,
    access_right,
    deco_rhs_permission,
)
from django.core.exceptions import PermissionDenied
from django.db import close_old_connections, connection, transaction
from django.db.models import F
from django.db.models import Q
from django.db.models import Max
from django.contrib.contenttypes.models import ContentType
from django.db.models.functions import TruncMonth
from django.views.decorators.http import require_GET, require_POST
from django.utils.text import slugify
from helpers.validators import validate_shelter_email
from django.utils import timezone
from mastersheet.models import ToiletConstruction
from xml.sax.saxutils import escape
from component.models import Component, ComponentChange, ComponentMetric
from component import boundaries, changes as component_changes
from component.layer_dates import layer_dates
from component.services.helper import (
    _get_ward_children,
    _get_ward_wise_data,
    _get_ward_road_lengths,
    _get_ward_component_counts,
    _get_line_only_metadata_names,
    compute_auto_metric,
)

from graphs.models import HouseholdData
from helpers.services.send_email import send_email
from notification.services import routine
from utils.dated import without_dates

logger = logging.getLogger(__name__)


def _log_component_timing(stage, started_at, started_queries, **details):
    elapsed_ms = (pytime.perf_counter() - started_at) * 1000.0
    query_delta = len(connection.queries) - started_queries
    extra = ""
    if details:
        extra = " | " + ", ".join(
            "{}={}".format(key, value) for key, value in details.items()
        )
    message = "Component timing [{}]: {:.1f} ms, queries=+{}{}".format(
        stage, elapsed_ms, query_delta, extra
    )
    logger.info(message)


slum_list = [
    "223",
    "1925",
    "1923",
    "1927",
    "1062",
    "1050",
    "1061",
    "1061",
    "1914",
    "763",
    "29",
    "672",
    "525",
    "686",
    "546",
    "547",
    "572",
    "529",
    "1363",
    "175",
    "514",
    "760",
    "639",
    "672",
    "820",
    "1026",
    "1008",
    "1169",
    "1639",
    "1644",
    "1647",
    "1171",
    "1645",
    "1170",
    "1640",
    "1641",
    "1136",
    "1164",
    "1137",
    "1642",
    "1142",
    "1069",
    "1026",
    "1034",
    "1012",
    "1048",
    "1050",
    "1054",
    "1057",
    "1119",
    "1020",
    "1030",
    "1028",
    "1057",
    "1652",
    "1283",
    "1288",
    "1095",
    "1096",
    "1097",
    "1099",
    "1100",
    "1101",
    "1098",
    "1104",
    "1107",
    "1111",
    "1079",
    "1080",
    "1342",
    "1083",
    "1672",
    "1673",
    "1085",
    "1086",
    "1087",
    "1077",
    "1091",
    "1092",
    "1665",
    "1081",
    "1082",
    "1338",
    "1084",
    "1074",
    "1340",
    "1350",
    "1088",
    "1089",
    "1075",
    "1076",
    "1090",
    "1093",
    "1344",
    "1094",
    "1349",
    "1102",
    "1103",
    "1666",
    "1105",
    "1106",
    "1343",
    "1108",
    "1109",
    "1346",
    "1078",
    "1112",
    "1115",
    "1116",
    "1113",
    "1341",
    "1117",
    "1339",
    "1110",
    "1375",
    "1259",
    "1198",
    "1293",
    "1200",
    "1288",
    "1283",
    "1971",
    "1972",
    "1929",
    "2019",
    "2020",
    "2021",
    "2023"
]

# Slums treated as "Towns" (Nagar Panchayat) rather than plain slums:
# "Slum boundary" renders as "Town boundary", RHS output substitutes
# town_name for slum_name/admin_ward, and MLG-only project details are
# exposed. See usages below and in get_kobo_RHS_data().
TOWN_SLUM_IDS = ["1971", "1972", "2023"]

# Slums for which the "Status of sanitation (post SBM)" section is hidden
# entirely (filter panel + RIM field data). Kept separate from
# TOWN_SLUM_IDS even though the ids currently match — a conceptually
# distinct rule.
HIDE_POST_SBM_SLUM_IDS = ["1971", "1972", "2023"]

# Cities whose filter panel leaves out the SBM filters (the "post SBM" section and
# SBM_FILTER_NAMES); the other sanitation filters stay. 19 = Ichalkaranji.
HIDE_SBM_CITY_IDS = [19]

# Cities whose shops come from the household survey ("Shop" filters) in every slum,
# as for the slums in slum_list, instead of the "Shops" KML layer. 19 = Ichalkaranji.
SURVEY_SHOP_CITY_IDS = [19]


def survey_shops(slum):
    """True when the slum's shops come from the household survey, not the "Shops" KML layer."""
    ward = slum.electoral_ward
    return str(slum.id) in slum_list or (ward is not None and ward.administrative_ward.city_id in SURVEY_SHOP_CITY_IDS)
SBM_FILTER_NAMES = ["SBM Toilets"]

# Map layers whose geometry is always sent inline, even in ?geom=panel mode.
# They are only a handful of features each and the panel is unusable without
# them: the boundary is auto-selected on open, and "Admin Ward Area" backs the
# ward chips and the ward overlay. Everything else is fetched on demand by
# get_component_geometry. Names are the display names, so "Town boundary" (the
# TOWN_SLUM_IDS rename of "Slum boundary") is listed too.
INLINE_GEOMETRY_NAMES = {"Slum boundary", "Town boundary", "Admin Ward Area"}

# How many rejected-placemark errors the non-AJAX fallback banner shows before
# it truncates. The AJAX upload modal always lists all of them.
PREVIEW_ERROR_COUNT = 10

# How many recently-uploaded slums the shortcut card lists.
RECENT_UPLOAD_COUNT = 10


def build_slum_search_index(user):
    """Flat slum -> full-path rows backing the "Search slum" box on the upload page.

    Rendered into the page once and filtered client-side, the same way the
    components list is. Deliberately avoids master:modelList, which is
    @csrf_exempt with no @login_required.

    values_list, not select_related: Slum.shape, ElectoralWard.shape and
    AdministrativeWard.shape are all PolygonFields, so select_related would
    transfer and parse three geometries per row on every page load.
    """
    rows = (
        Slum.objects.filter(
            electoral_ward__isnull=False,
            electoral_ward__administrative_ward__isnull=False,
            # Same city rule as Slum.has_permission, applied as one queryset
            # filter instead of per object.
            electoral_ward__administrative_ward__city__in=permitted_cities(user),
        )
        .order_by("name")
        .values_list(
            "id",
            "name",
            "status",
            "electoral_ward__id",
            "electoral_ward__name",
            "electoral_ward__administrative_ward__id",
            "electoral_ward__administrative_ward__name",
            "electoral_ward__administrative_ward__city__id",
            "electoral_ward__administrative_ward__city__name__city_name",
        )
    )
    return [
        {
            "id": sid,
            "name": name,
            # Inactive slums stay listed: master.views.slumList has no status
            # filter, so they are already selectable in the dropdowns below.
            "active": status,
            "ew_id": ew_id,
            "ew": ew_name,
            "aw_id": aw_id,
            "aw": aw_name,
            "city_id": city_id,
            "city": city_name,
        }
        for (
            sid,
            name,
            status,
            ew_id,
            ew_name,
            aw_id,
            aw_name,
            city_id,
            city_name,
        ) in rows
    ]


def boundary_plan(parser, slum, update_both, confirmed):
    """What an upload will do to the slum's boundary, or None when the file has none.

    Raises BoundaryNeedsConfirmation when the new outline is far from one it
    replaces and the user has not confirmed it yet.
    """
    shapes = parser.shapes_of(boundaries.BOUNDARY_CODE) if slum else []
    if not shapes:
        return None
    outline, reason = boundaries.single_outline(shapes) if update_both else (None, "")
    if not confirmed:
        replaced = [boundaries.layer_shapes(slum), [slum.shape] if outline and slum.shape else []]
        warnings = [boundaries.far_apart(slum.name, old, shapes) for old in replaced]
        warnings = [warning for warning in warnings if warning][:1]
        if warnings:
            raise boundaries.BoundaryNeedsConfirmation(warnings)
    if outline:
        note = "Boundary updated on the overall map and in the slum-wise layer."
    elif update_both:
        note = "Boundary updated in the slum-wise layer only: {}.".format(reason)
    else:
        note = "Boundary updated in the slum-wise layer only."
    return {"outline": outline, "note": note, "old": boundaries.old_outlines(slum)}


@staff_member_required
@permission_required("component.can_upload_KML", raise_exception=True)
def kml_upload(request):
    context_data = {}
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
    if request.method != "POST":
        # The upload modal is the only reporter on this screen. Drain anything
        # still queued so a stale banner can't reappear on refresh.
        list(messages.get_messages(request))
    if request.method == "POST":
        form = KMLUpload(request.POST or None, request.FILES)
        if form.is_valid():
            docFile = request.FILES["kml_file"].read()
            data = form.cleaned_data["slum_name"]
            if form.cleaned_data["level"] == "City":
                data = form.cleaned_data["City"]
            try:
                objKML = KMLParser(docFile, data, form.cleaned_data["delete_flag"])
                boundary = boundary_plan(
                    objKML,
                    data if form.cleaned_data["level"] == "Slum" else None,
                    form.cleaned_data["update_both"],
                    request.POST.get("confirmed") == "true",
                )
                target = data if form.cleaned_data["level"] == "Slum" else None
                layers_before = set(
                    target.components.values_list("metadata__code", flat=True).distinct()
                ) if target else set()
                with transaction.atomic():
                    parsed_data = objKML.other_components()
                    if boundary and boundary["outline"]:
                        boundaries.save_overall(data, boundary["outline"])
                context_data["parsed"] = [
                    k for k, v in parsed_data.items() if v == True
                ]
                context_data["unparsed"] = [
                    k for k, v in parsed_data.items() if v == False
                ]

                # "Success" means the file was read, every folder in it
                # matched a known component (Metadata.code), and something
                # was actually saved — never just "no exception was raised".
                # A folder lands in `unparsed` when its name doesn't match
                # any Metadata.code: nothing is written to the database for
                # it, so that must be reported as a failure. (Topology/hard
                # validation errors are a separate concern, handled by the
                # KMLValidationError branch below — left untouched here.)
                upload_ok = bool(context_data["parsed"]) and not context_data["unparsed"]

                if upload_ok:
                    upload_message = "KML uploaded successfully"
                    add_message = messages.success
                elif context_data["parsed"]:
                    upload_message = (
                        "KML upload failed — saved: {}. NOT recognized / NOT "
                        "saved: {}.".format(
                            ", ".join(context_data["parsed"]),
                            ", ".join(context_data["unparsed"]),
                        )
                    )
                    add_message = messages.error
                elif context_data["unparsed"]:
                    upload_message = (
                        "KML upload failed — nothing was saved. No folder "
                        "matched a known component name: {}.".format(
                            ", ".join(context_data["unparsed"])
                        )
                    )
                    add_message = messages.error
                else:
                    upload_message = (
                        "KML upload failed — no components found in the file."
                    )
                    add_message = messages.error

                if not is_ajax:
                    add_message(request, upload_message)

                city = form.cleaned_data.get("City")
                slum = form.cleaned_data.get("slum_name")

                # ---- Optional inline metric (slum-level uploads only — a
                # ComponentMetric row is scoped to one slum) ----
                metric_info = None
                needs_metric = []
                if slum:
                    parsed_metadata = list(
                        Metadata.objects.filter(
                            type="C", code__in=context_data["parsed"]
                        )
                    )
                    metric_value = form.cleaned_data.get("metric_value")
                    # Only apply the single inline value when exactly one
                    # component type was parsed in this upload — with more
                    # than one, we can't tell which type it belongs to, so
                    # we fall through to the per-type post-upload prompt
                    # instead of guessing.
                    if metric_value is not None and len(parsed_metadata) == 1:
                        target_metadata = parsed_metadata[0]
                        ComponentMetric.objects.update_or_create(
                            slum=slum,
                            metadata=target_metadata,
                            defaults={
                                "value": metric_value,
                                "unit": form.cleaned_data["metric_unit"],
                                "unit_label": "",
                                "updated_by": request.user,
                            },
                        )
                        metric_info = {
                            "component": target_metadata.name,
                            "value": str(metric_value),
                            "unit": form.cleaned_data["metric_unit"],
                            "reason": form.cleaned_data.get("metric_reason", ""),
                        }

                    existing_metric_ids = set(
                        ComponentMetric.objects.filter(
                            slum=slum, metadata__in=parsed_metadata
                        ).values_list("metadata_id", flat=True)
                    )
                    line_only_names = set(_get_line_only_metadata_names(slum))
                    needs_metric = [
                        metadata.name
                        for metadata in parsed_metadata
                        if metadata.show_metric
                        and metadata.name in line_only_names
                        and metadata.id not in existing_metric_ids
                    ]

                # Every upload that saved something is recorded, for the layer dates.
                # "partial" ones stay out of the 9 AM email, unless they replaced a boundary.
                if context_data["parsed"]:
                    component_changes.record(
                        ComponentChange.UPLOAD,
                        request.user,
                        slum=slum,
                        city=city,
                        level=form.cleaned_data["level"],
                        component_name=", ".join(context_data["parsed"]),
                        reason=(metric_info or {}).get("reason", ""),
                        details={
                            "parsed": context_data["parsed"],
                            "new": [c for c in context_data["parsed"] if slum and c not in layers_before],
                            "partial": not (upload_ok or boundary),
                            "metric": metric_info,
                            "replaced": bool(form.cleaned_data.get("delete_flag")),
                            "boundary": boundary and {
                                "note": boundary["note"], "old": [boundary["old"]],
                            },
                        },
                    )

                if is_ajax:
                    return JsonResponse(
                        {
                            "success": upload_ok,
                            "message": upload_message,
                            "parsed": context_data["parsed"],
                            "unparsed": context_data["unparsed"],
                            "needs_metric": needs_metric,
                            "object_id": slum.id if slum else None,
                            "boundary_note": boundary["note"] if boundary else "",
                            "told": routine.words("The GIS team will see it in tomorrow's 9 AM email.", ""),
                        }
                    )
            except boundaries.BoundaryNeedsConfirmation as far:
                if is_ajax:
                    return JsonResponse(
                        {"success": False, "needs_confirm": True, "warnings": far.warnings}
                    )
                messages.error(request, "Nothing was saved. {}".format(far))
            except KMLValidationError as ve:
                summary = "KML upload rejected — {} issue(s) found. Nothing was saved.".format(
                    len(ve.errors)
                )
                if is_ajax:
                    # The upload modal renders the full list; adding a Django
                    # message too would dump every error into the next page load.
                    return JsonResponse(
                        {
                            "success": False,
                            "message": summary,
                            "errors": {"kml_file": ve.errors},
                        },
                        status=400,
                    )
                # Non-AJAX fallback: a banner can't usefully hold thousands of
                # lines, so show a summary plus the first few.
                preview = ve.errors[:PREVIEW_ERROR_COUNT]
                error_message = summary + "\n- " + "\n- ".join(preview)
                remaining = len(ve.errors) - len(preview)
                if remaining > 0:
                    error_message += "\n- …and {} more.".format(remaining)
                messages.error(request, error_message)
            except UnsafeKMLError as e:
                error_message = str(e)
                if is_ajax:
                    return JsonResponse(
                        {"success": False, "message": error_message}, status=400
                    )
                messages.error(request, error_message)
            except Exception:
                logger.exception("KML upload parse failed")
                error_message = "Some error occurred while parsing. KML file is not in the required format."
                if is_ajax:
                    return JsonResponse(
                        {"success": False, "message": error_message}, status=400
                    )
                messages.error(request, error_message)
        elif is_ajax:
            errors = {
                field: [str(e) for e in errs] for field, errs in form.errors.items()
            }
            return JsonResponse(
                {
                    "success": False,
                    "message": "Please correct the errors below.",
                    "errors": errors,
                },
                status=400,
            )
    else:
        form = KMLUpload()
    metadata_component = Metadata.objects.filter(type="C").values_list(
        "code", flat=True
    )
    context_data["component"] = metadata_component
    context_data["slum_search_index"] = build_slum_search_index(request.user)
    context_data["form"] = form
    return render(request, "kml_upload.html", context_data)


# @user_passes_test(lambda u: u.is_superuser)
# @access_right
def get_component(request, slum_id):
    """Get component/filter/sponsor data for the selected slum.
    Here sponsor data is fetch according to user role access rights
    """
    request_started_at = pytime.perf_counter()
    request_started_queries = len(connection.queries)

    # ?geom=panel returns metadata and counts only for large map layers; their
    # geometry comes from get_component_geometry. Omitting it makes no
    # difference to any value the panel displays.
    panel_only = request.GET.get("geom") == "panel"

    slum_lookup_started_at = pytime.perf_counter()
    slum_lookup_started_queries = len(connection.queries)
    slum = get_object_or_404(
        Slum.objects.select_related("electoral_ward__administrative_ward__city__name"),
        pk=slum_id,
    )
    _log_component_timing(
        "slum_lookup",
        slum_lookup_started_at,
        slum_lookup_started_queries,
        slum_id=slum_id,
    )

    if slum.current_status == "sra":
        _log_component_timing(
            "early_exit_sra",
            request_started_at,
            request_started_queries,
            slum_id=slum_id,
        )
        return JsonResponse({"status": "sra", "data": None})
    if slum.current_status == "road_widening":
        _log_component_timing(
            "early_exit_road_widening",
            request_started_at,
            request_started_queries,
            slum_id=slum_id,
        )
        return JsonResponse({"status": "road_widening", "data": None})

    city_name = slum.electoral_ward.administrative_ward.city.name.city_name

    sponsor_lookup_started_at = pytime.perf_counter()
    sponsor_lookup_started_queries = len(connection.queries)
    sponsors = []
    sponsor_project_detail_ids = set()

    if not request.user.is_anonymous:
        # Exclude sponsor ID 10 (Toilet Facilitation under SBM Toilets)
        sponsors = list(
            request.user.sponsor_set.exclude(id=10).values_list("id", flat=True)
        )
        sponsor_project_detail_ids = set(
            SponsorProject.objects.filter(sponsor_id__in=sponsors).values_list(
                "id", flat=True
            )
        )
    _log_component_timing(
        "sponsor_lookup",
        sponsor_lookup_started_at,
        sponsor_lookup_started_queries,
        sponsor_count=len(sponsors),
        sponsor_project_count=len(sponsor_project_detail_ids),
    )

    # Survey shops ("Shop" filters) or the "Shops" KML layer, never both.
    metadata_lookup_started_at = pytime.perf_counter()
    metadata_lookup_started_queries = len(connection.queries)
    if survey_shops(slum):
        metadata_qs = (
            Metadata.objects.filter(visible=True)
            .exclude(name="Shops")
            .select_related("section")
            .order_by("section__order", "order")
        )
    else:
        metadata_qs = (
            Metadata.objects.filter(visible=True)
            .exclude(name="Shop")
            .select_related("section")
            .order_by("section__order", "order")
        )
    if slum_id in HIDE_POST_SBM_SLUM_IDS:
        metadata_qs = metadata_qs.exclude(section__name="Status of sanitation (post SBM)")
    if slum.electoral_ward.administrative_ward.city_id not in CONSENT_CITY_IDS:
        metadata_qs = metadata_qs.exclude(code__startswith=CONSENT + ":")
    if slum.electoral_ward.administrative_ward.city_id in HIDE_SBM_CITY_IDS:
        metadata_qs = metadata_qs.exclude(section__name="Status of sanitation (post SBM)").exclude(
            name__in=SBM_FILTER_NAMES
        )
    metadata = list(metadata_qs)
    _log_component_timing(
        "metadata_lookup",
        metadata_lookup_started_at,
        metadata_lookup_started_queries,
        metadata_count=len(metadata),
    )

    fields_code = [metad.code for metad in metadata if metad.type == "F" and metad.code]
    fields = list({str(code.split(":")[0]) for code in fields_code})

    rhs_lookup_started_at = pytime.perf_counter()
    rhs_lookup_started_queries = len(connection.queries)
    rhs_analysis = {}
    if fields:
        rhs_analysis = get_household_analysis_data(
            slum.electoral_ward.administrative_ward.city.id, slum.id, fields
        )
    _log_component_timing(
        "rhs_analysis",
        rhs_lookup_started_at,
        rhs_lookup_started_queries,
        field_count=len(fields),
        analysis_keys=len(rhs_analysis),
    )

    component_lookup_started_at = pytime.perf_counter()
    component_lookup_started_queries = len(connection.queries)
    component_metadata_ids = [metad.id for metad in metadata if metad.type == "C"]
    component_map = {}
    if component_metadata_ids:
        component_qs = (
            slum.components.filter(metadata_id__in=component_metadata_ids)
            .select_related("metadata", "metadata__section")
            .order_by("metadata__section__order", "metadata__order", "housenumber")
        )
        for comp in component_qs:
            component_map.setdefault(comp.metadata_id, []).append(comp)

    sponsor_metadata_codes = sorted(
        {int(metad.code) for metad in metadata if metad.type == "S" and metad.code}
    )
    sponsor_details_by_project = {}
    if sponsor_metadata_codes:
        sponsor_details_qs = SponsorProjectDetails.objects.filter(
            slum=slum, sponsor_project_id__in=sponsor_metadata_codes
        ).values_list("sponsor_project_id", "household_code")
        for sponsor_project_id, household_code in sponsor_details_qs:
            sponsor_households = []
            if household_code:
                for item in household_code:
                    if isinstance(item, list):
                        sponsor_households.extend(item)
                    elif isinstance(item, int):
                        sponsor_households.append(item)
                    elif isinstance(item, (str, bytes, bytearray)):
                        try:
                            parsed = json.loads(item)
                            if isinstance(parsed, list):
                                sponsor_households.extend(parsed)
                            else:
                                sponsor_households.append(parsed)
                        except Exception:
                            pass
            sponsor_details_by_project[sponsor_project_id] = sponsor_households

    _log_component_timing(
        "component_prefetch",
        component_lookup_started_at,
        component_lookup_started_queries,
        component_metadata_count=len(component_metadata_ids),
        sponsor_project_count=len(sponsor_metadata_codes),
    )

    # Metric (length/count) per component type — manual ComponentMetric
    # value first, else auto-calculated from geometry, never hardcoded.
    # Computed once up front rather than per-type so
    # `_get_line_only_metadata_names` (a slum-wide query) isn't re-run for
    # every single component type below.
    manual_metrics = {}
    line_metadata_names = []
    if component_metadata_ids:
        manual_metrics = {
            m.metadata_id: m
            for m in ComponentMetric.objects.filter(
                slum=slum, metadata_id__in=component_metadata_ids
            )
        }
        line_metadata_names = _get_line_only_metadata_names(slum)

    lstcomponent = []
    sponsor_houses = []
    # Iterate through each filter and assign answers to child if available
    for metad in metadata:
        component = {}
        component["name"] = metad.name
        if component["name"] == "Slum boundary" and slum_id in TOWN_SLUM_IDS:
            component["name"] = "Town boundary"
        component["level"] = metad.level
        component["section"] = metad.section.name
        component["section_order"] = metad.section.order
        component["type"] = metad.type
        component["show_metric"] = metad.show_metric
        component["show_zoom_list"] = metad.show_zoom_list
        component["order"] = metad.order
        component["blob"] = metad.blob
        component["icon"] = str(metad.icon.url) if metad.icon else ""
        component["child"] = []

        if metad.type == "C":
            comps = component_map.get(metad.id, [])
            component["child_count"] = len(comps)

            # In panel mode the geometry for large layers is left out and
            # fetched separately by get_component_geometry, so the panel can
            # render without waiting on ~35k GeoJSON features. Skipping the
            # json.loads below is also what makes panel mode cheap to compute.
            if panel_only and component["name"] not in INLINE_GEOMETRY_NAMES:
                component["geometry_deferred"] = True
            else:
                for comp in comps:
                    component["child"].append(
                        {
                            "housenumber": comp.housenumber,
                            "shape": json.loads(comp.shape.json),
                        }
                    )

            if metad.show_metric:
                manual = manual_metrics.get(metad.id)
                if manual:
                    component["metric"] = {
                        "source": "manual",
                        "value": str(manual.value),
                        "unit": manual.unit,
                    }
                else:
                    value, unit = compute_auto_metric(slum, metad, line_metadata_names)
                    component["metric"] = {
                        "source": "auto",
                        "value": round(value, 1) if unit == "m" else value,
                        "unit": unit,
                    }
        elif metad.type == "F" and metad.code != "":
            field = metad.code.split(":")

            if (
                city_name != "Kolhapur"
                and field[0] == "If individual water connection, type of water meter?"
            ):
                pass
            else:
                if field[0] in rhs_analysis:
                    options = [
                        rhs_analysis[field[0]][option]
                        for option in filter_answers(field[1])
                        if option in rhs_analysis[field[0]]
                    ]
                    component["child"] = list(set(sum(options, [])))
        # # Sponsor : Depending on superuser or sponsor render the data accordingly
        elif metad.type == "S" and (
            metad.authenticate == False or not request.user.is_anonymous
        ):
            if metad.code != "":
                sponsor_households = sponsor_details_by_project.get(int(metad.code), [])
                if metad.section.name == "Sponsor":
                    sponsor_houses.extend(sponsor_households)
                if (
                    request.user.is_superuser
                    or int(metad.code) in sponsor_project_detail_ids
                    or metad.authenticate == False
                ):
                    component["child"] = sponsor_households
            else:
                component["child"] = sponsor_houses

        # child_count is set for type C (and equals len(child) unless the
        # geometry was deferred); other types have no deferral, so fall back to
        # the child list itself.
        child_count = component.get("child_count", len(component["child"]))
        if child_count > 0:
            component["count"] = child_count
            lstcomponent.append(component)

    build_started_at = pytime.perf_counter()
    build_started_queries = len(connection.queries)
    lstcomponent = sorted(lstcomponent, key=lambda x: x["section_order"])
    dtcomponent = OrderedDict()
    # Ordering the filter/components/sponsors according to the section they below to.
    for key, comp in groupby(lstcomponent, key=lambda x: x["section"]):
        if key not in dtcomponent:
            dtcomponent[key] = OrderedDict()
        for c in comp:
            dtcomponent[key][c["name"]] = c
    _log_component_timing(
        "component_build",
        build_started_at,
        build_started_queries,
        component_count=len(lstcomponent),
        section_count=len(dtcomponent),
    )

    response_started_at = pytime.perf_counter()
    response_started_queries = len(connection.queries)
    response_body = json.dumps(dtcomponent)
    _log_component_timing(
        "response_serialization",
        response_started_at,
        response_started_queries,
        payload_size=len(response_body),
    )
    _log_component_timing(
        "get_component_total",
        request_started_at,
        request_started_queries,
        slum_id=slum_id,
        response_bytes=len(response_body),
    )
    return HttpResponse(response_body, content_type="application/json")


def format_data(rhs_data):
    new_rhs = {}
    remove_list = [
        "Name_s_of_the_surveyor_s",
        "Date_of_survey",
        "_xform_id_string",
        "meta/instanceID",
        "end",
        "start",
        "Enter_household_number_again",
        "_geolocation",
        "meta/deprecatedID",
        "_uuid",
        "_submitted_by",
        "admin_ward",
        "_status",
        "formhub/uuid",
        "__version__",
        "_submission_time",
        "_id",
        "_notes",
        "_bamboo_dataset_id",
        "_tags",
        "slum_name",
        "_attachments",
        "OD1",
        "C1",
        "C2",
        "C3",
        "Household_number",
        "_validation_status",
    ]

    seq = {
        "group_el9cl08/Number_of_household_members": "Number of household members",
        "group_oi8ts04/Have_you_applied_for_individua": "Have you applied for an individual toilet under SBM?",
        "group_oi8ts04/Current_place_of_defecation": "Current place of defecation",
        "group_el9cl08/Type_of_structure_of_the_house": "Type of structure of the house",
        "group_oi8ts04/What_is_the_toilet_connected_to": "What is the toilet connected to",
        "Household_number": "Household number",
        "group_el9cl08/Type_of_water_connection": "Type of water connection",
        "group_el9cl08/Facility_of_solid_waste_collection": "Facility of solid waste collection",
        "group_el9cl08/Ownership_status_of_the_house": "Ownership status of the house",
        "group_el9cl08/Does_any_household_m_n_skills_given_below": "Does any household member have any of the construction skills given below?",
        "group_el9cl08/Enter_the_10_digit_mobile_number": "Mobile number",
        "group_el9cl08/House_area_in_sq_ft": "House area in sq. ft.",
        "group_og5bx85/Type_of_survey": "Type of survey",
        "group_og5bx85/Full_name_of_the_head_of_the_household": "Full name of the head of the household",
        "group_el9cl08/Do_you_have_any_girl_child_chi": "Do you have any girl child/children under the age of 18?",
        "Type_of_structure_occupancy": "Type of structure of the house",
        "group_oi8ts04/Are_you_interested_in_an_indiv": "Are you interested in an individual toilet?",
    }
    for i in remove_list:
        if i in rhs_data:
            rhs_data.pop(i)
    for k, v in seq.items():
        try:
            new_rhs[v] = rhs_data[k]
        except Exception as e:
            pass
    return new_rhs


def get_kobo_RHS_data(request, slum_id, house_num):
    output = OrderedDict()
    slum = get_object_or_404(Slum, id=slum_id)
    project_details = False

    is_house_part = any(c.isalpha() for c in str(house_num))

    if slum_id not in TOWN_SLUM_IDS:
        output["admin_ward"] = slum.electoral_ward.administrative_ward.name

    if slum_id not in TOWN_SLUM_IDS:
        output["slum_name"] = slum.name
    else:
        output["town_name"] = slum.name

    output["house_no"] = house_num

    if (
        request.user.is_superuser or request.user.groups.filter(name="MLG").exists()
    ) and slum_id in TOWN_SLUM_IDS:
        project_details = True
        output.update(
            get_kobo_RHS_list(
                slum.electoral_ward.administrative_ward.city.id,
                slum,
                slum_id,
                house_num,
            )
        )

    elif request.user.groups.filter(name="sponsor").exists():
        if not is_house_part:
            project_details = SponsorProjectDetails.objects.filter(
                slum=slum,
                sponsor__user=request.user,
                household_code__contains=int(house_num),
            ).exists()
        else:
            project_details = False

    if request.user.groups.filter(name="ulb").exists():
        project_details = False

    if project_details and not is_house_part:
        project_details = SponsorProjectDetails.objects.filter(
            slum=slum, household_code__contains=int(house_num)
        ).exists()

    output["FFReport"] = project_details

    return HttpResponse(json.dumps(output), content_type="application/json")


def get_component_geometry(request, slum_id):
    """Return the map geometry for one or more component layers.

    Companion to `get_component(..., ?geom=panel)`, which omits the geometry of
    large layers so the filter panel can render immediately. The client then
    requests those layers here, in the background or when one is ticked.

    Layers are named with their *display* name, matching the keys the panel was
    built from, so "Town boundary" resolves to the "Slum boundary" metadata for
    the slums in TOWN_SLUM_IDS.

    Query params:
        layers - comma-separated display names. Required.

    Response:
        {"<display name>": [{"housenumber": ..., "shape": {GeoJSON}}, ...], ...}

    Geometry is returned exactly as stored - full coordinate precision, no
    simplification.
    """
    slum = get_object_or_404(Slum.objects.select_related("electoral_ward__administrative_ward"), pk=slum_id)

    requested = [
        name.strip()
        for name in (request.GET.get("layers") or "").split(",")
        if name.strip()
    ]
    if not requested:
        return JsonResponse({"error": "layers is required"}, status=400)

    # Same visibility rules as get_component, so a layer that is hidden there
    # can never be reached through this endpoint.
    if survey_shops(slum):
        metadata_qs = Metadata.objects.filter(visible=True, type="C").exclude(name="Shops")
    else:
        metadata_qs = Metadata.objects.filter(visible=True, type="C").exclude(name="Shop")
    if slum_id in HIDE_POST_SBM_SLUM_IDS:
        metadata_qs = metadata_qs.exclude(
            section__name="Status of sanitation (post SBM)"
        )

    is_town_slum = slum_id in TOWN_SLUM_IDS
    metadata_by_display_name = {}
    for metad in metadata_qs.select_related("section"):
        display_name = metad.name
        if display_name == "Slum boundary" and is_town_slum:
            display_name = "Town boundary"
        metadata_by_display_name[display_name] = metad

    wanted = {
        name: metadata_by_display_name[name]
        for name in requested
        if name in metadata_by_display_name
    }

    payload = {name: [] for name in wanted}
    if wanted:
        components = (
            slum.components.filter(metadata_id__in=[m.id for m in wanted.values()])
            .select_related("metadata")
            .order_by("metadata__order", "housenumber")
        )
        display_name_by_metadata_id = {m.id: name for name, m in wanted.items()}
        for comp in components:
            display_name = display_name_by_metadata_id[comp.metadata_id]
            payload[display_name].append(
                {
                    "housenumber": comp.housenumber,
                    "shape": json.loads(comp.shape.json),
                }
            )

    return JsonResponse(payload)


# @user_passes_test(lambda u: u.is_superuser)
# @access_right
def get_kobo_RIM_data(request, slum_id):
    try:
        slum = Slum.objects.get(pk=slum_id)
    except Slum.DoesNotExist:
        return HttpResponse(
            f"<h1>Slum with ID {slum_id} not found</h1>", content_type="text/html"
        )
    if slum.current_status == "sra":
        return JsonResponse({"status": "sra", "data": None})
    if slum.current_status == "road_widening":
        return JsonResponse({"status": "road_widening", "data": None})
    try:
        output = get_kobo_RIM_detail(
            slum.electoral_ward.administrative_ward.city.id, slum.shelter_slum_code
        )
    except:
        output = {}

    return HttpResponse(json.dumps(output), content_type="application/json")


def get_image(image_name, image_link):
    try:
        return image_name, avni_client().signed_media_url(image_link)
    except Exception:
        return image_name, image_link


def fetch_images_and_update_urls(image_dict):
    with ThreadPoolExecutor() as executor:
        tasks = [executor.submit(get_image, name, link) for name, link in image_dict.items()]
        return {task.result()[0]: task.result()[1] for task in tasks}


def get_avni_image_urls(rim_obj):
    fields_to_modify = [
        "toilet_image_bottomdown1",
        "toilet_image_bottomdown2",
        "water_image_bottomdown1",
        "water_image_bottomdown2",
        "waste_management_image_bottomdown1",
        "waste_management_image_bottomdown2",
        "drainage_image_bottomdown1",
        "drainage_image_bottomdown2",
        "gutter_image_bottomdown1",
        "gutter_image_bottomdown2",
        "roads_image_bottomdown1",
        "road_image_bottomdown2",
        "general_image_bottomdown1",
        "general_image_bottomdown2",
        "general_info_left_image",
        "toilet_info_left_image",
        "waste_management_info_left_image",
        "water_info_left_image",
        "roads_and_access_info_left_image",
        "drainage_info_left_image",
        "gutter_info_left_image",
        "drainage_report_image",
    ]
    image_dict = {}
    for field in fields_to_modify:
        if field in rim_obj:
            old_link = str(rim_obj[field])
            if "https://s3.ap-south-1.amazonaws.com/" in old_link:
                image_dict[field] = old_link
            elif "ShelterPhotos" in old_link:
                prefix = "https://app.shelter-associates.org/media/"
                rim_obj[field] = prefix + old_link
            else:
                continue
    updated_image_dict = fetch_images_and_update_urls(image_dict)
    rim_obj.update(updated_image_dict)
    return rim_obj


def get_kobo_RIM_report_data(request, slum_id, rawa=False):
    try:
        slum = Slum.objects.filter(shelter_slum_code=slum_id)
    except:
        slum = None
    try:
        rim_image = [without_dates(row) for row in Rapid_Slum_Appraisal.objects.filter(slum_name=slum[0]).values()]
    except:
        rim_image = []
    output = {"status": False, "image": False}
    if slum and len(slum) > 0:
        output = get_kobo_RIM_report_detail(
            slum[0].electoral_ward.administrative_ward.city.id,
            slum[0].shelter_slum_code,
        )
        output["status"] = False
        if len(output.keys()) > 1:
            output["status"] = True
        output["admin_ward"] = slum[0].electoral_ward.administrative_ward.name
        output["electoral_ward"] = slum[0].electoral_ward.name
        output["slum_name"] = slum[0].name
        if rim_image and len(rim_image) > 0:
            """Handling the Scenario where Slums Lack Community Toilet Block Availability:
            Removing CTB Information from RIM Additional Info."""
            if (
                "number_of_community_toilet_blo" in output
                and output["number_of_community_toilet_blo"] == 0
            ):
                del_keys = ["toilet_seat_to_persons_ratio", "toilet_cost"]
                for key in del_keys:
                    if key in rim_image[0]:
                        del rim_image[0][key]
            # Check if there are avni images available.
            rim_image_updated = get_avni_image_urls(rim_image[0])
            output.update(rim_image_updated)
            output["image"] = True
    if rawa:
        return output
    return HttpResponse(json.dumps(output), content_type="application/json")


# @user_passes_test(lambda u: u.is_superuser)
def get_kobo_FF_report_data(request, key):
    output = {"status": False}
    cipher = AESCipher()
    slum, user = None, None
    try:
        slum_id, house_num, user_id = cipher.decrypt(key).split("|")
        slum = Slum.objects.filter(shelter_slum_code=slum_id)
        user = User.objects.get(id=user_id)
    except:
        user = None
    if (
        user
        and (user.is_superuser or user.groups.filter(name="sponsor").exists())
        and slum
        and len(slum) > 0
    ):
        filter_data = {"slum": slum[0], "household_code__contains": int(house_num)}
        if user.groups.filter(name="sponsor").exists():
            filter_data["sponsor__user"] = user
        project_details = SponsorProjectDetails.objects.filter(**filter_data)
        output = get_kobo_FF_report_detail(
            slum[0].electoral_ward.administrative_ward.city.id,
            slum[0].shelter_slum_code,
            house_num,
        )
        output["status"] = False
        if len(output.keys()) > 1:
            output["status"] = True
        output["admin_ward"] = slum[0].electoral_ward.administrative_ward.name
        output["slum_name"] = slum[0].name
        output["Household_number"] = house_num

        if len(project_details) > 0:
            output["sponsor_logo"] = (
                project_details[0].sponsor.logo.url
                if project_details[0].sponsor.logo
                else ""
            )
    return HttpResponse(json.dumps(output), content_type="application/json")


# @user_passes_test(lambda u: u.is_superuser)
def get_kobo_drainage_report_data(request, slum_id):
    output = {"status": False, "image": False}
    try:
        slum = Slum.objects.filter(shelter_slum_code=slum_id)
    except:
        slum = None
    if slum and len(slum) > 0:
        output = get_kobo_RIM_report_detail(
            slum[0].electoral_ward.administrative_ward.city.id,
            slum[0].shelter_slum_code,
        )
        output["status"] = False
        if len(output.keys()) > 1:
            output["status"] = True
        output["image"] = False
        drainage_image = [without_dates(row) for row in Rapid_Slum_Appraisal.objects.filter(slum_name=slum[0]).values()]
        if drainage_image and len(drainage_image) > 0:
            output.update(drainage_image[0])
            output["image"] = True
        output["admin_ward"] = slum[0].electoral_ward.administrative_ward.name
        output["electoral_ward"] = slum[0].electoral_ward.name
        output["slum_name"] = slum[0].name
    return HttpResponse(json.dumps(output), content_type="application/json")


@staff_member_required
@permission_required("component.can_upload_KML", raise_exception=True)
def get_recent_slum_uploads(request):
    """JSON: the 10 slums whose KML components were saved most recently.

    Component has no timestamp column, but an upload deletes and recreates a
    slum's rows, so the highest Component.id per slum tracks the latest upload
    without needing a schema change.
    """
    slum_type = ContentType.objects.get_for_model(Slum)
    recent = (
        Component.objects.filter(content_type=slum_type)
        .values("object_id")
        .annotate(last_id=Max("id"))
        .order_by("-last_id")[:RECENT_UPLOAD_COUNT]
    )
    order = [row["object_id"] for row in recent]

    slums = {
        slum.id: slum
        for slum in Slum.objects.filter(
            id__in=order,
            electoral_ward__isnull=False,
            electoral_ward__administrative_ward__isnull=False,
            electoral_ward__administrative_ward__city__in=permitted_cities(
                request.user
            ),
        ).select_related(
            "electoral_ward__administrative_ward__city__name"
        )
    }

    payload = []
    for slum_id in order:
        slum = slums.get(slum_id)
        if slum is None:
            # Outside the user's cities, or missing its ward chain - either way
            # the cascade below could not display it.
            continue
        electoral_ward = slum.electoral_ward
        admin_ward = electoral_ward.administrative_ward
        payload.append(
            {
                "id": slum.id,
                "name": slum.name,
                "active": slum.status,
                "ew_id": electoral_ward.id,
                "ew": electoral_ward.name,
                "aw_id": admin_ward.id,
                "aw": admin_ward.name,
                "city_id": admin_ward.city.id,
                "city": admin_ward.city.name.city_name,
            }
        )
    return JsonResponse({"slums": payload})


def get_component_list(request):
    """Get unique component types for a given object_id (slum), each with
    its metric — a manually-entered ComponentMetric value if one exists,
    else auto-calculated from geometry (see compute_auto_metric) — when
    that component type's Metadata.show_metric is enabled.
    """
    object_id = request.GET.get("object_id")
    metadata_ids = (
        Component.objects.filter(object_id=object_id)
        .values_list("metadata_id", flat=True)
        .distinct()
    )
    metadata_list = Metadata.objects.filter(id__in=metadata_ids).order_by("name")

    slum = Slum.objects.filter(pk=object_id).first()
    manual_metrics = {}
    line_metadata_names = []
    if slum:
        manual_metrics = {
            m.metadata_id: m
            for m in ComponentMetric.objects.filter(
                slum=slum, metadata_id__in=metadata_ids
            )
        }
        line_metadata_names = _get_line_only_metadata_names(slum)

    # This address has no login check: dates and user names are for staff only.
    dates = layer_dates(slum, metadata_list) if slum and request.user.is_staff else {}

    data = []
    for i, metadata in enumerate(metadata_list):
        row = {"id": i + 1, "name": metadata.name}
        if metadata.id in dates:
            row["dates"] = dates[metadata.id]
        if metadata.show_metric:
            manual = manual_metrics.get(metadata.id)
            if manual:
                row["metric"] = {
                    "source": "manual",
                    "value": str(manual.value),
                    "unit": manual.unit,
                }
            elif slum:
                value, unit = compute_auto_metric(slum, metadata, line_metadata_names)
                row["metric"] = {
                    "source": "auto",
                    "value": round(value, 1) if unit == "m" else value,
                    "unit": unit,
                }
        data.append(row)
    return JsonResponse(data, safe=False)


@login_required(login_url="/accounts/login/")
@permission_required("component.can_upload_KML", raise_exception=True)
def delete_component(request):

    if request.method != "POST":  # or "DELETE"
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    object_id = request.POST.get("object_id")
    comp_name = request.POST.get("comp_name")
    reason = (request.POST.get("reason") or "").strip()

    if not object_id or not comp_name:
        return JsonResponse(
            {"success": False, "message": "Missing object_id or comp_name"},
            status=400,
        )
    if not reason:
        return JsonResponse(
            {"success": False, "message": "A reason is required to delete a component"},
            status=400,
        )

    try:
        comp = Component.objects.filter(object_id=object_id, metadata__name=comp_name)
        deleted_count = comp.count()
        if deleted_count == 0:
            return JsonResponse(
                {"success": False, "message": "Component not found"}, status=404
            )

        slum = Slum.objects.filter(pk=object_id).first()
        # The record and the delete stand or fall together: no delete without its entry in the 9 AM email.
        with transaction.atomic():
            component_changes.record(
                ComponentChange.DELETE,
                request.user,
                slum=slum,
                component_name=comp_name,
                reason=reason,
                details={"deleted_count": deleted_count, "object_id": object_id},
            )
            comp.delete()
        return JsonResponse(
            {
                "success": True,
                "message": f'Component "{comp_name}" deleted successfully',
            }
        )
    except Exception:
        logger.exception("delete_component failed")
        return JsonResponse({"success": False, "message": "The component could not be deleted. Please try again."}, status=500)


@login_required(login_url="/accounts/login/")
@permission_required("component.can_upload_KML", raise_exception=True)
def set_component_metric(request):
    """Create/update the manual metric (length, count, etc.) for one
    component type within one slum. Mirrors delete_component: a reason is
    required, and the change is recorded for the 9 AM email with the save.
    """
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    object_id = request.POST.get("object_id")
    comp_name = request.POST.get("comp_name")
    value = request.POST.get("value")
    unit = request.POST.get("unit")
    unit_label = (request.POST.get("unit_label") or "").strip()
    reason = (request.POST.get("reason") or "").strip()

    if not object_id or not comp_name or value is None or not unit:
        return JsonResponse(
            {"success": False, "message": "Missing object_id, comp_name, value or unit"},
            status=400,
        )
    if not reason:
        return JsonResponse(
            {"success": False, "message": "A reason is required to set a metric"},
            status=400,
        )

    try:
        value = float(value)
    except ValueError:
        return JsonResponse(
            {"success": False, "message": "Value must be a number"}, status=400
        )
    if not math.isfinite(value) or not 0 <= value < 10 ** 10:
        return JsonResponse(
            {"success": False, "message": "Value must be zero or more"}, status=400
        )

    slum = Slum.objects.filter(pk=object_id).first()
    if not slum:
        return JsonResponse({"success": False, "message": "Slum not found"}, status=404)

    metadata = Metadata.objects.filter(type="C", name=comp_name).first()
    if not metadata:
        return JsonResponse(
            {"success": False, "message": "Component type not found"}, status=404
        )

    try:
        existing = ComponentMetric.objects.filter(slum=slum, metadata=metadata).first()
        # The record and the save stand or fall together: no change without its entry in the 9 AM email.
        with transaction.atomic():
            component_changes.record(
                ComponentChange.METRIC,
                request.user,
                slum=slum,
                component_name=comp_name,
                reason=reason,
                details={
                    "value": str(value),
                    "unit": unit,
                    "unit_label": unit_label,
                    "old_value": str(existing.value) if existing else None,
                    "old_unit": existing.unit if existing else None,
                    "old_unit_label": existing.unit_label if existing else None,
                },
            )
            ComponentMetric.objects.update_or_create(
                slum=slum,
                metadata=metadata,
                defaults={
                    "value": value,
                    "unit": unit,
                    "unit_label": unit_label,
                    "updated_by": request.user,
                },
            )
        return JsonResponse(
            {
                "success": True,
                "message": f'Metric for "{comp_name}" saved successfully',
                "metric": {"source": "manual", "value": str(value), "unit": unit},
            }
        )
    except Exception:
        logger.exception("set_component_metric failed")
        return JsonResponse({"success": False, "message": "The metric could not be saved. Please try again."}, status=500)


# ================== New API for Sponsor Toilet Household Month End Dates ==================
def extract_household_codes(qs):
    all_codes = set()

    for codes in qs:
        if not codes:
            continue

        try:
            if isinstance(codes, list):
                all_codes.update(str(c) for c in codes)
            else:
                all_codes.update(str(c) for c in json.loads(codes))
        except Exception:
            continue

    return all_codes


def get_toilets_queryset(slum_id, household_codes=None):
    """Completed toilets in a slum, optionally limited to some households.

    A completion date later than today is a data-entry error or a planned
    date, not a built toilet, so it is left out.
    """
    from django.utils import timezone

    filters = {
        "completion_date__isnull": False,
        "completion_date__lte": timezone.localdate(),
        "slum_id": slum_id,
    }

    if household_codes:
        filters["household_number__in"] = household_codes

    return ToiletConstruction.objects.filter(**filters)


def get_household_month_end_dates(request):
    slum_id = request.GET.get("slum_id")

    if not slum_id:
        return JsonResponse({"error": "slum_id is required"}, status=400)
    try:
        slum_id = int(slum_id)
    except (TypeError, ValueError):
        return JsonResponse({"error": "slum_id must be a number"}, status=400)

    user = request.user

    # ------------------------------------------------------------
    # CASE 1: Admin / Staff
    # ------------------------------------------------------------
    if user.is_superuser or user.is_staff:

        household_qs = SponsorProjectDetails.objects.filter(
            slum_id=slum_id
        ).values_list("household_code", flat=True)

        household_codes = extract_household_codes(household_qs)

        if not household_codes:
            return JsonResponse(
                {"error": "No sponsor-linked households found for this slum"},
                status=404,
            )

        toilets = get_toilets_queryset(slum_id, household_codes)

        return build_response(toilets, scope="superuser", slum_id=slum_id)

    # ------------------------------------------------------------
    # CASE 2: Sponsor user
    # ------------------------------------------------------------
    elif user.groups.filter(name="sponsor").exists():

        sponsor_name = request.GET.get("sponsor_name")

        sponsor_qs = user.sponsor_set.all()
        if sponsor_name:
            sponsor_qs = sponsor_qs.filter(organization_name=sponsor_name)

        sponsor_ids = sponsor_qs.values_list("id", flat=True)

        if not sponsor_ids:
            return JsonResponse({"error": "No sponsor linked to this user"}, status=403)

        sponsor_project_ids = SponsorProject.objects.filter(
            sponsor_id__in=sponsor_ids
        ).values_list("id", flat=True)

        household_qs = SponsorProjectDetails.objects.filter(
            sponsor_project_id__in=sponsor_project_ids, slum_id=slum_id
        ).values_list("household_code", flat=True)

        household_codes = extract_household_codes(household_qs)

        if not household_codes:
            return JsonResponse(
                {"error": "No households found for this sponsor in the given slum"},
                status=404,
            )

        toilets = get_toilets_queryset(slum_id, household_codes)

        return build_response(toilets, scope="sponsor", slum_id=slum_id, user=user)

    # ------------------------------------------------------------
    # CASE 3: Public / Others
    # ------------------------------------------------------------
    else:
        toilets = get_toilets_queryset(slum_id)

        return build_response(toilets, scope="all", slum_id=slum_id)


def build_response(toilets, scope, slum_id, user=None):
    """Toilets completed per month, for the impact-over-time slider.

    Each household is counted once, at its earliest completion date, so a
    duplicate ToiletConstruction row cannot count a house twice.

    Response (fields marked + were added; the rest are unchanged):
      slum_id, scope, grand_total,
      + as_of                  server date "YYYY-MM-DD"
      + first_completion_date  "YYYY-MM-DD" or null
      + last_completion_date   "YYYY-MM-DD" or null
      monthly_data: [{
          month            "Mar 2024"
          month_end_date   "2024-03-31"
          house_numbers    sorted list
          total
        + completion_dates {house_number: "YYYY-MM-DD"}
      }]
      sponsors             (sponsor scope only)
      + message, + data    (only when there is nothing to show; kept for
                            callers of the old empty response)
    """
    from django.utils import timezone

    earliest = {}
    for house, comp_date in toilets.values_list("household_number", "completion_date"):
        key = str(house).strip()
        if not key or comp_date is None:
            continue
        if key not in earliest or comp_date < earliest[key]:
            earliest[key] = comp_date

    grouped = {}
    for house, comp_date in earliest.items():
        last_day = monthrange(comp_date.year, comp_date.month)[1]
        month_end = date(comp_date.year, comp_date.month, last_day)
        month_end_str = month_end.strftime("%Y-%m-%d")

        if month_end_str not in grouped:
            grouped[month_end_str] = {
                "month": month_end.strftime("%b %Y"),
                "completion_dates": {},
            }
        grouped[month_end_str]["completion_dates"][house] = comp_date.strftime("%Y-%m-%d")

    monthly_data = []
    for month_end_str in sorted(grouped):
        item = grouped[month_end_str]
        houses = sorted(item["completion_dates"])
        monthly_data.append(
            {
                "month": item["month"],
                "month_end_date": month_end_str,
                "house_numbers": houses,
                "total": len(houses),
                "completion_dates": {h: item["completion_dates"][h] for h in houses},
            }
        )

    dates = sorted(earliest.values())
    response = {
        "slum_id": slum_id,
        "scope": scope,
        "as_of": timezone.localdate().strftime("%Y-%m-%d"),
        "grand_total": len(earliest),
        "first_completion_date": dates[0].strftime("%Y-%m-%d") if dates else None,
        "last_completion_date": dates[-1].strftime("%Y-%m-%d") if dates else None,
        "monthly_data": monthly_data,
    }

    if not monthly_data:
        response["message"] = "No toilets found in this slum"
        response["data"] = []

    if user and scope == "sponsor":
        response["sponsors"] = list(
            user.sponsor_set.all().values_list("organization_name", flat=True)
        )

    return JsonResponse(response)


def _base_household_number(value):
    return str(value).split(".")[0].strip()


def _flatten_export_data(value, prefix=""):
    flattened = {}

    if isinstance(value, dict):
        for key, item in value.items():
            safe_key = str(key).replace("/", "_").replace(" ", "_")
            next_prefix = "{}{}".format(prefix, safe_key) if prefix else safe_key
            flattened.update(_flatten_export_data(item, next_prefix))
    elif isinstance(value, list):
        flattened[prefix] = json.dumps(value, ensure_ascii=False)
    elif value is None:
        flattened[prefix] = ""
    else:
        flattened[prefix] = str(value)

    return flattened


def _shape_safe_properties(data):
    properties = {}

    for key, value in data.items():
        safe_key = (
            slugify(str(key).replace("/", "_")).replace("-", "_").upper()[:10]
            or "FIELD"
        )
        original_key = safe_key
        index = 1
        while safe_key in properties:
            suffix = str(index)
            safe_key = (original_key[: max(1, 10 - len(suffix))] + suffix)[:10]
            index += 1

        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        if value is None:
            value = ""

        properties[safe_key] = str(value)[:254]

    return properties


def _safe_file_name(value):
    return slugify(str(value)) or "layer"


def _kml_coordinates(coords):
    return " ".join("{},{},0".format(coord[0], coord[1]) for coord in coords)


def _hex_to_kml_color(hex_color, alpha="ff"):
    if not hex_color:
        hex_color = "#ffffff"

    color = str(hex_color).strip().lstrip("#")
    if len(color) == 3:
        color = "".join(ch * 2 for ch in color)
    if len(color) != 6:
        color = "ffffff"

    return "{}{}{}{}".format(alpha, color[4:6], color[2:4], color[0:2])


def _kml_style(style_data):
    if not style_data:
        return ""

    line_color = _hex_to_kml_color(style_data.get("linecolor"), "ff")
    fill_alpha = "aa" if style_data.get("fillflag", True) else "00"
    fill_color = _hex_to_kml_color(style_data.get("polycolor"), fill_alpha)
    line_width = str(style_data.get("linewidth") or 1)

    return (
        "<Style>"
        "<LineStyle><color>{line_color}</color><width>{line_width}</width></LineStyle>"
        "<PolyStyle><color>{fill_color}</color><fill>{fill}</fill><outline>1</outline></PolyStyle>"
        "</Style>"
    ).format(
        line_color=line_color,
        line_width=escape(line_width),
        fill_color=fill_color,
        fill="1" if style_data.get("fillflag", True) else "0",
    )


def _normalize_hex_color(hex_color, fallback="#ffffff"):
    color = str(hex_color or fallback).strip()
    if not color.startswith("#"):
        color = "#" + color.lstrip("#")

    raw = color.lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return fallback

    return "#" + raw.lower()


def _csv_escape(value):
    return '"{}"'.format(str(value if value is not None else "").replace('"', '""'))


def _geometry_family(geometry_type):
    if geometry_type in ["Point", "MultiPoint"]:
        return "point"
    if geometry_type in ["LineString", "MultiLineString"]:
        return "line"
    return "polygon"


def _build_filter_summary_csv_rows(export_rows):
    section_columns = sorted(
        {
            row.get("section_name", "")
            for row in export_rows
            if row.get("household_number") and row.get("section_name")
        }
    )

    rows_by_household = OrderedDict()
    for row in export_rows:
        household_number = row.get("household_number")
        if not household_number:
            continue

        section_name = row.get("section_name", "")
        metadata_name = row.get("layer_name", "")
        data = row.get("extended_data", {})

        if household_number not in rows_by_household:
            rows_by_household[household_number] = {
                "household_number": household_number,
                "slum_name": data.get("slum_name", ""),
                "city_name": data.get("city_name", ""),
            }
            for column in section_columns:
                rows_by_household[household_number][column] = []

        if section_name and metadata_name:
            rows_by_household[household_number][section_name].append(metadata_name)

    final_rows = []
    for _, row in rows_by_household.items():
        final_row = {
            "household_number": row["household_number"],
            "slum_name": row["slum_name"],
            "city_name": row["city_name"],
        }
        for column in section_columns:
            values = row[column]
            final_row[column] = (
                ", ".join(sorted(set(values), key=lambda x: x.lower()))
                if values
                else ""
            )
        final_rows.append(final_row)

    return final_rows


def _geometry_to_kml(shape):
    geometry = json.loads(shape.geojson)
    geometry_type = geometry.get("type")
    coordinates = geometry.get("coordinates", [])

    if geometry_type == "Point":
        return "<Point><coordinates>{}</coordinates></Point>".format(
            _kml_coordinates([coordinates])
        )

    if geometry_type == "LineString":
        return "<LineString><coordinates>{}</coordinates></LineString>".format(
            _kml_coordinates(coordinates)
        )

    if geometry_type == "Polygon":
        boundaries = []
        for ring in coordinates:
            boundaries.append(
                "<LinearRing><coordinates>{}</coordinates></LinearRing>".format(
                    _kml_coordinates(ring)
                )
            )

        outer = (
            "<outerBoundaryIs>{}</outerBoundaryIs>".format(boundaries[0])
            if boundaries
            else ""
        )
        inner = "".join(
            "<innerBoundaryIs>{}</innerBoundaryIs>".format(ring)
            for ring in boundaries[1:]
        )
        return "<Polygon>{}{}</Polygon>".format(outer, inner)

    if geometry_type == "MultiPolygon":
        polygons = []
        for polygon in coordinates:
            boundaries = []
            for ring in polygon:
                boundaries.append(
                    "<LinearRing><coordinates>{}</coordinates></LinearRing>".format(
                        _kml_coordinates(ring)
                    )
                )
            outer = (
                "<outerBoundaryIs>{}</outerBoundaryIs>".format(boundaries[0])
                if boundaries
                else ""
            )
            inner = "".join(
                "<innerBoundaryIs>{}</innerBoundaryIs>".format(ring)
                for ring in boundaries[1:]
            )
            polygons.append("<Polygon>{}{}</Polygon>".format(outer, inner))
        return "<MultiGeometry>{}</MultiGeometry>".format("".join(polygons))

    if geometry_type == "MultiLineString":
        lines = []
        for line in coordinates:
            lines.append(
                "<LineString><coordinates>{}</coordinates></LineString>".format(
                    _kml_coordinates(line)
                )
            )
        return "<MultiGeometry>{}</MultiGeometry>".format("".join(lines))

    if geometry_type == "MultiPoint":
        points = []
        for point in coordinates:
            points.append(
                "<Point><coordinates>{}</coordinates></Point>".format(
                    _kml_coordinates([point])
                )
            )
        return "<MultiGeometry>{}</MultiGeometry>".format("".join(points))

    return ""


def _extended_data_kml(data):
    data_rows = []

    for key, value in data.items():
        if value in [None, ""]:
            continue
        data_rows.append(
            '<Data name="{key}"><value>{value}</value></Data>'.format(
                key=escape(str(key)), value=escape(str(value))
            )
        )

    if not data_rows:
        return ""

    return "<ExtendedData>{}</ExtendedData>".format("".join(data_rows))


def _build_export_rows(
    structure_components, slum, selected_filters, style_map, fallback_style
):
    household_numbers = sorted(
        {
            _base_household_number(component.housenumber)
            for component in structure_components
        }
    )
    household_map = {
        household.household_number: household
        for household in HouseholdData.objects.filter(
            slum=slum, household_number__in=household_numbers
        )
    }

    export_rows = []
    for component in structure_components:
        base_household = _base_household_number(component.housenumber)
        household = household_map.get(base_household)
        extended_data = {
            "structure_number": component.housenumber,
            "household_number": base_household,
            "slum_name": slum.name,
            "city_name": slum.electoral_ward.administrative_ward.city.name.city_name,
            "administrative_ward": slum.electoral_ward.administrative_ward.name,
            "electoral_ward": slum.electoral_ward.name,
            "selected_filters": ", ".join(selected_filters),
            "has_household_data": "Yes" if household else "No",
        }

        if household:
            extended_data["submission_date"] = household.submission_date
            extended_data["created_date"] = household.created_date
            extended_data.update(_flatten_export_data(household.rhs_data or {}, "rhs_"))
            extended_data.update(_flatten_export_data(household.ff_data or {}, "ff_"))

        style_data = style_map.get(base_household) or fallback_style or {}
        export_rows.append(
            {
                "component": component,
                "household_number": base_household,
                "extended_data": extended_data,
                "style": style_data,
            }
        )

    return export_rows


def _build_export_rows_from_layers(layers, slum, selected_filters):
    household_numbers = sorted(
        {
            _base_household_number(
                feature.get("household_number") or feature.get("structure_number")
            )
            for layer in layers
            for feature in (layer.get("features") or [])
            if feature.get("household_number") or feature.get("structure_number")
        }
    )
    household_map = {
        household.household_number: household
        for household in HouseholdData.objects.filter(
            slum=slum, household_number__in=household_numbers
        )
    }

    export_rows = []
    for layer in layers:
        metadata_name = layer.get("metadata_name") or "Layer"
        section_name = layer.get("section_name") or ""
        metadata_type = layer.get("metadata_type") or ""
        style_data = layer.get("style") or {}

        for feature in layer.get("features") or []:
            geometry = feature.get("geometry")
            if not geometry:
                continue

            structure_number = str(
                feature.get("structure_number")
                or feature.get("household_number")
                or metadata_name
            )
            household_number = _base_household_number(
                feature.get("household_number") or structure_number
            )
            household = household_map.get(household_number)

            extended_data = {
                "metadata_name": metadata_name,
                "section_name": section_name,
                "metadata_type": metadata_type,
                "structure_number": structure_number,
                "household_number": household_number,
                "slum_name": slum.name,
                "city_name": slum.electoral_ward.administrative_ward.city.name.city_name,
                "administrative_ward": slum.electoral_ward.administrative_ward.name,
                "electoral_ward": slum.electoral_ward.name,
                "selected_filters": ", ".join(selected_filters),
                "has_household_data": "Yes" if household else "No",
            }

            if household:
                extended_data["submission_date"] = household.submission_date
                extended_data["created_date"] = household.created_date
                extended_data.update(
                    _flatten_export_data(household.rhs_data or {}, "rhs_")
                )
                extended_data.update(
                    _flatten_export_data(household.ff_data or {}, "ff_")
                )

            export_rows.append(
                {
                    "component": None,
                    "geometry": geometry,
                    "layer_name": metadata_name,
                    "section_name": section_name,
                    "household_number": household_number,
                    "extended_data": extended_data,
                    "style": style_data,
                }
            )

    return export_rows


def _build_component_data_from_db(slum, slum_id, export_selection, selected_sections):
    selected_sections = {
        str(section_name).strip()
        for section_name in (selected_sections or [])
        if str(section_name).strip()
    }
    selected_names = {
        (item.get("metadata_name") or item.get("item_name") or "").strip()
        for item in (export_selection or [])
        if (item.get("metadata_name") or item.get("item_name") or "").strip()
    }
    query_names = set(selected_names)

    if slum_id in TOWN_SLUM_IDS and "Town boundary" in query_names:
        query_names.add("Slum boundary")

    if not selected_sections and not selected_names:
        return OrderedDict()

    metadata_qs = Metadata.objects.filter(visible=True)
    if survey_shops(slum):
        metadata_qs = metadata_qs.exclude(name="Shops")
    else:
        metadata_qs = metadata_qs.exclude(name="Shop")

    metadata_qs = (
        metadata_qs.filter(
            Q(section__name__in=selected_sections) | Q(name__in=query_names)
        )
        .select_related("section")
        .order_by("section__order", "order")
    )

    components = (
        slum.components.filter(metadata__in=metadata_qs)
        .select_related("metadata", "metadata__section")
        .order_by("metadata__section__order", "metadata__order", "housenumber")
    )

    component_data = OrderedDict()
    for component in components:
        metadata = component.metadata
        section_name = metadata.section.name
        item_name = (
            "Town boundary"
            if metadata.name == "Slum boundary" and slum_id in TOWN_SLUM_IDS
            else metadata.name
        )

        section_bucket = component_data.setdefault(section_name, OrderedDict())
        item = section_bucket.get(item_name)
        if item is None:
            item = {
                "name": item_name,
                "level": metadata.level,
                "section": section_name,
                "section_order": metadata.section.order,
                "type": metadata.type,
                "order": metadata.order,
                "blob": metadata.blob,
                "icon": str(metadata.icon.url) if metadata.icon else "",
                "child": [],
            }
            section_bucket[item_name] = item

        item["child"].append(
            {
                "housenumber": component.housenumber,
                "shape": json.loads(component.shape.json),
            }
        )

    return component_data


def _log_export_timing(stage, started_at, **details):
    elapsed_ms = (pytime.perf_counter() - started_at) * 1000.0
    extra = ""
    if details:
        extra = " | " + ", ".join(
            "{}={}".format(key, value) for key, value in details.items()
        )
    message = "GIS export timing [{}]: {:.1f} ms{}".format(stage, elapsed_ms, extra)
    logger.info(message)


def _export_style_for_item(item_data, item_name):
    return {
        "name": item_name,
        "polycolor": ((item_data.get("blob") or {}).get("polycolor")) or "#FFA3A3",
        "linecolor": ((item_data.get("blob") or {}).get("linecolor")) or "#ff0000",
        "linewidth": ((item_data.get("blob") or {}).get("linewidth")) or 1,
        "fillflag": not (((item_data.get("blob") or {}).get("fillflag")) is False),
    }


def _save_export_response_to_media(response, slum, export_format):
    export_id = uuid.uuid4().hex
    export_dir = os.path.join(settings.MEDIA_ROOT, "gis_exports", export_id)
    os.makedirs(export_dir, exist_ok=True)

    file_ext = "zip"
    file_name = "{}-export.{}".format(slugify(slum.name) or "slum", file_ext)
    file_path = os.path.join(export_dir, file_name)
    with open(file_path, "wb") as export_file:
        export_file.write(response.content)

    relative_path = os.path.relpath(file_path, settings.MEDIA_ROOT).replace(os.sep, "/")
    return {
        "export_id": export_id,
        "file_path": file_path,
        "relative_path": relative_path,
        "download_url": None,
        "filename": file_name,
        "size": len(response.content),
        "export_format": export_format,
    }


def _send_gis_export_email(email, slum, export_meta, base_url):
    download_url = "{}/component/gis-export-download/{}/".format(
        base_url.rstrip("/"), export_meta["export_id"]
    )
    export_meta["download_url"] = download_url
    context = {
        "slum_name": slum.name,
        "export_format": export_meta["export_format"].upper(),
        "download_url": download_url,
        "filename": export_meta["filename"],
        "expiry_note": "This link will remain available until it is removed by our cleanup job. If it no longer works, please request the export again.",
    }
    logger.info(
        "GIS export email preparing: slum_id=%s email=%s export_format=%s export_id=%s download_url=%s",
        slum.pk,
        email,
        export_meta["export_format"],
        export_meta["export_id"],
        download_url,
    )
    send_email(
        [email],
        "Your Shelter GIS export is ready",
        "helpers/gis_export_ready_email.html",
        context,
        "Your GIS export is ready: {}".format(download_url),
    )


@require_GET
@login_required(login_url="/accounts/login/")
def gis_export_download(request, export_id):
    """Emailed GIS export link: needs a login that may request GIS exports."""
    if not (request.user.username == "GIS" or request.user.is_superuser):
        return JsonResponse({"error": "You do not have permission to download GIS exports."}, status=403)
    export_dir = os.path.join(settings.MEDIA_ROOT, "gis_exports", export_id)
    if not os.path.isdir(export_dir):
        return JsonResponse({"error": "Export not found or expired."}, status=404)

    files = [
        os.path.join(export_dir, file_name)
        for file_name in os.listdir(export_dir)
        if os.path.isfile(os.path.join(export_dir, file_name))
    ]
    if not files:
        return JsonResponse({"error": "Export not found or expired."}, status=404)

    file_path = files[0]

    with open(file_path, "rb") as export_file:
        response = HttpResponse(export_file.read(), content_type="application/zip")
        response["Content-Disposition"] = 'attachment; filename="{}"'.format(
            os.path.basename(file_path)
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response


def _create_gis_export_tracker(request, slum_id, email, export_format):
    """Record a GIS export in the unified helpers.ExportRequest register.

    Tracking only -- the threading model here is unchanged. Never allowed to
    break a working export, so failures are logged and it proceeds untracked.
    """
    try:
        from helpers.models import ExportRequest
        from master.models import Slum as _Slum

        slum = _Slum.objects.filter(pk=slum_id).first()
        tracker = ExportRequest.objects.create(
            export_type="gis",
            status="queued",
            requested_by=(
                request.user if getattr(request.user, "is_authenticated", False)
                else None
            ),
            email=email or "",
            scope="GIS export: {} ({})".format(
                slum.name if slum else slum_id, export_format
            )[:500],
            slum=slum,
            params={"slum_id": slum_id, "export_format": export_format},
        )
        return tracker.pk
    except Exception:
        logger.exception("Could not create GIS export tracker")
        return None


def _finish_gis_export_tracker(export_request_id, status, file_path=None,
                               bytes_total=0, error=None):
    if not export_request_id:
        return
    try:
        from helpers.models import ExportRequest
        from django.utils import timezone as _timezone

        ExportRequest.objects.filter(pk=export_request_id).update(
            status=status,
            file_path=file_path,
            bytes_total=bytes_total or 0,
            error=error,
            finished_on=_timezone.now(),
        )
    except Exception:
        logger.exception("Could not finish GIS export tracker %s", export_request_id)


def _run_large_gis_export_job(
    user_id, slum_id, email, export_format, include_csv, base_url,
    export_request_id=None
):
    close_old_connections()
    if export_request_id:
        try:
            from helpers.models import ExportRequest
            from django.utils import timezone as _tz

            ExportRequest.objects.filter(pk=export_request_id).update(
                status="running", started_on=_tz.now()
            )
        except Exception:
            logger.exception("Could not mark GIS export %s running", export_request_id)
    try:
        logger.info(
            "GIS export worker started: slum_id=%s email=%s export_format=%s include_csv=%s",
            slum_id,
            email,
            export_format,
            include_csv,
        )
        user = User.objects.get(pk=user_id)
        logger.info(
            "GIS export worker loaded user: slum_id=%s user_id=%s email=%s export_format=%s",
            slum_id,
            user_id,
            email,
            export_format,
        )
        request_stub = SimpleNamespace(user=user)
        slum = Slum.objects.get(pk=slum_id)
        logger.info(
            "GIS export worker loaded slum: slum_id=%s email=%s export_format=%s",
            slum_id,
            email,
            export_format,
        )

        logger.info(
            "GIS export worker loading component data: slum_id=%s email=%s export_format=%s",
            slum_id,
            email,
            export_format,
        )
        component_response = get_component(request_stub, str(slum_id))
        component_data = json.loads(component_response.content.decode("utf-8"))
        logger.info(
            "GIS export worker component data loaded: slum_id=%s email=%s export_format=%s sections=%s",
            slum_id,
            email,
            export_format,
            len(component_data),
        )

        selected_sections = list(component_data.keys())
        export_selection = []
        for section_name, section_items in (component_data or {}).items():
            for item_name, item_data in (section_items or {}).items():
                if not item_data:
                    continue
                export_selection.append(
                    {
                        "metadata_name": item_name,
                        "section_name": section_name,
                        "metadata_type": item_data.get("type") or "",
                        "style": _export_style_for_item(item_data, item_name),
                    }
                )

        logger.info(
            "GIS export worker building export rows: slum_id=%s email=%s export_format=%s sections=%s selection=%s",
            slum_id,
            email,
            export_format,
            len(selected_sections),
            len(export_selection),
        )
        export_rows = _build_export_rows_from_component_selection(
            component_data=component_data,
            slum=slum,
            selected_filters=[],
            selected_sections=selected_sections,
            export_selection=export_selection,
        )
        logger.info(
            "GIS export worker export rows ready: slum_id=%s email=%s export_format=%s rows=%s",
            slum_id,
            email,
            export_format,
            len(export_rows),
        )

        logger.info(
            "GIS export worker building response: slum_id=%s email=%s export_format=%s",
            slum_id,
            email,
            export_format,
        )
        if export_format == "shp":
            response = _build_shapefile_response(
                export_rows, slum, [], include_csv=include_csv
            )
        else:
            response = _build_kml_zip_response(
                export_rows, slum, [], include_csv=include_csv
            )
        logger.info(
            "GIS export worker response built: slum_id=%s email=%s export_format=%s bytes=%s",
            slum_id,
            email,
            export_format,
            len(response.content),
        )

        logger.info(
            "GIS export worker saving response: slum_id=%s email=%s export_format=%s",
            slum_id,
            email,
            export_format,
        )
        export_meta = _save_export_response_to_media(response, slum, export_format)
        logger.info(
            "GIS export file saved: slum_id=%s email=%s path=%s size=%s",
            slum_id,
            email,
            export_meta["relative_path"],
            export_meta["size"],
        )
        logger.info(
            "GIS export worker sending email: slum_id=%s email=%s export_format=%s",
            slum_id,
            email,
            export_format,
        )
        _send_gis_export_email(email, slum, export_meta, base_url)
        logger.info(
            "GIS export email sent: slum_id=%s email=%s file=%s",
            slum_id,
            email,
            export_meta["relative_path"],
        )
        _finish_gis_export_tracker(
            export_request_id,
            status="done",
            file_path=export_meta["file_path"],
            bytes_total=export_meta["size"],
        )
    except Exception as exc:
        logger.exception(
            "GIS export email job failed: slum_id=%s email=%s", slum_id, email
        )
        _finish_gis_export_tracker(
            export_request_id, status="failed", error=str(exc)
        )
    finally:
        close_old_connections()


def _build_export_rows_from_component_selection(
    component_data, slum, selected_filters, selected_sections, export_selection
):
    selected_sections = set(selected_sections or [])
    selected_names = {
        (item.get("metadata_name") or item.get("item_name") or "").strip(): item
        for item in (export_selection or [])
        if (item.get("metadata_name") or item.get("item_name") or "").strip()
    }

    if not selected_sections and not selected_names:
        return []

    houses_map = {}
    for _, section_items in (component_data or {}).items():
        for item_name, item_data in (section_items or {}).items():
            if not item_data or item_data.get("type") != "C":
                continue
            for child in item_data.get("child") or []:
                if (
                    child.get("housenumber") is not None
                    and child.get("shape") is not None
                ):
                    key = str(child["housenumber"]).split(".")[0].strip()
                    if key and key not in houses_map:
                        houses_map[key] = child["shape"]

    household_numbers = set()
    selected_layers = []

    for section_name, section_items in (component_data or {}).items():
        section_selected = section_name in selected_sections
        for item_name, item_data in (section_items or {}).items():
            selection_info = selected_names.get(item_name)
            if not section_selected and not selection_info:
                continue
            if not item_data:
                continue

            style_data = (selection_info or {}).get("style") or {
                "name": item_name,
                "polycolor": ((item_data.get("blob") or {}).get("polycolor"))
                or "#FFA3A3",
                "linecolor": ((item_data.get("blob") or {}).get("linecolor"))
                or "#ff0000",
                "linewidth": ((item_data.get("blob") or {}).get("linewidth")) or 1,
                "fillflag": not (
                    ((item_data.get("blob") or {}).get("fillflag")) is False
                ),
            }

            features = []
            if item_data.get("type") == "C":
                for child in item_data.get("child") or []:
                    shape = child.get("shape")
                    if not shape:
                        continue
                    structure_number = str(child.get("housenumber") or item_name)
                    household_number = _base_household_number(structure_number)
                    features.append(
                        {
                            "structure_number": structure_number,
                            "household_number": household_number,
                            "geometry": shape,
                        }
                    )
                    if household_number:
                        household_numbers.add(household_number)
            else:
                for house_no in item_data.get("child") or []:
                    household_number = _base_household_number(house_no)
                    shape = houses_map.get(household_number)
                    if not shape:
                        continue
                    features.append(
                        {
                            "structure_number": household_number,
                            "household_number": household_number,
                            "geometry": shape,
                        }
                    )
                    if household_number:
                        household_numbers.add(household_number)

            if features:
                selected_layers.append(
                    {
                        "metadata_name": item_name,
                        "section_name": section_name,
                        "metadata_type": item_data.get("type") or "",
                        "style": style_data,
                        "features": features,
                    }
                )

    household_map = {
        household.household_number: household
        for household in HouseholdData.objects.filter(
            slum=slum, household_number__in=sorted(household_numbers)
        )
    }

    export_rows = []
    for layer in selected_layers:
        metadata_name = layer["metadata_name"]
        section_name = layer["section_name"]
        metadata_type = layer["metadata_type"]
        style_data = layer["style"]

        for feature in layer["features"]:
            geometry = feature.get("geometry")
            if not geometry:
                continue

            structure_number = str(feature.get("structure_number") or metadata_name)
            household_number = _base_household_number(
                feature.get("household_number") or structure_number
            )
            household = household_map.get(household_number)

            extended_data = {
                "metadata_name": metadata_name,
                "section_name": section_name,
                "metadata_type": metadata_type,
                "structure_number": structure_number,
                "household_number": household_number,
                "slum_name": slum.name,
                "city_name": slum.electoral_ward.administrative_ward.city.name.city_name,
                "administrative_ward": slum.electoral_ward.administrative_ward.name,
                "electoral_ward": slum.electoral_ward.name,
                "selected_filters": ", ".join(selected_filters),
                "has_household_data": "Yes" if household else "No",
            }

            if household:
                extended_data["submission_date"] = household.submission_date
                extended_data["created_date"] = household.created_date
                extended_data.update(
                    _flatten_export_data(household.rhs_data or {}, "rhs_")
                )
                extended_data.update(
                    _flatten_export_data(household.ff_data or {}, "ff_")
                )

            export_rows.append(
                {
                    "component": None,
                    "geometry": geometry,
                    "layer_name": metadata_name,
                    "section_name": section_name,
                    "household_number": household_number,
                    "extended_data": extended_data,
                    "style": style_data,
                }
            )

    return export_rows


def _build_kml_response(export_rows, slum, selected_filters):
    placemarks = []

    for row in export_rows:
        component = row["component"]
        placemarks.append(
            "<Placemark>"
            "<name>{name}</name>"
            "{style}"
            "{extended_data}"
            "{geometry}"
            "</Placemark>".format(
                name=escape(str(component.housenumber)),
                style=_kml_style(row["style"]),
                extended_data=_extended_data_kml(row["extended_data"]),
                geometry=_geometry_to_kml(component.shape),
            )
        )

    document_name = "{} Structure Export".format(slum.name)
    filename_parts = [slugify(slum.name) or "slum", "structure-export"]
    if selected_filters:
        filename_parts.append("filtered")
    filename = "-".join(filename_parts) + ".kml"

    kml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2">'
        "<Document>"
        "<name>{name}</name>"
        "<description>{description}</description>"
        "{placemarks}"
        "</Document>"
        "</kml>"
    ).format(
        name=escape(document_name),
        description=escape(
            "Filtered KML export for {}{}".format(
                slum.name,
                (
                    " | Filters: {}".format(", ".join(selected_filters))
                    if selected_filters
                    else ""
                ),
            )
        ),
        placemarks="".join(placemarks),
    )

    response = HttpResponse(kml, content_type="application/vnd.google-earth.kml+xml")
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(filename)
    return response


def _kml_document_from_rows(rows, document_name, description):
    placemarks = []
    style_defs = []
    style_ids = {}

    for index, row in enumerate(rows):
        style_key = json.dumps(row.get("style") or {}, sort_keys=True)
        if style_key not in style_ids:
            style_id = "style_{}".format(index)
            style_ids[style_key] = style_id
            style_defs.append(
                '<Style id="{style_id}">{style_body}</Style>'.format(
                    style_id=style_id,
                    style_body=_kml_style(row["style"])
                    .replace("<Style>", "")
                    .replace("</Style>", ""),
                )
            )

    for row in rows:
        geometry = row.get("geometry")
        if geometry is None and row.get("component") is not None:
            geometry = json.loads(row["component"].shape.geojson)
        if not geometry:
            continue

        feature_name = row["extended_data"].get("structure_number") or row["layer_name"]
        style_key = json.dumps(row.get("style") or {}, sort_keys=True)
        placemarks.append(
            "<Placemark>"
            "<name>{name}</name>"
            "<styleUrl>#{style_id}</styleUrl>"
            "{extended_data}"
            "{geometry}"
            "</Placemark>".format(
                name=escape(str(feature_name)),
                style_id=style_ids[style_key],
                extended_data=_extended_data_kml(row["extended_data"]),
                geometry=_geometry_to_kml(
                    type("G", (), {"geojson": json.dumps(geometry)})()
                ),
            )
        )

    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2">'
        "<Document>"
        "<name>{name}</name>"
        "<description>{description}</description>"
        "{styles}"
        "{placemarks}"
        "</Document>"
        "</kml>"
    ).format(
        name=escape(document_name),
        description=escape(description),
        styles="".join(style_defs),
        placemarks="".join(placemarks),
    )


def _build_kml_zip_response(export_rows, slum, selected_filters, include_csv=False):
    prefix = "{}-layer-export".format(slugify(slum.name) or "slum")
    started_at = pytime.perf_counter()
    with tempfile.TemporaryDirectory() as tmp_dir:
        merged_name = prefix + "-merged.kml"
        merged_description = "Merged KML export for {}{}".format(
            slum.name,
            (
                " | Filters: {}".format(", ".join(selected_filters))
                if selected_filters
                else ""
            ),
        )
        with open(
            os.path.join(tmp_dir, merged_name), "w", encoding="utf-8"
        ) as merged_file:
            merged_file.write(
                _kml_document_from_rows(
                    export_rows,
                    "{} Merged Export".format(slum.name),
                    merged_description,
                )
            )
        _log_export_timing("kml_zip_merged_written", started_at, rows=len(export_rows))

        layer_groups = OrderedDict()
        for row in export_rows:
            layer_groups.setdefault(row["layer_name"], []).append(row)
        _log_export_timing("kml_zip_groups_built", started_at, layers=len(layer_groups))

        for layer_name, rows in layer_groups.items():
            file_name = "{}.kml".format(_safe_file_name(layer_name))
            with open(
                os.path.join(tmp_dir, file_name), "w", encoding="utf-8"
            ) as layer_file:
                layer_file.write(
                    _kml_document_from_rows(
                        rows,
                        "{} - {}".format(slum.name, layer_name),
                        "Layer export for {}".format(layer_name),
                    )
                )
        _log_export_timing(
            "kml_zip_layer_files_written", started_at, layers=len(layer_groups)
        )

        summary_csv_rows = _build_filter_summary_csv_rows(export_rows)
        if summary_csv_rows:
            summary_columns = list(summary_csv_rows[0].keys())
            summary_csv_path = os.path.join(tmp_dir, prefix + "_filter_summary.csv")
            with open(summary_csv_path, "w", encoding="utf-8") as csv_file:
                csv_file.write(
                    ",".join(_csv_escape(col) for col in summary_columns) + "\n"
                )
                for row in summary_csv_rows:
                    csv_file.write(
                        ",".join(
                            _csv_escape(row.get(col, "")) for col in summary_columns
                        )
                        + "\n"
                    )
        _log_export_timing(
            "kml_zip_summary_csv_written",
            started_at,
            summary_rows=len(summary_csv_rows),
        )

        csv_rows = [dict(row["extended_data"]) for row in export_rows]
        if include_csv and csv_rows:
            csv_columns = sorted({key for row in csv_rows for key in row.keys()})
            csv_path = os.path.join(tmp_dir, prefix + "_detailed_hh_ff_data.csv")
            with open(csv_path, "w", encoding="utf-8") as csv_file:
                csv_file.write(",".join(_csv_escape(col) for col in csv_columns) + "\n")
                for row in csv_rows:
                    csv_file.write(
                        ",".join(_csv_escape(row.get(col, "")) for col in csv_columns)
                        + "\n"
                    )
        _log_export_timing(
            "kml_zip_detailed_csv_written",
            started_at,
            csv_rows=len(csv_rows),
            include_csv=include_csv,
        )

        qml_dir = os.path.join(tmp_dir, "qml")
        os.makedirs(qml_dir, exist_ok=True)
        merged_layer_styles = OrderedDict()
        for row in export_rows:
            merged_layer_styles[row["layer_name"]] = row["style"]

        with open(
            os.path.join(qml_dir, prefix + "-merged.qml"), "w", encoding="utf-8"
        ) as qml_file:
            qml_file.write(_qml_content_for_merged(merged_layer_styles, "polygon"))

        for layer_name, rows in layer_groups.items():
            geometry = rows[0].get("geometry") if rows else None
            if geometry is None and rows and rows[0].get("component") is not None:
                geometry = json.loads(rows[0]["component"].shape.geojson)
            geometry_type = geometry.get("type", "Polygon") if geometry else "Polygon"
            with open(
                os.path.join(qml_dir, "{}.qml".format(_safe_file_name(layer_name))),
                "w",
                encoding="utf-8",
            ) as qml_file:
                qml_file.write(
                    _qml_content_for_layer(layer_name, rows[0]["style"], geometry_type)
                )
        _log_export_timing("kml_zip_qml_written", started_at, layers=len(layer_groups))

        zip_path = os.path.join(tmp_dir, prefix + ".zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for file_name in os.listdir(tmp_dir):
                if file_name.endswith(".kml"):
                    zip_file.write(os.path.join(tmp_dir, file_name), arcname=file_name)
                elif file_name.endswith(".csv"):
                    zip_file.write(os.path.join(tmp_dir, file_name), arcname=file_name)
            for file_name in os.listdir(qml_dir):
                zip_file.write(
                    os.path.join(qml_dir, file_name),
                    arcname=os.path.join("qml", file_name),
                )
        _log_export_timing("kml_zip_archive_created", started_at)

        with open(zip_path, "rb") as zip_file:
            response = HttpResponse(zip_file.read(), content_type="application/zip")
            response["Content-Disposition"] = 'attachment; filename="{}"'.format(
                prefix + ".zip"
            )
            _log_export_timing("kml_zip_response_ready", started_at)
            return response


def _sld_content_for_layer(layer_name, style_data, geometry_type):
    polycolor = _normalize_hex_color(style_data.get("polycolor"), "#de81ff")
    linecolor = _normalize_hex_color(style_data.get("linecolor"), "#000000")
    linewidth = str(style_data.get("linewidth") or 0.25)

    if geometry_type in ["Point", "MultiPoint"]:
        symbolizer = (
            "<PointSymbolizer>"
            "<Graphic>"
            "<Mark>"
            "<WellKnownName>circle</WellKnownName>"
            '<Fill><CssParameter name="fill">{fill}</CssParameter></Fill>'
            '<Stroke><CssParameter name="stroke">{stroke}</CssParameter><CssParameter name="stroke-width">{width}</CssParameter></Stroke>'
            "</Mark>"
            "<Size>10</Size>"
            "</Graphic>"
            "</PointSymbolizer>"
        ).format(fill=polycolor, stroke=linecolor, width=linewidth)
    elif geometry_type in ["LineString", "MultiLineString"]:
        symbolizer = (
            "<LineSymbolizer>"
            "<Stroke>"
            '<CssParameter name="stroke">{stroke}</CssParameter>'
            '<CssParameter name="stroke-width">{width}</CssParameter>'
            "</Stroke>"
            "</LineSymbolizer>"
        ).format(stroke=linecolor, width=linewidth)
    else:
        symbolizer = (
            "<PolygonSymbolizer>"
            '<Fill><CssParameter name="fill">{fill}</CssParameter></Fill>'
            "<Stroke>"
            '<CssParameter name="stroke">{stroke}</CssParameter>'
            '<CssParameter name="stroke-width">{width}</CssParameter>'
            "</Stroke>"
            "</PolygonSymbolizer>"
        ).format(fill=polycolor, stroke=linecolor, width=linewidth)

    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<StyledLayerDescriptor version="1.0.0" xmlns="http://www.opengis.net/sld" '
        'xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<NamedLayer><Name>{name}</Name><UserStyle><Title>{name}</Title><FeatureTypeStyle>"
        "<Rule><Title>{name}</Title>{symbolizer}</Rule>"
        "</FeatureTypeStyle></UserStyle></NamedLayer>"
        "</StyledLayerDescriptor>"
    ).format(name=escape(layer_name), symbolizer=symbolizer)


def _sld_content_for_merged(layer_styles, geometry_type):
    rules = []
    for layer_name, style_data in layer_styles.items():
        polycolor = _normalize_hex_color(style_data.get("polycolor"), "#de81ff")
        linecolor = _normalize_hex_color(style_data.get("linecolor"), "#000000")
        linewidth = str(style_data.get("linewidth") or 0.25)

        if geometry_type in ["Point", "MultiPoint"]:
            symbolizer = (
                "<PointSymbolizer>"
                "<Graphic><Mark><WellKnownName>circle</WellKnownName>"
                '<Fill><CssParameter name="fill">{fill}</CssParameter></Fill>'
                '<Stroke><CssParameter name="stroke">{stroke}</CssParameter><CssParameter name="stroke-width">{width}</CssParameter></Stroke>'
                "</Mark><Size>10</Size></Graphic>"
                "</PointSymbolizer>"
            ).format(fill=polycolor, stroke=linecolor, width=linewidth)
        elif geometry_type in ["LineString", "MultiLineString"]:
            symbolizer = (
                "<LineSymbolizer><Stroke>"
                '<CssParameter name="stroke">{stroke}</CssParameter>'
                '<CssParameter name="stroke-width">{width}</CssParameter>'
                "</Stroke></LineSymbolizer>"
            ).format(stroke=linecolor, width=linewidth)
        else:
            symbolizer = (
                "<PolygonSymbolizer>"
                '<Fill><CssParameter name="fill">{fill}</CssParameter></Fill>'
                '<Stroke><CssParameter name="stroke">{stroke}</CssParameter><CssParameter name="stroke-width">{width}</CssParameter></Stroke>'
                "</PolygonSymbolizer>"
            ).format(fill=polycolor, stroke=linecolor, width=linewidth)

        rules.append(
            "<Rule><Title>{name}</Title>"
            "<ogc:Filter><ogc:PropertyIsEqualTo><ogc:PropertyName>META_NAME</ogc:PropertyName><ogc:Literal>{name}</ogc:Literal></ogc:PropertyIsEqualTo></ogc:Filter>"
            "{symbolizer}</Rule>".format(name=escape(layer_name), symbolizer=symbolizer)
        )

    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<StyledLayerDescriptor version="1.0.0" xmlns="http://www.opengis.net/sld" '
        'xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<NamedLayer><Name>all_layers_merged</Name><UserStyle><Title>all_layers_merged</Title><FeatureTypeStyle>"
        "{rules}"
        "</FeatureTypeStyle></UserStyle></NamedLayer>"
        "</StyledLayerDescriptor>"
    ).format(rules="".join(rules))


def _qml_color_components(hex_color):
    color = _normalize_hex_color(hex_color, "#de81ff").lstrip("#")
    return (
        int(color[0:2], 16),
        int(color[1 * 2 : 2 * 2], 16),
        int(color[2 * 2 : 3 * 2], 16),
    )


def _qml_content_for_layer(layer_name, style_data, geometry_type):
    r_fill, g_fill, b_fill = _qml_color_components(
        style_data.get("polycolor", "#de81ff")
    )
    r_line, g_line, b_line = _qml_color_components(
        style_data.get("linecolor", "#000000")
    )
    width = str(style_data.get("linewidth") or 0.25)
    family = _geometry_family(geometry_type)

    if family == "point":
        symbol_layer = (
            '<symbol alpha="1" clip_to_extent="1" type="marker" name="0">'
            '<layer class="SimpleMarker" enabled="1" locked="0" pass="0">'
            '<Option type="Map"><Option name="color" type="QString" value="{fill_r},{fill_g},{fill_b},255"/>'
            '<Option name="outline_color" type="QString" value="{line_r},{line_g},{line_b},255"/>'
            '<Option name="outline_width" type="QString" value="{width}"/>'
            '<Option name="size" type="QString" value="2.5"/></Option>'
            "</layer></symbol>"
        ).format(
            fill_r=r_fill,
            fill_g=g_fill,
            fill_b=b_fill,
            line_r=r_line,
            line_g=g_line,
            line_b=b_line,
            width=width,
        )
        renderer = '<renderer-v2 type="singleSymbol" symbollevels="0">{symbol}</renderer-v2>'.format(
            symbol=symbol_layer
        )
    elif family == "line":
        symbol_layer = (
            '<symbol alpha="1" clip_to_extent="1" type="line" name="0">'
            '<layer class="SimpleLine" enabled="1" locked="0" pass="0">'
            '<Option type="Map"><Option name="line_color" type="QString" value="{line_r},{line_g},{line_b},255"/>'
            '<Option name="line_width" type="QString" value="{width}"/></Option>'
            "</layer></symbol>"
        ).format(line_r=r_line, line_g=g_line, line_b=b_line, width=width)
        renderer = '<renderer-v2 type="singleSymbol" symbollevels="0">{symbol}</renderer-v2>'.format(
            symbol=symbol_layer
        )
    else:
        symbol_layer = (
            '<symbol alpha="1" clip_to_extent="1" type="fill" name="0">'
            '<layer class="SimpleFill" enabled="1" locked="0" pass="0">'
            '<Option type="Map"><Option name="color" type="QString" value="{fill_r},{fill_g},{fill_b},170"/>'
            '<Option name="outline_color" type="QString" value="{line_r},{line_g},{line_b},255"/>'
            '<Option name="outline_width" type="QString" value="{width}"/></Option>'
            "</layer></symbol>"
        ).format(
            fill_r=r_fill,
            fill_g=g_fill,
            fill_b=b_fill,
            line_r=r_line,
            line_g=g_line,
            line_b=b_line,
            width=width,
        )
        renderer = '<renderer-v2 type="singleSymbol" symbollevels="0">{symbol}</renderer-v2>'.format(
            symbol=symbol_layer
        )

    return (
        "<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>"
        '<qgis version="3.34.0" styleCategories="Symbology">'
        "{renderer}"
        "<layerGeometryType>{geom_type}</layerGeometryType>"
        "</qgis>"
    ).format(
        renderer=renderer,
        geom_type="0" if family == "point" else "1" if family == "line" else "2",
    )


def _qml_content_for_merged(layer_styles, geometry_family):
    categories = []
    symbols = []

    for idx, (layer_name, style_data) in enumerate(layer_styles.items()):
        r_fill, g_fill, b_fill = _qml_color_components(
            style_data.get("polycolor", "#de81ff")
        )
        r_line, g_line, b_line = _qml_color_components(
            style_data.get("linecolor", "#000000")
        )
        width = str(style_data.get("linewidth") or 0.25)
        symbol_name = str(idx)

        if geometry_family == "point":
            symbol = (
                '<symbol alpha="1" clip_to_extent="1" type="marker" name="{name}">'
                '<layer class="SimpleMarker" enabled="1" locked="0" pass="0">'
                '<Option type="Map"><Option name="color" type="QString" value="{fill_r},{fill_g},{fill_b},255"/>'
                '<Option name="outline_color" type="QString" value="{line_r},{line_g},{line_b},255"/>'
                '<Option name="outline_width" type="QString" value="{width}"/>'
                '<Option name="size" type="QString" value="2.5"/></Option>'
                "</layer></symbol>"
            ).format(
                name=symbol_name,
                fill_r=r_fill,
                fill_g=g_fill,
                fill_b=b_fill,
                line_r=r_line,
                line_g=g_line,
                line_b=b_line,
                width=width,
            )
        elif geometry_family == "line":
            symbol = (
                '<symbol alpha="1" clip_to_extent="1" type="line" name="{name}">'
                '<layer class="SimpleLine" enabled="1" locked="0" pass="0">'
                '<Option type="Map"><Option name="line_color" type="QString" value="{line_r},{line_g},{line_b},255"/>'
                '<Option name="line_width" type="QString" value="{width}"/></Option>'
                "</layer></symbol>"
            ).format(
                name=symbol_name,
                line_r=r_line,
                line_g=g_line,
                line_b=b_line,
                width=width,
            )
        else:
            symbol = (
                '<symbol alpha="1" clip_to_extent="1" type="fill" name="{name}">'
                '<layer class="SimpleFill" enabled="1" locked="0" pass="0">'
                '<Option type="Map"><Option name="color" type="QString" value="{fill_r},{fill_g},{fill_b},170"/>'
                '<Option name="outline_color" type="QString" value="{line_r},{line_g},{line_b},255"/>'
                '<Option name="outline_width" type="QString" value="{width}"/></Option>'
                "</layer></symbol>"
            ).format(
                name=symbol_name,
                fill_r=r_fill,
                fill_g=g_fill,
                fill_b=b_fill,
                line_r=r_line,
                line_g=g_line,
                line_b=b_line,
                width=width,
            )

        categories.append(
            '<category value="{value}" type="string" label="{label}" symbol="{symbol}"/>'.format(
                value=escape(layer_name), label=escape(layer_name), symbol=symbol_name
            )
        )
        symbols.append(symbol)

    renderer = (
        '<renderer-v2 type="categorizedSymbol" attr="META_NAME" symbollevels="0">'
        "<categories>{categories}</categories>"
        "<symbols>{symbols}</symbols>"
        "</renderer-v2>"
    ).format(categories="".join(categories), symbols="".join(symbols))

    return (
        "<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>"
        '<qgis version="3.34.0" styleCategories="Symbology">'
        "{renderer}"
        "<layerGeometryType>{geom_type}</layerGeometryType>"
        "</qgis>"
    ).format(
        renderer=renderer,
        geom_type=(
            "0"
            if geometry_family == "point"
            else "1" if geometry_family == "line" else "2"
        ),
    )


def _build_shapefile_response(export_rows, slum, selected_filters, include_csv=False):
    prefix = "{}-layer-export".format(slugify(slum.name) or "slum")
    started_at = pytime.perf_counter()

    with tempfile.TemporaryDirectory() as tmp_dir:
        shp_dir = os.path.join(tmp_dir, "shp")
        os.makedirs(shp_dir, exist_ok=True)

        layer_groups = OrderedDict()
        for row in export_rows:
            geometry = row.get("geometry")
            if geometry is None and row.get("component") is not None:
                geometry = json.loads(row["component"].shape.geojson)
            geometry_type = geometry.get("type", "Polygon") if geometry else "Polygon"
            family = _geometry_family(geometry_type)
            key = "{}__{}".format(_safe_file_name(row["layer_name"]), family)
            if key not in layer_groups:
                layer_groups[key] = {
                    "display_name": row["layer_name"],
                    "family": family,
                    "rows": [],
                }
            layer_groups[key]["rows"].append(row)

        _log_export_timing(
            "shp_layer_groups_built",
            started_at,
            layers=len(layer_groups),
            rows=len(export_rows),
        )

        merged_groups = OrderedDict()
        for row in export_rows:
            geometry = row.get("geometry")
            if geometry is None and row.get("component") is not None:
                geometry = json.loads(row["component"].shape.geojson)
            geometry_type = geometry.get("type", "Polygon") if geometry else "Polygon"
            family = _geometry_family(geometry_type)
            merged_groups.setdefault(family, []).append(row)

        csv_rows = []
        for group_key, group_data in layer_groups.items():
            layer_name = group_data["display_name"]
            rows = group_data["rows"]
            family = group_data["family"]
            layer_prefix = group_key
            layer_geojson = os.path.join(tmp_dir, layer_prefix + ".geojson")
            features = []
            layer_style = rows[0]["style"] if rows else {}

            try:
                _log_export_timing(
                    "shp_layer_start",
                    started_at,
                    layer=layer_name,
                    rows=len(rows),
                    family=family,
                )

                for row in rows:
                    feature_properties = dict(row["extended_data"])
                    feature_style = row.get("style") or {}
                    feature_properties["style_name"] = feature_style.get("name", "")
                    feature_properties["polycolor"] = feature_style.get("polycolor", "")
                    feature_properties["linecolor"] = feature_style.get("linecolor", "")
                    feature_properties["section_name"] = row.get("section_name", "")
                    feature_properties["META_NAME"] = row.get("layer_name", "")
                    feature_properties["P_COLOR"] = _normalize_hex_color(
                        feature_style.get("polycolor", "#de81ff")
                    )
                    feature_properties["L_COLOR"] = _normalize_hex_color(
                        feature_style.get("linecolor", "#000000")
                    )
                    feature_properties["L_WIDTH"] = str(
                        feature_style.get("linewidth") or 0.25
                    )

                    geometry = row.get("geometry")
                    if geometry is None and row.get("component") is not None:
                        geometry = json.loads(row["component"].shape.geojson)

                    features.append(
                        {
                            "type": "Feature",
                            "geometry": geometry,
                            "properties": _shape_safe_properties(feature_properties),
                        }
                    )

                    csv_rows.append(feature_properties)

                with open(layer_geojson, "w", encoding="utf-8") as geojson_file:
                    json.dump(
                        {"type": "FeatureCollection", "features": features},
                        geojson_file,
                        ensure_ascii=False,
                    )

                layer_dir = os.path.join(shp_dir, layer_prefix)
                os.makedirs(layer_dir, exist_ok=True)
                output_shp = os.path.join(layer_dir, layer_prefix + ".shp")
                try:
                    completed = subprocess.run(
                        ["ogr2ogr", "-f", "ESRI Shapefile", output_shp, layer_geojson],
                        check=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        universal_newlines=True,
                    )
                    if completed.stdout:
                        logger.info(
                            "ogr2ogr stdout for %s: %s", layer_name, completed.stdout
                        )
                    if completed.stderr:
                        logger.info(
                            "ogr2ogr stderr for %s: %s", layer_name, completed.stderr
                        )
                except subprocess.CalledProcessError as exc:
                    logger.exception(
                        "ogr2ogr failed for SHP layer=%s returncode=%s stderr=%s",
                        layer_name,
                        exc.returncode,
                        exc.stderr,
                    )
                    raise

                sld_path = os.path.join(layer_dir, layer_prefix + ".sld")
                sld_content = _sld_content_for_layer(
                    layer_name,
                    layer_style,
                    (
                        "Point"
                        if family == "point"
                        else "LineString" if family == "line" else "Polygon"
                    ),
                )
                with open(sld_path, "w", encoding="utf-8") as sld_file:
                    sld_file.write(sld_content)

                qml_path = os.path.join(layer_dir, layer_prefix + ".qml")
                with open(qml_path, "w", encoding="utf-8") as qml_file:
                    qml_file.write(
                        _qml_content_for_layer(
                            layer_name,
                            layer_style,
                            (
                                "Point"
                                if family == "point"
                                else "LineString" if family == "line" else "Polygon"
                            ),
                        )
                    )

                _log_export_timing(
                    "shp_layer_done",
                    started_at,
                    layer=layer_name,
                    rows=len(rows),
                    family=family,
                )
            except Exception:
                logger.exception(
                    "Failed while building SHP layer: layer=%s family=%s rows=%s",
                    layer_name,
                    family,
                    len(rows),
                )
                raise

        _log_export_timing(
            "shp_layer_files_written", started_at, layers=len(layer_groups)
        )

        for family, rows in merged_groups.items():
            layer_prefix = "all_layers_merged_{}".format(family)
            layer_geojson = os.path.join(tmp_dir, layer_prefix + ".geojson")
            features = []
            merged_layer_styles = OrderedDict()

            try:
                _log_export_timing(
                    "shp_merged_layer_start", started_at, family=family, rows=len(rows)
                )

                for row in rows:
                    feature_style = row.get("style") or {}
                    feature_properties = dict(row["extended_data"])
                    feature_properties["style_name"] = feature_style.get("name", "")
                    feature_properties["polycolor"] = feature_style.get("polycolor", "")
                    feature_properties["linecolor"] = feature_style.get("linecolor", "")
                    feature_properties["section_name"] = row.get("section_name", "")
                    feature_properties["META_NAME"] = row.get("layer_name", "")
                    feature_properties["P_COLOR"] = _normalize_hex_color(
                        feature_style.get("polycolor", "#de81ff")
                    )
                    feature_properties["L_COLOR"] = _normalize_hex_color(
                        feature_style.get("linecolor", "#000000")
                    )
                    feature_properties["L_WIDTH"] = str(
                        feature_style.get("linewidth") or 0.25
                    )

                    geometry = row.get("geometry")
                    if geometry is None and row.get("component") is not None:
                        geometry = json.loads(row["component"].shape.geojson)

                    features.append(
                        {
                            "type": "Feature",
                            "geometry": geometry,
                            "properties": _shape_safe_properties(feature_properties),
                        }
                    )
                    merged_layer_styles[row.get("layer_name", "")] = feature_style

                with open(layer_geojson, "w", encoding="utf-8") as geojson_file:
                    json.dump(
                        {"type": "FeatureCollection", "features": features},
                        geojson_file,
                        ensure_ascii=False,
                    )

                layer_dir = os.path.join(shp_dir, layer_prefix)
                os.makedirs(layer_dir, exist_ok=True)
                output_shp = os.path.join(layer_dir, layer_prefix + ".shp")
                try:
                    completed = subprocess.run(
                        ["ogr2ogr", "-f", "ESRI Shapefile", output_shp, layer_geojson],
                        check=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        universal_newlines=True,
                    )
                    if completed.stdout:
                        logger.info(
                            "ogr2ogr stdout for merged %s: %s", family, completed.stdout
                        )
                    if completed.stderr:
                        logger.info(
                            "ogr2ogr stderr for merged %s: %s", family, completed.stderr
                        )
                except subprocess.CalledProcessError as exc:
                    logger.exception(
                        "ogr2ogr failed for merged SHP family=%s returncode=%s stderr=%s",
                        family,
                        exc.returncode,
                        exc.stderr,
                    )
                    raise

                sld_path = os.path.join(layer_dir, layer_prefix + ".sld")
                with open(sld_path, "w", encoding="utf-8") as sld_file:
                    sld_file.write(
                        _sld_content_for_merged(
                            merged_layer_styles,
                            (
                                "Point"
                                if family == "point"
                                else "LineString" if family == "line" else "Polygon"
                            ),
                        )
                    )

                qml_path = os.path.join(layer_dir, layer_prefix + ".qml")
                with open(qml_path, "w", encoding="utf-8") as qml_file:
                    qml_file.write(_qml_content_for_merged(merged_layer_styles, family))

                _log_export_timing(
                    "shp_merged_layer_done", started_at, family=family, rows=len(rows)
                )
            except Exception:
                logger.exception(
                    "Failed while building merged SHP layer: family=%s rows=%s",
                    family,
                    len(rows),
                )
                raise

        _log_export_timing(
            "shp_merged_layer_files_written", started_at, layers=len(merged_groups)
        )

        summary_csv_rows = _build_filter_summary_csv_rows(export_rows)
        summary_csv_path = os.path.join(shp_dir, prefix + "_filter_summary.csv")
        if summary_csv_rows:
            summary_columns = list(summary_csv_rows[0].keys())
            with open(summary_csv_path, "w", encoding="utf-8") as csv_file:
                csv_file.write(
                    ",".join(_csv_escape(col) for col in summary_columns) + "\n"
                )
                for row in summary_csv_rows:
                    csv_file.write(
                        ",".join(
                            _csv_escape(row.get(col, "")) for col in summary_columns
                        )
                        + "\n"
                    )
        _log_export_timing(
            "shp_summary_csv_written", started_at, summary_rows=len(summary_csv_rows)
        )

        csv_path = os.path.join(shp_dir, prefix + "_detailed_hh_ff_data.csv")
        if include_csv and csv_rows:
            csv_columns = sorted({key for row in csv_rows for key in row.keys()})
            with open(csv_path, "w", encoding="utf-8") as csv_file:
                csv_file.write(",".join(_csv_escape(col) for col in csv_columns) + "\n")
                for row in csv_rows:
                    csv_file.write(
                        ",".join(_csv_escape(row.get(col, "")) for col in csv_columns)
                        + "\n"
                    )
        _log_export_timing(
            "shp_detailed_csv_written",
            started_at,
            csv_rows=len(csv_rows),
            include_csv=include_csv,
        )

        zip_path = os.path.join(tmp_dir, prefix + ".zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for root, _, files in os.walk(shp_dir):
                for file_name in files:
                    full_path = os.path.join(root, file_name)
                    arcname = os.path.relpath(full_path, shp_dir)
                    zip_file.write(full_path, arcname=arcname)

        _log_export_timing("shp_zip_archive_created", started_at)

        with open(zip_path, "rb") as zip_file:
            response = HttpResponse(zip_file.read(), content_type="application/zip")
            response["Content-Disposition"] = 'attachment; filename="{}"'.format(
                prefix + ".zip"
            )
            _log_export_timing("shp_zip_response_ready", started_at)
            return response


@require_POST
def export_filtered_kml(request):
    started_at = pytime.perf_counter()
    if request.user.username != "GIS":
        return JsonResponse(
            {"error": "You do not have permission to download GIS exports."}, status=403
        )

    payload = json.loads(request.body.decode("utf-8") or "{}")
    slum_id = payload.get("slum_id")
    selected_households = payload.get("house_numbers") or []
    selected_filters = payload.get("selected_filters") or []
    selected_sections = payload.get("selected_sections") or []
    export_selection = payload.get("export_selection") or []
    include_csv = bool(payload.get("include_csv"))
    export_format = str(payload.get("export_format") or "kml").lower()
    email_export = bool(payload.get("email_export"))
    email_address = (payload.get("email_address") or "").strip()
    style_map = payload.get("style_map") or {}
    fallback_style = payload.get("fallback_style") or {}

    if not slum_id:
        return JsonResponse({"error": "slum_id is required"}, status=400)

    if email_export and not validate_shelter_email(email_address):
        return JsonResponse(
            {
                "error": "Please provide a valid @shelter-associates.org email address to receive the download link."
            },
            status=400,
        )

    slum = get_object_or_404(Slum, pk=slum_id)
    logger.info(
        "GIS export request started: slum_id=%s export_format=%s export_selection=%s selected_sections=%d selected_filters=%d",
        slum_id,
        export_format,
        bool(export_selection),
        len(selected_sections),
        len(selected_filters),
    )

    if email_export:
        # Never build emailed links from the request's Host header.
        base_url = settings.BASE_APP_URL.rstrip("/")
        # Recorded before the thread starts, so the request is visible even if
        # a deploy restart kills the thread mid-run.
        export_request_id = _create_gis_export_tracker(
            request, slum_id, email_address, export_format
        )

        def _worker_wrapper():
            logger.info(
                "GIS export worker thread entered: slum_id=%s email=%s export_format=%s",
                slum_id,
                email_address,
                export_format,
            )
            try:
                _run_large_gis_export_job(
                    request.user.id,
                    slum_id,
                    email_address,
                    export_format,
                    include_csv,
                    base_url,
                    export_request_id=export_request_id,
                )
            finally:
                logger.info(
                    "GIS export worker thread exited: slum_id=%s email=%s export_format=%s",
                    slum_id,
                    email_address,
                    export_format,
                )

        worker = threading.Thread(target=_worker_wrapper, daemon=False)
        worker.start()
        logger.info(
            "GIS export worker thread started: name=%s alive=%s",
            worker.name,
            worker.is_alive(),
        )
        _log_export_timing(
            "email_export_queued",
            started_at,
            slum_id=slum_id,
            email=email_address,
            export_format=export_format,
        )
        return JsonResponse(
            {
                "status": "queued",
                "message": "The export is being generated in the background. We will email the download link when it is ready.",
            }
        )

    if export_selection:
        component_started = pytime.perf_counter()
        component_data = _build_component_data_from_db(
            slum, str(slum_id), export_selection, selected_sections
        )
        _log_export_timing(
            "component_data_loaded",
            component_started,
            sections=len(component_data),
            items=sum(len(items) for items in component_data.values()),
        )

        rows_started = pytime.perf_counter()
        export_rows = _build_export_rows_from_component_selection(
            component_data=component_data,
            slum=slum,
            selected_filters=selected_filters,
            selected_sections=selected_sections,
            export_selection=export_selection,
        )
        _log_export_timing("export_rows_built", rows_started, rows=len(export_rows))
    else:
        rows_started = pytime.perf_counter()
        structure_components = list(
            slum.components.filter(metadata__name="Structure").order_by("housenumber")
        )
        if not structure_components:
            structure_components = list(
                slum.components.filter(metadata__code="HouseBaseLayer").order_by(
                    "housenumber"
                )
            )

        if not structure_components:
            return JsonResponse(
                {"error": "No structure KML data found for this slum."}, status=404
            )

        selected_households = {
            _base_household_number(house_no)
            for house_no in selected_households
            if str(house_no).strip()
        }

        if selected_households:
            structure_components = [
                component
                for component in structure_components
                if _base_household_number(component.housenumber) in selected_households
            ]
        _log_export_timing(
            "structure_components_loaded", rows_started, rows=len(structure_components)
        )

        if not structure_components:
            return JsonResponse(
                {"error": "No matching structures found for the selected filters."},
                status=404,
            )

        rows_started = pytime.perf_counter()
        export_rows = _build_export_rows(
            structure_components=structure_components,
            slum=slum,
            selected_filters=selected_filters,
            style_map=style_map,
            fallback_style=fallback_style,
        )
        _log_export_timing("export_rows_built", rows_started, rows=len(export_rows))

    if not export_rows:
        return JsonResponse(
            {"error": "No selected layers available to export."}, status=404
        )

    _log_export_timing(
        "export_rows_ready",
        started_at,
        rows=len(export_rows),
        export_selection=bool(export_selection),
        export_format=export_format,
    )

    if export_format == "shp":
        shp_started = pytime.perf_counter()
        try:
            response = _build_shapefile_response(
                export_rows, slum, selected_filters, include_csv=include_csv
            )
            _log_export_timing(
                "shapefile_response_ready", shp_started, rows=len(export_rows)
            )
            return response
        except subprocess.CalledProcessError as exc:
            return JsonResponse(
                {
                    "error": exc.stderr.decode("utf-8", errors="ignore")
                    or "Shapefile export failed."
                },
                status=500,
            )

    if export_selection:
        zip_started = pytime.perf_counter()
        response = _build_kml_zip_response(
            export_rows, slum, selected_filters, include_csv=include_csv
        )
        _log_export_timing(
            "kml_zip_response_complete", zip_started, rows=len(export_rows)
        )
        _log_export_timing(
            "export_request_complete",
            started_at,
            rows=len(export_rows),
            export_selection=True,
        )
        return response

    kml_started = pytime.perf_counter()
    response = _build_kml_response(export_rows, slum, selected_filters)
    _log_export_timing("kml_response_complete", kml_started, rows=len(export_rows))
    _log_export_timing(
        "export_request_complete",
        started_at,
        rows=len(export_rows),
        export_selection=False,
    )
    return response


@login_required
def can_refresh_section(request):
    result = {"can_refresh": request.user.has_perm("component.can_refresh_section")}
    return JsonResponse(result)


def get_ward_wise_data(request):
    slum_id = request.GET.get("slum_id") or request.GET.get("slumId")
    if not slum_id:
        return JsonResponse({"error": "slum_id is required"}, status=400)

    slum = get_object_or_404(Slum, pk=slum_id)
    if slum.current_status in ("sra", "road_widening"):
        return JsonResponse({})

    ward_children = _get_ward_children(slum)
    ward_data = _get_ward_wise_data(slum, ward_children=ward_children)
    road_lengths = _get_ward_road_lengths(slum, ward_children=ward_children)
    component_wards = _get_ward_component_counts(
        slum, ward_children=ward_children, ward_data=ward_data
    )
    return JsonResponse(
        {
            "ward_data": ward_data,
            "road_lengths": road_lengths,
            "component_wards": component_wards,
        }
    )
