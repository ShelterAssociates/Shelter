"""Plugin files: what is offered to whom, and the checks on an uploaded one."""

import configparser
import hashlib
import re
import stat
import struct
import zipfile
import zlib

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from qgis_link import activity
from qgis_link.models import PluginRelease
from utils.uploads import validate_zip

FOLDER = "shelter_qgis"
OLDEST_QGIS = (3, 34)
VERSION = re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})")
QGIS_VERSION = re.compile(r"([0-9]{1,3})\.([0-9]{1,3})(?:\.[0-9]{1,3})?")

MEGABYTE = 1024 * 1024
FILE_AT_MOST = 10 * MEGABYTE
UNPACKED_AT_MOST = 100 * MEGABYTE
ENTRIES_AT_MOST = 2000
METADATA_AT_MOST = 100 * 1024
MESSAGE_AT_MOST = 500
UNREADABLE = (zipfile.BadZipFile, zlib.error, struct.error, ValueError, LookupError, EOFError, OSError, OverflowError,
              RuntimeError)


class NotAPlugin(ValueError):
    """Its text is a sentence for the page."""


def version_key(text):
    """'1.10.0' -> (1, 10, 0). None for anything that is not three plain numbers."""
    found = VERSION.fullmatch(text or "")
    return tuple(int(part) for part in found.groups()) if found else None


def older(version, minimum):
    """A version that can't be read counts as older."""
    return bool(minimum) and (version_key(version) or ()) < (version_key(minimum) or ())


def highest(versions):
    return max(versions, key=lambda version: version_key(version) or (), default="")


def minimum():
    """The highest minimum among the releases everyone gets, or "". A pilot forces nobody but its own people."""
    return highest(PluginRelease.objects.filter(stage="everyone").exclude(min_version="")
                   .values_list("min_version", flat=True))


def offer_for(user):
    """The newest release this person may have, or None."""
    found = list(PluginRelease.objects.filter(stage="everyone"))
    found += PluginRelease.objects.filter(stage="pilot", pilot_users=user)
    return max(found, key=lambda release: version_key(release.version) or (), default=None)


def withdrawn():
    versions = PluginRelease.objects.filter(stage="withdrawn").values_list("version", flat=True)
    return sorted(versions, key=lambda version: version_key(version) or ())


def checksum(file):
    """SHA-256 of a file from its start. The file is left at its start."""
    digest = hashlib.sha256()
    file.seek(0)
    for piece in iter(lambda: file.read(MEGABYTE), b""):
        digest.update(piece)
    file.seek(0)
    return digest.hexdigest()


def size_of(file):
    file.seek(0, 2)
    size = file.tell()
    file.seek(0)
    return size


