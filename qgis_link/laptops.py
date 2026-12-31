"""Which laptops may hold data. A new one waits until someone approves it on the control page."""

import hashlib
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from qgis_link import activity, alerts, keys
from qgis_link.answers import Refused
from qgis_link.models import DayLift, Download, Laptop, SignIn

# A stolen password must not fill the page, or the mailbox, with made-up laptops.
WAITING_AT_MOST = 5


def digest_of(fingerprint):
    return hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()


def waiting():
    return Laptop.objects.filter(state="waiting").select_related("user").order_by("asked_on")


def ask(user, fingerprint, name, address, now):
    """The Laptop behind a fingerprint. A new one, or one that was ended, waits for approval and sends one mail."""
    digest = digest_of(fingerprint)
    with transaction.atomic():
        keys.lock_person(user)
        laptop = Laptop.objects.filter(user=user, machine_digest=digest).first()
        asked = laptop is None or laptop.state == "ended"
        if asked:
            if Laptop.objects.filter(user=user, state="waiting").count() >= WAITING_AT_MOST:
                raise Refused(403, "laptop_waiting")
            laptop = laptop or Laptop(user=user, machine_digest=digest)
            laptop.name, laptop.asked_from, laptop.asked_on = name[:80], address[:64], now
            laptop.state, laptop.decided_by, laptop.decided_on = "waiting", None, None
            laptop.save()
            note(laptop)
    if asked:
        alerts.new_laptop(laptop)
    return laptop


def note(laptop):
    activity.note("laptop", laptop.user, laptop=laptop, detail=dict(
        {"state": laptop.state, "laptop": laptop.pk}, **({"by": laptop.decided_by_id} if laptop.decided_by_id else {})))


def decide(laptop, state, by, now):
    """Inside the person's lock. Any state but approved also ends the laptop's keys."""
    laptop.state, laptop.decided_by, laptop.decided_on = state, by, now
    laptop.save(update_fields=["state", "decided_by", "decided_on"])
    if state != "approved":
        keys.close(SignIn.objects.filter(laptop=laptop), by, now)
    note(laptop)


def approve(laptop, by, now, keep_others=False):
    """Approve a laptop. The person's oldest others end when that makes more than QGIS_LAPTOPS_PER_PERSON, unless keep_others."""
    with transaction.atomic():
        keys.lock_person(laptop.user)
        laptop.refresh_from_db()
        if laptop.state == "approved":
            return laptop
        decide(laptop, "approved", by, now)
        if not keep_others:
            others = Laptop.objects.filter(user=laptop.user, state="approved").exclude(pk=laptop.pk)
            for other in others.order_by("-decided_on", "-pk")[max(settings.QGIS_LAPTOPS_PER_PERSON, 1) - 1:]:
                decide(other, "ended", by, now)
    return laptop


def refuse(laptop, by, now):
    """Refuse a laptop, also one that was approved. It stays refused, however often it asks."""
    with transaction.atomic():
        keys.lock_person(laptop.user)
        laptop.refresh_from_db()
        if laptop.state != "refused":
            decide(laptop, "refused", by, now)
    return laptop


def end_all(user, by, now):
    """End every laptop of a person. Each has to be approved again; refused ones stay refused."""
    with transaction.atomic():
        keys.lock_person(user)
        ended = list(Laptop.objects.filter(user=user, state__in=("approved", "waiting")))
        for laptop in ended:
            decide(laptop, "ended", by, now)
        keys.close(SignIn.objects.filter(user=user), by, now)
    return len(ended)


def matches(sign_in, fingerprint, now):
    """False when the key came from another machine than it was given to. The key is ended then."""
    if constant_time_compare(digest_of(fingerprint), sign_in.laptop.machine_digest):
        return True
    if keys.close(SignIn.objects.filter(pk=sign_in.pk), None, now):
        activity.note("refused", sign_in.user, laptop=sign_in.laptop, detail={"why": "other_machine"})
    return False


def lift_today(user, by, now):
    """No daily slum limit for this person until midnight."""
    day = timezone.localtime(now).date()
    if DayLift.objects.get_or_create(user=user, day=day, defaults={"lifted_by": by})[1]:
        activity.note("laptop", user, detail={"state": "limit_lifted", "by": by.pk})


def check_day_limit(user, slum, now):
    """Before household data of a slum is sent: Refused past QGIS_SLUMS_A_DAY different slums, one mail on the way there."""
    midnight = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    seen = set(
        Download.objects.filter(sign_in__user=user, kind="data", created_on__gte=midnight,
                                created_on__lt=midnight + timedelta(days=1))
        .order_by().values_list("slum_id", flat=True).distinct())
    if slum.pk in seen:
        return
    count = len(seen) + 1
    if count >= settings.QGIS_SLUMS_A_DAY_ALERT:
        alerts.many_slums(user, count, midnight.date())
    if count > settings.QGIS_SLUMS_A_DAY and not DayLift.objects.filter(user=user, day=midnight.date()).exists():
        raise Refused(429, "enough_today")
