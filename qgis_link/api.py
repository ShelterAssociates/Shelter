"""Base of every plugin route, the rules on what a laptop may send, and the two addresses that need no sign-in key."""

import logging
import math
import unicodedata

from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.utils import timezone
from rest_framework import exceptions
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from qgis_link import releases, switch
from qgis_link.answers import Refused
from qgis_link.authentication import PLUGIN_HEADER, SignInKeyAuthentication

logger = logging.getLogger(__name__)

BODY_AT_MOST = 256 * 1024


def iso(moment):
    """'2026-12-31T11:40:00+05:30', or None"""
    return timezone.localtime(moment).replace(microsecond=0).isoformat() if moment else None


def text_of(body, name, at_most, needed=True):
    """One text from a request body. Refused when it is missing, too long, or holds what the database can't keep."""
    value = body.get(name) if isinstance(body, dict) else None
    if value is None and not needed and isinstance(body, dict):
        return ""
    if not isinstance(value, str) or len(value) > at_most or (needed and not value.strip()):
        raise Refused(400, "bad_request")
    if "\x00" in value or any(unicodedata.category(letter) == "Cs" for letter in value):
        raise Refused(400, "bad_request")
    return value


def check_version(version, user=None):
    minimum = releases.minimum(user)
    if releases.older(version, minimum):
        raise Refused(426, "update_plugin", min_plugin=minimum)


class PlainJSONParser(JSONParser):
    def parse(self, stream, media_type=None, parser_context=None):
        try:
            return super().parse(stream, media_type, parser_context)
        except RecursionError:
            raise exceptions.ParseError()


class SwitchedView(APIView):
    """JSON in, JSON out, whatever the Accept header says. Every refusal has the shape {"error": kind}."""

    authentication_classes = []
    permission_classes = []
    parser_classes = [PlainJSONParser]
    renderer_classes = [JSONRenderer]
    metadata_class = None

    def initial(self, request, *args, **kwargs):
        if not switch.enabled():
            raise Refused(503, "disabled")
        length = str(request.META.get("CONTENT_LENGTH") or 0)
        if not length.isdecimal():
            raise Refused(400, "bad_request")
        if int(length) > BODY_AT_MOST:
            raise Refused(413, "too_big")
        super().initial(request, *args, **kwargs)

    def perform_content_negotiation(self, request, force=False):
        return super().perform_content_negotiation(request, force=True)

    def handle_exception(self, exc):
        if isinstance(exc, (exceptions.ParseError, exceptions.UnsupportedMediaType)):
            exc = Refused(400, "bad_request")
        elif isinstance(exc, exceptions.MethodNotAllowed):
            exc = Refused(405, "bad_request")
        elif isinstance(exc, Http404):
            exc = Refused(404, "not_found")
        elif isinstance(exc, PermissionDenied):
            exc = Refused(403, "not_allowed")
        return super().handle_exception(exc)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response


class PerSignIn(SimpleRateThrottle):
    """Counted in caches["qgis"], which all web workers share."""

    @property
    def cache(self):
        return caches["qgis"]

    def allow_request(self, request, view):
        """A cache that can't be read or written must not close the plugin for everyone, so the request goes through."""
        try:
            return super().allow_request(request, view)
        except Exception as error:
            logger.error("QGIS requests are not limited, the cache failed: %s", type(error).__name__)
            return True

    def get_rate(self):
        return "{}/min".format(settings.QGIS_REQUESTS_PER_MINUTE)

    def get_cache_key(self, request, view):
        return "requests-{}".format(request.auth.pk)


class KeyView(SwitchedView):
    """A route for a signed-in laptop: request.user is the person, request.auth the SignIn."""

    authentication_classes = [SignInKeyAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_classes = [PerSignIn]
    any_version = False    # True: an outdated plugin gets an answer too

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not self.any_version:
            check_version(request.META.get(PLUGIN_HEADER, ""), request.user)

    def permission_denied(self, request, message=None):
        if not request.successful_authenticator:
            raise Refused(401, "signed_out")
        raise Refused(403, "not_allowed")

    def throttled(self, request, wait):
        raise Refused(429, "too_many", retry_after=max(1, math.ceil(wait or 1)))


class NotFound(SwitchedView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        raise Refused(404, "not_found")


class Ping(SwitchedView):
    def get(self, request):
        return Response({
            "min_plugin": releases.minimum(),
            "refresh_hours": settings.QGIS_REFRESH_HOURS,
            "keep_days": settings.QGIS_KEEP_DAYS,
            "max_mb": settings.QGIS_MAX_MB,
            "offline_days": settings.QGIS_OFFLINE_DAYS,
        })
