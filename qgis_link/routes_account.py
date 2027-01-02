"""Sign-in, sign-out and the plugin file."""

import hashlib
import logging
import re
import unicodedata

from django.conf import settings
from django.conf.urls import url
from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.http import FileResponse
from django.utils import timezone
from rest_framework.response import Response

from qgis_link import access, activity, alerts, keys, laptops, releases
from qgis_link.answers import Refused
from qgis_link.api import KeyView, SwitchedView, check_version, iso, text_of
from shelter import auth_throttle

logger = logging.getLogger(__name__)

FINGERPRINT = re.compile(r"[\x21-\x7e]{1,200}")


def plain_name(text):
    """One line without control, invisible or direction letters: it is shown on the page and in a mail."""
    shown = "".join(" " if unicodedata.category(letter).startswith("C") else letter for letter in text)
    return " ".join(shown.split())[:80].strip()


def note_refused(why, user, who):
    """One usage line for each refusal, at most one in 15 minutes for the same person and reason, so nobody can fill the log.

    Wrong passwords are all noted: the lock already limits them. A name without an account is never written down.
    """
    mark = "refused-{}-{}".format(why, hashlib.sha256(who.lower().encode("utf-8")).hexdigest())
    if why == "wrong_password" or alerts.first_time(mark, auth_throttle.WINDOW_SECONDS):
        activity.note("refused", user, detail={"why": why})


class SignInView(SwitchedView):
    """Before a correct password every refusal reads the same, whoever's name was typed.

    An outdated plugin may sign in: without a key it could not fetch its own update. Every data route still refuses it."""

    def post(self, request):
        now = timezone.now()
        body = request.data
        username = unicodedata.normalize("NFKC", text_of(body, "username", 150).strip())
        password = text_of(body, "password", 1000)
        fingerprint = text_of(body, "laptop", 200)
        laptop_name = plain_name(text_of(body, "laptop_name", 300, needed=False))
        version = text_of(body, "plugin_version", 20)
        if not FINGERPRINT.fullmatch(fingerprint):
            raise Refused(400, "bad_request")
        user = self.person(request, username, password)
        self.check_person(user, username, password)
        laptop = self.laptop(request, user, fingerprint, laptop_name, now)
        sign_in, plain = keys.start(user, laptop, version, now)
        auth_throttle.clear_failed_logins(sender=None, request=request, user=user)
        return Response({
            "token": plain,
            "expires_on": iso(sign_in.expires_on),
            "user": {"username": user.get_username(), "name": user.get_full_name() or user.get_username()},
            "cities": [{"id": pk, "name": name}
                       for pk, name in access.cities_for(user).values_list("pk", "name__city_name")],
        })

    def person(self, request, username, password):
        """Whose password it is. The account is looked up on both ways out, so the time taken tells nothing either."""
        locked = auth_throttle.is_locked(username, request)
        user = None if locked else authenticate(request=request, username=username, password=password)
        if user is None:
            why = "locked" if locked else "wrong_password"
            note_refused(why, User.objects.filter(username=username).first(), username)
            raise Refused(429 if locked else 401, why)
        return user

    def check_person(self, user, username, password):
        why = None
        if access.is_shared(user):
            why = "shared_login"
        elif access.profile_for(user) is None:
            why = "no_profile"
        elif len(password) < settings.QGIS_MIN_PASSWORD:
            why = "weak_password"
        if why:
            note_refused(why, user, username)
            raise Refused(403, why)

    def laptop(self, request, user, fingerprint, name, now):
        laptop = laptops.ask(user, fingerprint, name, auth_throttle.client_ip(request), now)
        if laptop.state != "approved":
            why = "laptop_refused" if laptop.state == "refused" else "laptop_waiting"
            note_refused(why, user, user.get_username())
            raise Refused(403, why)
        return laptop


class SignOut(KeyView):
    any_version = True

    def post(self, request):
        keys.end(request.auth, request.user, timezone.now())
        return Response(status=204)


class Plugin(KeyView):
    any_version = True

    def get(self, request):
        minimum, withdrawn = releases.minimum(request.user), releases.withdrawn()
        release = releases.offer_for(request.user)
        if release is None:
            return Response({"version": "", "min_plugin": minimum, "message": "", "sha256": "", "size": 0,
                             "withdrawn": withdrawn})
        return Response({
            "version": release.version, "min_plugin": minimum,
            "message": release.message, "sha256": release.sha256, "size": release.size, "withdrawn": withdrawn,
        })


class PluginFile(KeyView):
    any_version = True

    def get(self, request, version):
        release = releases.offer_for(request.user)
        if release is None or release.version != version:
            raise Refused(404, "not_found")
        try:
            handle = release.file.open("rb")
        except OSError:
            logger.error("The file of plugin release %s is missing on this server", release.version)
            raise Refused(404, "not_found")
        response = FileResponse(handle, as_attachment=True, content_type="application/zip",
                                filename="{}-{}.zip".format(releases.FOLDER, release.version))
        response["Content-Length"] = release.file.size
        return response


urlpatterns = [
    url(r"^sign-in/$", SignInView.as_view(), name="sign-in"),
    url(r"^sign-out/$", SignOut.as_view(), name="sign-out"),
    url(r"^plugin/$", Plugin.as_view(), name="plugin"),
    url(r"^plugin/(?P<version>[0-9.]{1,20})/file/$", PluginFile.as_view(), name="plugin-file"),
]
