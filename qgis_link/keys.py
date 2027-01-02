"""Sign-in keys: made once, shown once, kept only as a SHA-256."""

import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.utils.crypto import constant_time_compare

from qgis_link import activity
from qgis_link.answers import Refused
from qgis_link.models import Laptop, SignIn

WRITE_EVERY = timedelta(seconds=60)


def digest_of(plain):
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


def new_key():
    """(plain, digest)"""
    plain = secrets.token_urlsafe(32)
    return plain, digest_of(plain)


def lock_person(user):
    """Inside a transaction: whatever is decided about one person's laptops and keys happens one after the other."""
    User.objects.select_for_update().only("pk").get(pk=user.pk)


def expiry(password_on, now):
    """Later with every use, but never past the longest time after the password was typed."""
    return min(now + timedelta(days=settings.QGIS_SIGN_IN_DAYS),
               password_on + timedelta(days=settings.QGIS_SIGN_IN_MAX_DAYS))


def run_out(sign_ins, now):
    """Let the live keys of a queryset run out, as if their days were over; returns how many. The laptop may keep its data."""
    return sign_ins.filter(ended_on__isnull=True, expires_on__gt=now).update(expires_on=now)


def same_password(sign_in, now):
    """False when the password was changed after this key was given. The key runs out then, so it stays "signed_out"."""
    if constant_time_compare(sign_in.password_mark, sign_in.user.get_session_auth_hash()):
        return True
    if run_out(SignIn.objects.filter(pk=sign_in.pk), now):
        activity.note("refused", sign_in.user, laptop=sign_in.laptop, detail={"why": "password_changed"})
    return False


def start(user, laptop, plugin_version, now):
    """(SignIn, plain key) for an approved laptop.

    The laptop's earlier key runs out instead of being ended: "ended" would make a second open QGIS delete its data.
    """
    plain, digest = new_key()
    with transaction.atomic():
        lock_person(user)
        state = Laptop.objects.filter(pk=laptop.pk, user=user).values_list("state", flat=True).first()
        if state != "approved":
            raise Refused(403, "laptop_refused" if state == "refused" else "laptop_waiting")
        run_out(SignIn.objects.filter(laptop=laptop), now)
        sign_in = SignIn.objects.create(
            user=user, laptop=laptop, key_digest=digest, plugin_version=plugin_version, password_on=now,
            password_mark=user.get_session_auth_hash(), created_on=now, last_used_on=now, expires_on=expiry(now, now))
        activity.note("sign_in", user, laptop=laptop)
    return sign_in, plain


def use(sign_in, plugin_version, now):
    """A live key was used: push its end out, at most one write a minute, but a new plugin version at once.
    A key that ended meanwhile stays ended."""
    if now - sign_in.last_used_on < WRITE_EVERY and plugin_version in ("", sign_in.plugin_version):
        return
    fields = {"last_used_on": now, "expires_on": expiry(sign_in.password_on, now)}
    if plugin_version:
        fields["plugin_version"] = plugin_version
    if SignIn.objects.filter(pk=sign_in.pk, ended_on__isnull=True, expires_on__gt=now).update(**fields):
        for name, value in fields.items():
            setattr(sign_in, name, value)


def close(sign_ins, by, now):
    """End those of a queryset that are not ended yet; returns how many. Writes no usage line."""
    return sign_ins.filter(ended_on__isnull=True).update(ended_on=now, ended_by=by)


def end(sign_in, by, now):
    """End one key: signed out by the person, or ended for them on the control page."""
    if not close(SignIn.objects.filter(pk=sign_in.pk), by, now):
        return
    sign_in.ended_on, sign_in.ended_by = now, by
    own = by is not None and by.pk == sign_in.user_id
    activity.note("sign_out", sign_in.user, laptop=sign_in.laptop, detail={} if own else {"by": "manager", "by_id": by.pk if by else 0})
