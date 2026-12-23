"""The slum factsheet as pages: one document for the preview and the PDF, nothing cut off, and no stale PDF."""

from unittest import mock

from django.contrib.staticfiles import finders
from django.core.cache import cache, caches
from django.test import SimpleTestCase, TestCase

from reports.services import rim_factsheet, rim_sheets
from reports.services.rim_factsheet import RIM_FIELD_DISPLAY_NAMES, map_rim_data
from reports.services.rim_sheets import break_lines, factsheet_context, fingerprint, section_sheet, text_width
from reports.views import factsheet_html

PICTURE = "https://media.example.org/{}.png?X-Amz-Signature={}"
SENTENCE = "Residents asked for the outlet near the school to be cleared. "


def raw_answers(**changes):
    """Every question of every section answered, with a map and two photos in each."""
    raw = {"_exists": True, "slum_name": "Sample Nagar", "city_name": "Sample City", "admin_ward": "Ward 4",
           "submission_date": "March 2026", "modified_on": "June 2026"}
    for fields in RIM_FIELD_DISPLAY_NAMES["sections"].values():
        for index, (key, shown) in enumerate(fields.items()):
            raw[key] = PICTURE.format(key, "one") if index < 3 else SENTENCE if "_observation" in shown else "Yes"
    raw.update(changes)
    return raw


def factsheet(**changes):
    with mock.patch.object(rim_factsheet, "is_image_reachable", lambda url: True):
        return map_rim_data(raw_answers(**changes))


def body(html):
    return html[html.index("<body"):]


def printed(sheet):
    return " ".join(sheet["observation"])


class OneDocumentTests(SimpleTestCase):
    def test_the_preview_and_the_pdf_are_the_same_pages(self):
        context = factsheet()
        screen, pdf = factsheet_html(context), factsheet_html(context, for_pdf=True)
        self.assertEqual(body(screen), body(pdf))
        self.assertEqual(screen.count('<div class="sheet '), 8)
        # The PDF carries its font; the page links the same file.
        self.assertIn("data:font/woff;base64,", pdf)
        self.assertIn("/static/admin/fonts/Roboto-Regular-webfont.woff", screen)

    def test_the_fonts_are_in_the_repository(self):
        for path in rim_sheets.FONTS.values():
            self.assertTrue(finders.find(path), path)

    def test_answers_are_escaped(self):
        html = factsheet_html(factsheet(landmark="<script>x</script>", describe_the_slum="<b>bold</b> text"))
        self.assertNotIn("<script>x", html)
        self.assertNotIn("<b>bold", html)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt; text", html)

    def test_a_missing_map_and_photos_are_not_drawn_as_broken_pictures(self):
        context = factsheet(water_info_left_image=None, water_image_bottomdown2=None,
                            roads_image_bottomdown1=None, road_image_bottomdown2=None)
        water, road = context["sections"]["Water"], context["sections"]["Road"]
        self.assertIsNone(section_sheet("Water", water)["map"])
        self.assertEqual(len(section_sheet("Water", water)["photos"]), 1)
        self.assertEqual(section_sheet("Road", road)["photos"], [])
        html = factsheet_html(context)
        self.assertNotIn('src="NA"', html)
        self.assertEqual(html.count("MAP NOT AVAILABLE"), 1)
        self.assertEqual(html.count('map-box map-box--wide"'), 1)

    def test_what_is_missing_is_counted_for_the_viewer(self):
        context = factsheet(landmark=None, topography=None)
        self.assertEqual(section_sheet("General", context["sections"]["General"])["unanswered"], 2)


class OnePageTests(SimpleTestCase):
    """A section is always one page; what does not fit is told to staff instead of disappearing."""

    def with_observation(self, name, text):
        section = factsheet()["sections"][name]
        section["fields"][next(label for label in section["fields"] if "_observation" in label)] = text
        return section_sheet(name, section)

    def test_an_ordinary_section_fits_at_the_designed_height(self):
        for name, section in factsheet()["sections"].items():
            sheet = section_sheet(name, section)
            self.assertEqual((sheet["over"], sheet["grey"]), ("", "5.50"), name)
            self.assertNotIn("\u2026", printed(sheet))

    def test_a_long_observation_is_cut_and_the_rest_is_kept_for_the_highlight(self):
        for name in RIM_FIELD_DISPLAY_NAMES["sections"]:
            for length in (30, 60, 200):
                sheet = self.with_observation(name, SENTENCE * length)
                self.assertTrue(printed(sheet).endswith("\u2026"), (name, length))
                self.assertEqual((printed(sheet)[:-1] + " " + sheet["over"]).split(), (SENTENCE * length).split())
                self.assertLessEqual(float(sheet["grey"]), rim_sheets.GREY_LIMITS.get(name, rim_sheets.GREY) + 0.01)

    def test_a_full_section_gets_smaller_text_before_anything_is_cut(self):
        for name, designed in (("Drainage", ("8", "8")), ("Road", ("7", "6")), ("Toilet", ("6", "6"))):
            sheet = self.with_observation(name, SENTENCE)
            self.assertEqual((sheet["size"], sheet["small"]), designed)
            sheet = self.with_observation(name, SENTENCE * 200)
            self.assertEqual((sheet["size"], sheet["small"], bool(sheet["over"])), ("6", "6", True), name)
        # Too long at 8pt, and printed whole at a smaller size.
        sheet = self.with_observation("Drainage", SENTENCE * 15)
        self.assertEqual(sheet["over"], "")
        self.assertTrue(6 <= float(sheet["size"]) < 8, sheet["size"])

    def test_a_long_factsheet_still_has_eight_pages(self):
        context = factsheet(describe_the_slum=SENTENCE * 60, toilet_comment=SENTENCE * 60)
        html = factsheet_html(context, for_pdf=True)
        self.assertEqual(html.count('<div class="sheet '), 8)
        self.assertEqual(html.count(" has-over\""), 2)
        self.assertNotIn("show-over", html)

    def test_answers_that_do_not_fit_are_named_in_the_highlight(self):
        section = factsheet()["sections"]["Toilet"]
        for label in list(section["fields"])[3:]:
            if "_observation" not in label:
                section["fields"][label] = SENTENCE * 6
        sheet = section_sheet("Toilet", section)
        self.assertEqual(len(sheet["rows"]) + sheet["over"].count("\n"), 12)      # the last line is the observation
        self.assertIn("Sewage Disposal System: Residents asked", sheet["over"])
        self.assertEqual(sheet["observation"], [])
        self.assertTrue(sheet["over"].endswith(SENTENCE.strip()))

    def test_no_line_is_wider_than_its_box(self):
        text = SENTENCE * 4 + "https://example.org/" + "averyveryverylongaddress" * 20 + " end"
        lines = break_lines(text, 6, 300)
        self.assertTrue(all(text_width(line, "regular") * 6 <= 300 for line in lines))
        self.assertEqual("".join("".join(lines).split()), "".join(text.split()))


