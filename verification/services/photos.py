"""One photo of one item, signed by AVNI for showing. Counted, so the screens stay under AVNI's ceiling."""

import logging
import re
import subprocess
import time

from django.conf import settings
from django.core.cache import caches

from avni import client, media

logger = logging.getLogger(__name__)
HOST = re.compile(r"^https://s3[.-][\w-]+\.amazonaws\.com/", re.IGNORECASE)


# what the AVNI login lets through when AVNI, its login or the network is down (requests' errors are OSErrors)
LOGIN_ERRORS = (client.AvniError, OSError, subprocess.SubprocessError, ValueError, KeyError)


class Busy(Exception):
    pass


def urls_of(facts):
    return {photo["url"] if isinstance(photo, dict) else photo for photo in (facts or {}).get("photos", [])}


def belongs(item, url):
    """True for a photo the item shows now or showed at any decision."""
    if url in urls_of(item.facts):
        return True
    return any(url in urls_of(facts) for facts in item.events.values_list("facts", flat=True))


def spend():
    """Count one AVNI call in this minute; Busy at the ceiling."""
    cache = caches["mastersheet"]
    key = "verification:photo-calls:{}".format(int(time.time() // 60))
    cache.add(key, 0, 120)
    try:
        used = cache.incr(key)
    except ValueError:
        cache.set(key, 1, 120)
        used = 1
    if used > settings.VERIFICATION_PHOTO_CALLS_PER_MINUTE:
        raise Busy("Many photos are being opened just now. This one will load in a moment.")


def sign(url):
    """A fresh link for one AVNI photo, or None when AVNI gave none."""
    if not HOST.match(url or ""):
        return None
    spend()
    if client.shared_limit().take() > 0:
        raise Busy("AVNI is busy with other work just now. This photo will load in a moment.")
    try:
        signed = media.sign_urls([url]).get(url)
    except LOGIN_ERRORS as error:
        logger.error("No photo link, the AVNI login failed: %s", error.__class__.__name__)
        return None
    return signed if signed and signed != url else None
