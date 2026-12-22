"""Moving blocks of the donor card a little, and resizing its images a little."""

from datetime import date

from django.test import TestCase

from reports.services.donor_card import card_data, clean_layout, save_draft, seen_mark
from reports.tests.support import draw, make_month, make_months


class CleanLayoutTests(TestCase):
    def test_offsets_are_clamped_to_40(self):
        self.assertEqual(clean_layout({"title": {"dx": 400, "dy": -90}}), {"title": {"dx": 40, "dy": -40}})

    def test_offsets_are_whole_numbers(self):
        self.assertEqual(clean_layout({"title": {"dx": 3.6, "dy": "-2"}}), {"title": {"dx": 4, "dy": -2}})

    def test_unknown_blocks_and_junk_are_dropped(self):
        for junk in ({"evil": {"dx": 1, "dy": 1}}, {"title;color:red": {"dx": 1, "dy": 1}}, {"title": "x"},
                     {"title": {"dx": "1;background:url(x)", "dy": None}}, {"deliverable_icon:abc": {"dx": 1}},
                     {"photo:10": {"dx": 1}}, {"photo:0": {"dx": 1}}, None, [], "title", 7):
            self.assertEqual(clean_layout(junk), {}, junk)

    def test_blocks_of_every_kind_are_kept(self):
        raw = {key: {"dx": 1, "dy": 2} for key in (
            "sa_logo", "title", "month", "project_bar", "donor_details", "donor_logo", "work_table", "remarks", "footer",
            "deliverable_name:12", "deliverable_icon:12", "deliverable_value:12", "deliverable_bar:12",
            "deliverable_percent:12", "beneficiary_icon:3", "beneficiary_text:3", "photo:1", "caption:9")}

        self.assertEqual(clean_layout(raw), raw)

    def test_scale_only_on_images_and_within_bounds(self):
        cleaned = clean_layout({
            "title": {"dx": 1, "dy": 0, "scale": 1.2},
            "sa_logo": {"dx": 0, "dy": 0, "scale": 5},
            "donor_logo": {"scale": 0.1},
            "deliverable_icon:3": {"scale": "1.256"},
            "beneficiary_icon:2": {"scale": "big"},
        })

        self.assertEqual(cleaned, {
            "title": {"dx": 1, "dy": 0},
            "sa_logo": {"dx": 0, "dy": 0, "scale": 1.3},
            "donor_logo": {"dx": 0, "dy": 0, "scale": 0.7},
            "deliverable_icon:3": {"dx": 0, "dy": 0, "scale": 1.26},
        })

    def test_a_block_back_at_its_place_is_dropped(self):
        self.assertEqual(clean_layout({"title": {"dx": 0, "dy": 0}, "sa_logo": {"dx": 0, "dy": 0, "scale": 1}}), {})


class LayoutOnTheCardTests(TestCase):
    def save(self, month, payload):
        return save_draft(month, payload, seen_mark(month))

    def test_moved_block_is_drawn_with_its_offset(self):
        month = make_month()
        self.save(month, {"layout": {"sa_logo": {"dx": 12, "dy": -4}}})

        html = draw(card_data(month))

        self.assertIn('data-block="sa_logo" style="position:relative;left:12px;top:-4px"', html)

    def test_an_unmoved_block_has_no_style(self):
        html = draw(card_data(make_month()))

        self.assertIn('data-block="title">', html)

    def test_a_resized_icon_gets_its_width(self):
        month = make_month()
        deliverable = month.deliverable_achievements.get().deliverable
        deliverable.icon.name = "deliverable_icons/x.png"
        deliverable.save()
        self.save(month, {"layout": {"deliverable_icon:%d" % deliverable.id: {"dx": 0, "dy": 0, "scale": 1.1}}})

        html = draw(card_data(month))

        self.assertIn("width:165px", html)

    def test_style_text_holds_only_numbers(self):
        month = make_month()
        month.card_settings = {"layout": {"title": {"dx": "1;background:url(x)", "dy": 2}, "x\" onload=\"y": {"dx": 1}}}
        month.save()

        html = draw(card_data(month))

        self.assertNotIn("url(", html)
        self.assertNotIn("onload", html)

    def test_a_month_without_layout_uses_the_projects(self):
        january, february = make_months(start=date(2026, 1, 1), end=date(2026, 2, 1))
        self.save(january, {"layout": {"title": {"dx": 5, "dy": 5}}, "layout_for_project": True})
        february = type(february).objects.get(pk=february.pk)

        self.assertEqual(card_data(february)["layout"], {"title": {"dx": 5, "dy": 5}})

        self.save(february, {"layout": {"title": {"dx": -3, "dy": 0}}})
        self.assertEqual(card_data(february)["layout"], {"title": {"dx": -3, "dy": 0}})
        self.assertEqual(card_data(january)["layout"], {"title": {"dx": 5, "dy": 5}})

    def test_layout_for_project_copies_it(self):
        month = make_month()
        self.save(month, {"layout": {"footer": {"dx": 0, "dy": -6}}, "layout_for_project": True})

        month.project_report.refresh_from_db()
        self.assertEqual(month.project_report.card_settings["layout"], {"footer": {"dx": 0, "dy": -6}})

    def test_a_layout_saved_without_the_project_switch_stays_with_the_month(self):
        month = make_month()
        self.save(month, {"layout": {"footer": {"dx": 0, "dy": -6}}})

        month.project_report.refresh_from_db()
        self.assertEqual(month.project_report.card_settings.get("layout", {}), {})

    def test_resetting_a_months_layout_falls_back_to_the_projects(self):
        month = make_month()
        self.save(month, {"layout": {"title": {"dx": 5, "dy": 5}}, "layout_for_project": True})
        month = type(month).objects.get(pk=month.pk)
        self.save(month, {"layout": {}})

        self.assertEqual(card_data(month)["layout"], {"title": {"dx": 5, "dy": 5}})

    def test_a_save_without_layout_keeps_the_layout(self):
        month = make_month()
        self.save(month, {"layout": {"title": {"dx": 5, "dy": 5}}})
        self.save(month, {"remarks": "x"})

        self.assertEqual(card_data(month)["layout"], {"title": {"dx": 5, "dy": 5}})
