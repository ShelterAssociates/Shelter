"""The slum factsheet as pages: one document for the preview and the PDF, nothing cut off, and no stale PDF."""

from unittest import mock

from django.contrib.staticfiles import finders
from django.core.cache import cache, caches
from django.test import SimpleTestCase, TestCase

from reports.services import rim_factsheet, rim_sheets
from reports.services.rim_factsheet import RIM_FIELD_DISPLAY_NAMES, map_rim_data
from reports.services.rim_sheets import break_lines, factsheet_context, fingerprint, section_sheets, text_width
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


def words(sheets):
    return " ".join(line for sheet in sheets for line in sheet["observation"]).split()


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
        self.assertIsNone(section_sheets("Water", water)[0]["map"])
        self.assertEqual(len(section_sheets("Water", water)[0]["photos"]), 1)
        self.assertEqual(section_sheets("Road", road)[0]["photos"], [])
        html = factsheet_html(context)
        self.assertNotIn('src="NA"', html)
        self.assertEqual(html.count("MAP NOT AVAILABLE"), 1)
        self.assertEqual(html.count('map-box map-box--wide"'), 1)

    def test_what_is_missing_is_counted_for_the_viewer(self):
        context = factsheet(landmark=None, topography=None)
        self.assertEqual(section_sheets("General", context["sections"]["General"])[0]["unanswered"], 2)


class NothingCutOffTests(SimpleTestCase):
    def test_a_long_observation_continues_on_the_next_page(self):
        for name, section in factsheet()["sections"].items():
            for length in (1, 8, 20, 60, 200):
                label = next(label for label in section["fields"] if "_observation" in label)
                section["fields"][label] = SENTENCE * length
                sheets = section_sheets(name, section)
                self.assertEqual(words(sheets), (SENTENCE * length).split(), (name, length))
                for sheet in sheets:
                    limit = rim_sheets.GREY_LIMITS.get(name, 5.5) if sheet["first"] else rim_sheets.GREY_MORE
                    self.assertLessEqual(float(sheet["grey"]), limit + 0.01, (name, length))
            self.assertGreater(len(sheets), 1)

    def test_an_ordinary_section_stays_on_one_page_at_the_designed_height(self):
        for name, section in factsheet()["sections"].items():
            sheets = section_sheets(name, section)
            self.assertEqual(len(sheets), 1, name)
            self.assertEqual(sheets[0]["grey"], "5.50", name)

    def test_long_answers_move_to_the_next_page_and_none_is_lost(self):
        section = factsheet()["sections"]["Toilet"]
        for label in list(section["fields"])[3:]:
            if "_observation" not in label:
                section["fields"][label] = SENTENCE * 6
        sheets = section_sheets("Toilet", section)
        rows = [" ".join(row[1]) for sheet in sheets for row in sheet["rows"]]
        self.assertGreater(len(sheets), 1)
        self.assertEqual(set(rows), {(SENTENCE * 6).strip()})
        self.assertEqual(len(rows), 12)
        self.assertEqual(words(sheets), SENTENCE.split())

    def test_one_answer_taller_than_a_page_does_not_loop(self):
        section = factsheet()["sections"]["General"]
        section["fields"]["Location"] = SENTENCE * 300
        sheets = section_sheets("General", section)
        self.assertLess(len(sheets), 6)
        self.assertEqual(sum(len(sheet["rows"]) for sheet in sheets), 11)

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
