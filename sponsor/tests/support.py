"""Shared sponsor fixtures for the sponsor tests."""

import io
import shutil
import struct
import tempfile

from django.contrib.auth.models import Group, User
from django.core.files.base import ContentFile
from django.test import override_settings
from PIL import Image

from sponsor.models import ProjectDocuments, Sponsor, SponsorProject


class SponsorFixtureMixin:
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.media_override = override_settings(MEDIA_ROOT=self.media)
        self.media_override.enable()
        group, _ = Group.objects.get_or_create(name="sponsor")
        self.owner = User.objects.create_user("hdfclife", password="x")
        self.other = User.objects.create_user("othersponsor", password="x")
        for user in (self.owner, self.other):
            user.groups.add(group)
        self.admin = User.objects.create_superuser("shelter", "s@example.org", "x")
        sponsor = Sponsor.objects.create(organization_name="HDFCLife", address="Pune", user=self.owner)
        Sponsor.objects.create(organization_name="Other", address="Pune", user=self.other)
        self.project = SponsorProject.objects.create(
            name="Toilet facilitation", project_type="1", funds_sponsored=100, status="2",
            created_by=self.admin, sponsor=sponsor,
        )

    def tearDown(self):
        self.media_override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def stored_document(self, name, content):
        doc = ProjectDocuments(sponsor_project=self.project)
        doc.document.save(name, ContentFile(content))
        return doc


def jpeg(colour):
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), colour).save(buf, "JPEG")
    return buf.getvalue()


def phone_photo():
    """A JPEG carrying a second picture, as many phone cameras save them; Pillow reads it as MPO."""
    first, second = jpeg("red"), jpeg("blue")
    ifd = struct.pack("<2sHI", b"II", 42, 8) + struct.pack("<H", 3)
    ifd += struct.pack("<HHI4s", 0xB000, 7, 4, b"0100")
    ifd += struct.pack("<HHII", 0xB001, 4, 1, 2)
    ifd += struct.pack("<HHII", 0xB002, 7, 32, 50) + struct.pack("<I", 0)
    primary_len = len(first) + 4 + len(b"MPF\x00" + ifd) + 32
    entries = struct.pack("<IIIHH", 0x20030000, primary_len, 0, 0, 0)
    entries += struct.pack("<IIIHH", 0x00020002, len(second), primary_len - 10, 0, 0)
    segment = b"MPF\x00" + ifd + entries
    return first[:2] + b"\xff\xe2" + struct.pack(">H", len(segment) + 2) + segment + first[2:] + second
