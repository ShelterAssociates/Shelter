"""Photos and the donor logo uploaded from the editor."""

import io
import os

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from reports.models import SponsorProjectMonthlyPhoto
from reports.services.donor_card import add_photo, card_data, remove_photo, save_donor_logo
from reports.tests.support import image_bytes, make_month
from reports.tests.test_donor_card import CardTestCase


def upload(name, content, kind="image/jpeg"):
    return SimpleUploadedFile(name, content, content_type=kind)


class PhotoTests(CardTestCase):
    def setUp(self):
        super().setUp()
        self.month = make_month()

    def stored(self, photo):
        return Image.open(photo.image.path)

    def test_a_large_photo_is_resized_to_1600(self):
        photo = add_photo(self.month, upload("big.jpg", image_bytes(size=(4000, 3000))))

        image = self.stored(photo)
        self.assertEqual((image.size, image.format), ((1600, 1200), "JPEG"))
        self.assertTrue(photo.image.name.startswith("sponsor_projects/"))
        self.assertTrue(photo.image.name.endswith(".jpg"))

    def test_a_small_photo_is_not_enlarged(self):
        photo = add_photo(self.month, upload("small.jpg", image_bytes(size=(400, 300))))

        self.assertEqual(self.stored(photo).size, (400, 300))

    def test_png_with_alpha_becomes_jpeg(self):
        content = image_bytes(size=(60, 40), mode="RGBA", image_format="PNG", colour=(10, 20, 30, 0))

        photo = add_photo(self.month, upload("clear.png", content, "image/png"))

        image = self.stored(photo)
        self.assertEqual((image.format, image.mode), ("JPEG", "RGB"))
        self.assertTrue(photo.image.name.endswith(".jpg"))
        self.assertGreater(min(image.getpixel((5, 5))), 230)

    def test_cmyk_jpeg_becomes_rgb(self):
        content = image_bytes(size=(60, 40), mode="CMYK", colour=(0, 0, 0, 0))

        photo = add_photo(self.month, upload("print.jpg", content))

        self.assertEqual(self.stored(photo).mode, "RGB")

    def test_exif_rotated_photo_is_stored_upright(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        content = image_bytes(size=(200, 100), exif=exif.tobytes())

        photo = add_photo(self.month, upload("phone.jpg", content))

        self.assertEqual(self.stored(photo).size, (100, 200))

    def test_renamed_text_file_is_refused(self):
        with self.assertRaises(ValidationError):
            add_photo(self.month, upload("notes.jpg", b"hello"))

        self.assertEqual(SponsorProjectMonthlyPhoto.objects.count(), 0)

    def test_a_pdf_is_refused(self):
        with self.assertRaises(ValidationError):
            add_photo(self.month, upload("card.pdf", b"%PDF-1.7", "application/pdf"))

    def test_a_fifth_photo_is_refused(self):
        for number in range(4):
            add_photo(self.month, upload("p%d.jpg" % number, image_bytes()))

        with self.assertRaises(ValidationError) as refused:
            add_photo(self.month, upload("p5.jpg", image_bytes()))

        self.assertEqual(refused.exception.messages, ["The card shows four photos. Remove one first."])
        self.assertEqual(self.month.photos.count(), 4)

    def test_removing_a_photo_keeps_its_file(self):
        photo = add_photo(self.month, upload("p.jpg", image_bytes()))
        path = photo.image.path

        self.assertTrue(remove_photo(self.month, photo.id))

        self.assertEqual(self.month.photos.count(), 0)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(card_data(self.month)["photos"], [])

    def test_changing_the_photos_of_a_completed_month_makes_it_a_draft(self):
        type(self.month).objects.filter(id=self.month.id).update(status="completed")
        self.month.refresh_from_db()
        before = self.month.updated_at

        photo = add_photo(self.month, upload("p.jpg", image_bytes()))
        self.month.refresh_from_db()
        self.assertEqual(self.month.status, "draft")
        self.assertGreater(self.month.updated_at, before)

        type(self.month).objects.filter(id=self.month.id).update(status="completed")
        self.month.refresh_from_db()
        remove_photo(self.month, photo.id)
        self.month.refresh_from_db()
        self.assertEqual(self.month.status, "draft")

    def test_a_photo_of_another_month_is_not_removed(self):
        self.assertFalse(remove_photo(self.month, 999999))


class DonorLogoTests(CardTestCase):
    def setUp(self):
        super().setUp()
        self.month = make_month()
        self.sponsor = self.month.project_report.sponsor_project.sponsor

    def test_donor_logo_keeps_png_transparency(self):
        content = image_bytes(size=(300, 100), mode="RGBA", image_format="PNG", colour=(200, 30, 40, 0))

        save_donor_logo(self.sponsor, upload("hdfc.png", content, "image/png"))

        image = Image.open(self.sponsor.logo.path)
        self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGBA", (300, 100)))
        self.assertEqual(card_data(self.month)["project"]["sponsor_logo"], self.sponsor.logo.name)

    def test_a_huge_logo_is_capped_at_600(self):
        save_donor_logo(self.sponsor, upload("big.jpg", image_bytes(size=(2400, 1200))))

        self.assertEqual(Image.open(self.sponsor.logo.path).size, (600, 300))

    def test_a_file_that_is_not_an_image_is_refused_and_the_old_logo_kept(self):
        save_donor_logo(self.sponsor, upload("ok.png", image_bytes(image_format="PNG"), "image/png"))
        kept = self.sponsor.logo.name

        with self.assertRaises(ValidationError):
            save_donor_logo(self.sponsor, upload("bad.png", b"<svg onload=alert(1)>", "image/png"))

        self.sponsor.refresh_from_db()
        self.assertEqual(self.sponsor.logo.name, kept)