class StoredPdfTests(TestCase):
    """The service returns a stored PDF unless told to make it again; it must be told when the factsheet changed."""

    def setUp(self):
        cache.clear()
        caches["rim_pdf"].clear()
        self.addCleanup(cache.clear)

    def generate(self, status=200, **changes):
        cache.clear()
        with mock.patch("reports.views.rim_factsheet_view", return_value=factsheet(**changes)), \
                mock.patch("reports.views.requests.post") as post:
            post.return_value = mock.Mock(status_code=status)
            answer = self.client.get("/reports/api/rim_factsheet_generation/5/")
        return answer.status_code, post.call_args[1]["json"]["force_generate"]

    def test_made_again_only_when_the_factsheet_changed(self):
        self.assertEqual(self.generate(), (202, True))
        self.assertEqual(self.generate(), (202, False))
        self.assertEqual(self.generate(landmark="New school"), (202, True))
        self.assertEqual(self.generate(landmark="New school"), (202, False))

    def test_a_failed_pdf_is_not_remembered(self):
        self.assertEqual(self.generate(status=500), (500, True))
        self.assertEqual(self.generate(), (202, True))

    def test_a_freshly_signed_picture_link_is_not_a_change(self):
        one = factsheet_html(factsheet(general_info_left_image=PICTURE.format("map", "one")), for_pdf=True)
        two = factsheet_html(factsheet(general_info_left_image=PICTURE.format("map", "two")), for_pdf=True)
        other = factsheet_html(factsheet(general_info_left_image=PICTURE.format("map-2", "one")), for_pdf=True)
        self.assertEqual(fingerprint(one), fingerprint(two))
        self.assertNotEqual(fingerprint(one), fingerprint(other))


class PreviewViewTests(TestCase):
    def preview(self, context):
        cache.clear()
        self.addCleanup(cache.clear)
        with mock.patch("reports.views.rim_factsheet_view", return_value=context):
            return self.client.get("/reports/preview-rim-factsheet/5/")

    def test_the_preview_is_the_factsheet_document(self):
        answer = self.preview(factsheet())
        self.assertEqual(answer.status_code, 200)
        self.assertContains(answer, 'data-slum="Sample Nagar"')

    def test_a_slum_with_no_factsheet_is_an_error_not_an_empty_page(self):
        self.assertEqual(self.preview({"data": "NA"}).status_code, 404)
        # Survey answers without the appraisal row: rim_factsheet_view answers without sections.
        self.assertEqual(self.preview({"_exists": False, "status": True}).status_code, 404)


AVNI = "https://s3.ap-south-1.amazonaws.com/avni/{}.png"


class QuickPreviewTests(TestCase):
    """The preview is drawn from the data alone; AVNI's pictures are filled in afterwards."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.raw = {key: AVNI.format(key) for fields in RIM_FIELD_DISPLAY_NAMES["sections"].values()
                    for index, key in enumerate(fields) if index < 3}

    def contexts(self, signed, missing=()):
        quick = factsheet(**self.raw)

        def view(slum_id, version=None, pictures=True):
            if not pictures:
                return quick
            changes = {key: (None if key in missing else url + "?signed") for key, url in self.raw.items()}
            return factsheet(**changes)
        return view

    def test_the_page_is_drawn_without_waiting_for_the_pictures(self):
        with mock.patch("reports.views.rim_factsheet_view", self.contexts(True)):
            html = self.client.get("/reports/preview-rim-factsheet/5/").content.decode()
        self.assertIn('data-images="/reports/preview-rim-images/5/"', html)
        self.assertIn('data-raw="%s"' % AVNI.format("general_info_left_image"), html)
        self.assertNotIn('src="%s"' % AVNI.format("general_info_left_image"), html)

    def test_the_pdf_page_keeps_its_pictures_in_place(self):
        html = factsheet_html(factsheet(**self.raw), for_pdf=True)
        self.assertNotIn("data-raw", html)
        self.assertIn('src="%s"' % AVNI.format("general_info_left_image"), html)

    def test_the_pictures_come_back_signed_and_a_missing_one_comes_back_empty(self):
        with mock.patch("reports.views.rim_factsheet_view", self.contexts(True, missing=("water_info_left_image",))):
            images = self.client.get("/reports/preview-rim-images/5/").json()["images"]
        self.assertEqual(images[AVNI.format("general_info_left_image")], AVNI.format("general_info_left_image") + "?signed")
        self.assertEqual(images[AVNI.format("water_info_left_image")], "")