def inspect(file):
    """{"version", "qgis_minimum"}, read from the zip itself. Raises NotAPlugin when it is not a plugin zip."""
    try:
        validate_zip(file)
    except ValidationError as error:
        raise NotAPlugin(" ".join(error.messages))
    if size_of(file) > FILE_AT_MOST:
        raise NotAPlugin("The file is larger than {} MB.".format(FILE_AT_MOST // MEGABYTE))
    try:
        with zipfile.ZipFile(file) as archive:
            check_entries(archive.infolist())
            broken = archive.testzip()
            metadata = metadata_of(archive)
    except NotAPlugin:
        raise
    except UNREADABLE:
        raise NotAPlugin("The ZIP file is damaged or uses a format that can't be read.")
    finally:
        file.seek(0)
    if broken:
        raise NotAPlugin("The ZIP file is damaged.")
    return metadata


def check_entries(entries):
    """Sizes come first: nothing is unpacked before they are known to be small. A read never goes past the size stated here."""
    if len(entries) > ENTRIES_AT_MOST or sum(entry.file_size for entry in entries) > UNPACKED_AT_MOST:
        raise NotAPlugin("The ZIP file is too large once unpacked.")
    names = set()
    for entry in entries:
        check_name(entry.orig_filename)
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise NotAPlugin("The ZIP file holds a link to another file.")
        if entry.flag_bits & 0x1:
            raise NotAPlugin("The ZIP file is protected with a password.")
        if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise NotAPlugin("The ZIP file uses a format that can't be read.")
        name = entry.filename.rstrip("/").lower()
        if name in names:
            raise NotAPlugin("The ZIP file holds the same file twice.")
        names.add(name)


def check_name(name):
    parts = (name[:-1] if name.endswith("/") else name).split("/")
    strange = any(ord(letter) < 32 for letter in name) or "\\" in name or ":" in name
    if strange or any(part in ("", ".", "..") for part in parts):
        raise NotAPlugin("The ZIP file holds a path that leaves the plugin's folder.")
    if parts[0] != FOLDER:
        raise NotAPlugin("The ZIP file must hold one folder named {}.".format(FOLDER))


def metadata_of(archive):
    names = archive.namelist()
    for needed in ("metadata.txt", "__init__.py"):
        if "{}/{}".format(FOLDER, needed) not in names:
            raise NotAPlugin("The ZIP file has no {}/{}.".format(FOLDER, needed))
    with archive.open(FOLDER + "/metadata.txt") as handle:
        raw = handle.read(METADATA_AT_MOST + 1)
    if len(raw) > METADATA_AT_MOST:
        raise NotAPlugin("The plugin's metadata.txt is too large.")
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(raw.decode("utf-8-sig"))
        version = parser.get("general", "version").strip()
        qgis_minimum = parser.get("general", "qgisMinimumVersion").strip()
    except (UnicodeDecodeError, configparser.Error):
        raise NotAPlugin("The plugin's metadata.txt can't be read, or has no version and qgisMinimumVersion.")
    if version_key(version) is None:
        raise NotAPlugin("The version in metadata.txt must be three numbers, like 1.0.0.")
    found = QGIS_VERSION.fullmatch(qgis_minimum)
    if not found or (int(found.group(1)), int(found.group(2))) < OLDEST_QGIS:
        raise NotAPlugin("qgisMinimumVersion in metadata.txt must be {}.{} or newer.".format(*OLDEST_QGIS))
    return {"version": version, "qgis_minimum": qgis_minimum}


def save(file, min_version, message, by, now):
    """Keep an uploaded plugin zip as a pilot for nobody yet. ValueError, with a sentence for the page, when it can't be used."""
    version = inspect(file)["version"]
    min_version, message = (min_version or "").strip(), " ".join((message or "").replace("\x00", "").split())
    if min_version and version_key(min_version) is None:
        raise ValueError("The minimum version must be three numbers, like 1.0.0.")
    if older(version, min_version):
        raise ValueError("The minimum version can't be newer than this release, {}.".format(version))
    if len(message) > MESSAGE_AT_MOST:
        raise ValueError("The message can't be longer than {} characters.".format(MESSAGE_AT_MOST))
    taken = "Version {} was uploaded before. Give the plugin a new version.".format(version)
    if PluginRelease.objects.filter(version=version).exists():
        raise ValueError(taken)
    release = PluginRelease(version=version, min_version=min_version, message=message, sha256=checksum(file),
                            size=size_of(file), stage="pilot", created_on=now)
    release.file.save("{}-{}.zip".format(FOLDER, version), file, save=False)
    try:
        with transaction.atomic():
            release.save(force_insert=True)
            note(release, by)
    except IntegrityError:
        release.file.delete(save=False)
        raise ValueError(taken)
    return release


def set_stage(release, stage, users, by, now):
    """pilot (for `users`), everyone or withdrawn. The pilot's people are kept when `users` is None."""
    if stage not in dict(PluginRelease.STAGES):
        raise ValueError("Unknown stage: {}".format(stage))
    with transaction.atomic():
        release = PluginRelease.objects.select_for_update().get(pk=release.pk)
        release.stage = stage
        release.save(update_fields=["stage"])
        if stage == "pilot" and users is not None:
            release.pilot_users.set(users)
        note(release, by)
    return release


def note(release, by):
    activity.note("release", by, detail={"version": release.version, "stage": release.stage})
