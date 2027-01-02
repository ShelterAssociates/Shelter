"""Fixtures for every test of the plugin's server side.

    asha = make_person("asha.gis", cities=("Thane",))
    sign_in, headers = signed_in(asha)
    self.client.get("/qgis/api/cities/", **headers)

Cities and slums come from avni.tests.support (make_city, make_slum). QGIS_ENABLED is off in the settings, so a test that
calls a route needs @override_settings(QGIS_ENABLED=True).
"""

import re
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.utils import timezone

from qgis_link import keys, laptops
from qgis_link.models import Laptop, Profile, SignIn

PASSWORD = "Str0ng-pass-word!"
PLUGIN_VERSION = "1.0.0"
OWN_TABLES = "qgis_link_"
WRITE = re.compile(
    r"""\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?"""
    r"""|(?:CREATE|ALTER|DROP)\s+TABLE(?:\s+IF\s+(?:NOT\s+)?EXISTS)?)"""
    r"""\s+(?:ONLY\s+)?"?([A-Za-z_][\w.]*)""", re.IGNORECASE)
QUOTED = re.compile(r"'(?:[^']|'')*'")
NOT_A_WRITE = ("SELECT", "SAVEPOINT", "RELEASE", "ROLLBACK", "SET", "SHOW", "EXPLAIN", "DECLARE", "FETCH", "CLOSE")


def make_profile(**fields):
    """A sharing profile. Without a name it gets one of its own, and it shares nothing until groups and columns are given."""
    fields.setdefault("name", "Profile {}".format(Profile.objects.count() + 1))
    return Profile.objects.create(**fields)


def permission(name):
    """'mastersheet.can_view_mastersheet' -> its Permission."""
    app, codename = name.split(".")
    return Permission.objects.filter(content_type__app_label=app, codename=codename).order_by("pk")[0]


def make_person(username, cities=("Thane",), profile=True, mastersheet=True, permissions=(), **user_fields):
    """A website account with PASSWORD, in the group of each city (a name or a City).

    profile: True = the shared "Test profile", a Profile = that one, False or None = none.
    """
    user_fields.setdefault("password", PASSWORD)
    person = User.objects.create_user(username, **user_fields)
    for city in cities:
        person.groups.add(Group.objects.get_or_create(name=str(city))[0])
    if profile is True:
        profile = Profile.objects.get_or_create(name="Test profile")[0]
    if profile:
        profile.users.add(person)
    for name in tuple(permissions) + (("mastersheet.can_view_mastersheet",) if mastersheet else ()):
        person.user_permissions.add(permission(name))
    return person


def fingerprint_of(laptop_name):
    """The made-up machine behind a laptop name: the same name is the same machine."""
    return laptops.digest_of("machine of " + laptop_name)


def headers_for(plain, laptop_name="GIS-PC-1", plugin_version=PLUGIN_VERSION):
    return {"HTTP_AUTHORIZATION": "Token " + plain, "HTTP_X_SHELTER_LAPTOP": fingerprint_of(laptop_name),
            "HTTP_X_SHELTER_PLUGIN": plugin_version}


def signed_in(user, laptop_name="GIS-PC-1"):
    """(SignIn, headers) for an approved laptop. Writes no usage line and ends no other laptop, so tests can count their own."""
    now = timezone.now()
    laptop, _ = Laptop.objects.get_or_create(
        user=user, machine_digest=laptops.digest_of(fingerprint_of(laptop_name)),
        defaults={"name": laptop_name, "state": "approved", "asked_on": now, "decided_on": now})
    plain, digest = keys.new_key()
    sign_in = SignIn.objects.create(
        user=user, laptop=laptop, key_digest=digest, plugin_version=PLUGIN_VERSION, password_on=now,
        password_mark=user.get_session_auth_hash(), created_on=now, last_used_on=now,
        expires_on=now + timedelta(days=settings.QGIS_SIGN_IN_DAYS))
    return sign_in, headers_for(plain, laptop_name)


def written_tables(sql):
    """Names of the tables a statement writes to; none for a read, also one that locks rows (SELECT ... FOR UPDATE)."""
    text = QUOTED.sub("''", sql).strip()
    if text.upper().startswith(NOT_A_WRITE):
        return []
    return [name.split(".")[-1] for name in WRITE.findall(text)]


@contextmanager
def only_own_tables():
    """Fails when the code inside writes to a table that does not start with qgis_link_."""
    strange = []

    def watch(execute, sql, params, many, context):
        strange.extend(name for name in written_tables(str(sql)) if not name.startswith(OWN_TABLES))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(watch):
        yield
    if strange:
        raise AssertionError("Written outside the plugin's own tables: {}".format(", ".join(sorted(set(strange)))))
