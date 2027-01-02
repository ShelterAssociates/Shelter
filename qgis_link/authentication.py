"""Reads the sign-in key and decides which of the three refusals a laptop gets.

signed_out: no key, an unknown key, its time ran out, or the person's password was changed. The data on the laptop may stay.
ended, no_profile: the person, the laptop or the sharing was switched off. The plugin deletes its Shelter data.
"""

from django.utils import timezone
from rest_framework.authentication import BaseAuthentication, get_authorization_header

from qgis_link import access, keys, laptops, releases
from qgis_link.answers import Refused
from qgis_link.models import SignIn

LAPTOP_HEADER = "HTTP_X_SHELTER_LAPTOP"
PLUGIN_HEADER = "HTTP_X_SHELTER_PLUGIN"
LONGEST_KEY = 200


class SignInKeyAuthentication(BaseAuthentication):
    keyword = "Token"

    def authenticate(self, request):
        words = get_authorization_header(request).split()
        if not words or words[0].lower() != self.keyword.lower().encode():
            return None
        if len(words) != 2 or len(words[1]) > LONGEST_KEY:
            raise Refused(401, "signed_out")
        now = timezone.now()
        digest = keys.digest_of(words[1].decode("latin-1"))
        sign_in = SignIn.objects.select_related("user", "laptop").filter(key_digest=digest).first()
        self.check(sign_in, request.META.get(LAPTOP_HEADER, ""), now)
        version = request.META.get(PLUGIN_HEADER, "")
        keys.use(sign_in, version if releases.version_key(version) else "", now)
        return sign_in.user, sign_in

    def check(self, sign_in, fingerprint, now):
        """Switched off comes before run out: an old laptop of someone who left must still delete its data."""
        if sign_in is None:
            raise Refused(401, "signed_out")
        if sign_in.ended_on is not None or not sign_in.user.is_active or sign_in.laptop.state != "approved":
            raise Refused(401, "ended")
        if not laptops.matches(sign_in, fingerprint, now):
            raise Refused(401, "ended")
        if access.profile_for(sign_in.user) is None:
            raise Refused(401, "no_profile")
        if not keys.same_password(sign_in, now) or not sign_in.live(now):
            raise Refused(401, "signed_out")

    def authenticate_header(self, request):
        return self.keyword
