"""Random cards with a fixed seed: what is over a limit is refused by name and never stored cut, what is accepted is
stored whole and drawn whole, and every row of boxes keeps equal space. Where WeasyPrint is installed, a few cards are
also laid out and must stay on one page with no text over another text or past the edge."""

import json
import random
import re
import unittest
from html import unescape
from html.parser import HTMLParser

from django.core.files.base import ContentFile

from reports.models import BeneficiaryIndicator, Deliverable, SponsorProjectDeliverable, WorkProgressParameter
from reports.services import donor_card
from reports.services.donor_card import card_data, card_html, save_draft, save_project_settings, seen_mark
from reports.services.monthly_report_service import (
    initialize_beneficiary_values, initialize_deliverables, initialize_monthly_work_progress,
)
from reports.tests.support import add_photo_row, image_bytes
from reports.tests.test_donor_card_versions import VersionTestCase

try:
    from weasyprint import HTML
except Exception:  # not installed, or its system libraries are missing
    HTML = None

SEED = 20261222
ROUNDS = 60
VOID = {"meta", "img", "br", "link", "input", "hr"}
LETTERS = ("a", "W", "M", "i", "sanitation ", "TOILET ", "शौचालय ", "श", "a & b ", "\"it's\" ")


def random_text(chance, limit):
    """A text of 1 letter to well over the limit, often exactly at it or one above."""
    size = chance.choice([1, limit // 2, limit - 1, limit, limit, limit + 1, limit * 2])
    text = (chance.choice(LETTERS) * size)[:size]
    return text[:-1] + "e" if text.endswith(" ") else text


def random_number(chance):
    """(what is typed, the number it stands for or None when it must be refused)."""
    some = chance.randint(0, 999999)
    return chance.choice([(0, 0), (7, 7), ("12", 12), ("1,23,456", 123456), (some, some), (999999, 999999), (1000000, None),
                          ("7654321", None), (-1, None), ("1.5", None), ("many", None)])


class Tags(HTMLParser):
    """Fails on a tag that is closed out of order or never."""

    def __init__(self, html):
        super().__init__()
        self.open = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if not self.open or self.open.pop() != tag:
            raise AssertionError("</%s> closes another tag at line %d" % (tag, self.getpos()[0]))


def uneven_rows(html):
    """The rows of boxes on a card whose space at the edges and between the boxes is not equal."""
    wrong = []
    for name in ("b-card", "photo-card"):
        rows = re.findall(r'<div class="%s( b-many| p-many)?">(.*?)(?=<div class="(?:%s|section-title|photos|remarks-box))'
                          % (("beneficiary",) * 2 if name == "b-card" else ("photos",) * 2), html, re.S)
        widths = set()
        for _, row in rows:
            boxes = re.findall(r'class="%s"(?: style="width:([0-9.]+)%%;margin-left:([0-9.]+)%%")?' % name, row)
            if any(box[0] for box in boxes):  # placed by even_rows; else the row is spread by "space-evenly"
                widths.update(width for width, _gap in boxes)
                total = sum(float(width) + float(gap) for width, gap in boxes) + float(boxes[0][1])
                if len(set(boxes)) != 1 or abs(total - 100) > 0.1 or float(boxes[0][1]) < 1.5:
                    wrong.append((name, boxes))
        if len(widths) > 1:
            wrong.append((name, "rows of different widths", sorted(widths)))
    return wrong


def layout_faults(html):
    """What WeasyPrint shows to be wrong with a card: more pages than one, or text cut or over another text."""
    document = HTML(string=html).render()
    faults, texts, page = [], [], document.pages[0]

    def walk(box, dx=0, dy=0):
        element = getattr(box, "element", None)
        if element is not None and element.get("class") == "value-box":  # its CSS transform is not in the positions
            dx, dy = -box.border_width() / 2, -box.border_height() / 2
        if type(box).__name__ == "TextBox" and box.text.strip():
            size = box.style["font_size"]
            texts.append((box.position_x + dx, box.position_y + dy + (box.height - size) / 2, box.width, size, box.text))
        for child in getattr(box, "children", None) or []:
            walk(child[0] if isinstance(child, tuple) else child, dx, dy)

    if len(document.pages) != 1:
        faults.append("%d pages" % len(document.pages))
    walk(page._page_box)
    for index, (x, y, width, height, text) in enumerate(texts):
        if x < 0 or x + width > page.width + 0.5 or y + height > page.height:
            faults.append("cut: %s" % text)
        for x2, y2, width2, height2, text2 in texts[index + 1:]:
            if min(x + width, x2 + width2) - max(x, x2) > 1.5 and min(y + height, y2 + height2) - max(y, y2) > 2:
                faults.append("%s over %s" % (text2, text))
    return faults


class RandomCardTests(VersionTestCase):
    def setUp(self):
        super().setUp()
        self.chance = random.Random(SEED)
        self.project = self.month.project_report
        for number in range(6):
            WorkProgressParameter.objects.create(name="Parameter %d" % number)
            BeneficiaryIndicator.objects.create(name="Indicator %d" % number)
        for number in range(3):
            SponsorProjectDeliverable.objects.create(
                project_report=self.project, target_value=100 * number,
                deliverable=Deliverable.objects.create(name="Deliverable %d" % number))
        initialize_monthly_work_progress(self.month)
        initialize_beneficiary_values(self.month)
        initialize_deliverables(self.month)
        save_project_settings(self.project, {"indicators": list(BeneficiaryIndicator.objects.values_list("id", flat=True))})
        self.photos = [add_photo_row(self.month, "Photo") for _ in range(9)]

    def drawn(self):
        self.month.refresh_from_db()
        return card_html(card_data(self.month), for_pdf=True)

    def test_settings_are_stored_whole_or_refused_by_name(self):
        chance = self.chance
        limits = {"names": {}, "wording": donor_card.WORDING_LIMITS}
        for kind, rows in (("deliverable", Deliverable), ("indicator", BeneficiaryIndicator),
                           ("parameter", WorkProgressParameter)):
            for row in rows.objects.all():
                limits["names"]["%s:%d" % (kind, row.id)] = donor_card.NAME_LIMITS[kind]
        for slum in self.project.project_locations.all():
            limits["names"]["location:%d" % slum.id] = donor_card.NAME_LIMITS["location"]
        refused = accepted = 0
        for _ in range(ROUNDS):
            before = donor_card.project_settings(self.project)
            typed = {box: {key: random_text(chance, limit) for key, limit in chance.sample(sorted(found.items()), 3)}
                     for box, found in limits.items()}
            problems = save_project_settings(self.project, typed, self.user)
            self.project.refresh_from_db()
            after = donor_card.project_settings(self.project)
            for box, entries in typed.items():
                for key, text in entries.items():
                    limit, field = limits[box][key], "%s.%s" % (box, key)
                    if len(text) > limit:
                        refused += 1
                        name = donor_card.name_box(key)[0] if box == "names" else donor_card.wording_box(key)[0]
                        self.assertEqual(problems.get(field), "%s: at most %d characters. This has %d."
                                         % (name, limit, len(text)))
                        self.assertEqual(after[box].get(key), before[box].get(key), field)
                    else:
                        accepted += 1
                        self.assertNotIn(field, problems)
                        self.assertEqual(after[box][key], text)
        self.assertGreater(min(refused, accepted), ROUNDS)

    def test_a_draft_is_stored_whole_or_refused_and_drawn_whole(self):
        chance = self.chance
        fields = {"%s:%d" % (kind, row.id): row for kind, related in donor_card.VALUE_ROWS.items()
                  for row in getattr(self.month, related).all()}
        for number in range(ROUNDS):
            numbers = {key: random_number(chance) for key in chance.sample(sorted(fields), 8)}
            values = {key: typed for key, (typed, _expected) in numbers.items()}
            captions = {str(photo.id): random_text(chance, donor_card.CAPTION_LIMIT) for photo in chance.sample(self.photos, 3)}
            remarks = chance.choice([random_text(chance, donor_card.REMARKS_LIMIT),
                                     "\n".join("line %d" % line for line in range(chance.randint(1, 16)))])
            before = {key: type(row).objects.get(pk=row.pk).value for key, row in fields.items()}
            old_remarks, old_captions = self.month.remarks, {str(p.id): p.caption for p in self.month.photos.all()}
            problems = save_draft(self.month, {"values": values, "captions": captions, "remarks": remarks},
                                  seen_mark(self.month), self.user)
            self.month.refresh_from_db()
            for key, (_typed, number_typed) in numbers.items():
                stored = type(fields[key]).objects.get(pk=fields[key].pk).value
                if number_typed is None:
                    self.assertEqual(stored, before[key], key)
                    self.assertTrue(problems[key].endswith(": whole numbers only, from 0 to 999,999."), problems)
                    self.assertIn(donor_card.row_label(key.split(":")[0], fields[key]), problems[key])
                else:
                    self.assertEqual((stored, key in problems), (number_typed, False))
            for key, text in captions.items():
                stored = self.month.photos.get(pk=key).caption
                if len(text) > donor_card.CAPTION_LIMIT:
                    self.assertEqual(stored, old_captions[key])
                    self.assertIn("Photo caption: at most 60 characters.", problems["caption:%s" % key])
                else:
                    self.assertEqual(stored, text)
            if len(remarks) > donor_card.REMARKS_LIMIT or remarks.count("\n") >= donor_card.REMARKS_LINES:
                self.assertEqual(self.month.remarks, old_remarks)
                self.assertTrue(problems["remarks"].startswith("Remarks: at most "))
            else:
                self.assertEqual(self.month.remarks, remarks)
            if number % 4 == 0:
                html = self.drawn()
                self.assertEqual(Tags(html).open, [])
                shown = unescape(html)
                for key, row in fields.items():
                    number_drawn = type(row).objects.get(pk=row.pk).value
                    self.assertTrue('data-field="%s">%d<' % (key, number_drawn) in shown, (key, number_drawn))
                for photo in self.month.photos.all():
                    self.assertTrue('data-field="caption:%d">%s<' % (photo.id, photo.caption) in shown, photo.caption)
                self.assertTrue((self.month.remarks or "") in shown, self.month.remarks)

    def random_card(self):
        """A card with random counts of everything, built from this month's own, with texts at their limits."""
        chance, card = self.chance, json.loads(json.dumps(card_data(self.month)))
        some = lambda rows, most: [dict(chance.choice(rows), id=n + 1) for n in range(chance.randint(0, most))]
        word = lambda limit: random_text(chance, limit)[:limit]
        cell = lambda: dict({"id": 1, "value": chance.randint(0, 999999)}, **chance.choice([{}, {}, {"missing": True}]))
        slums = [{"id": n, "name": word(60)} for n in range(chance.randint(1, 8))]
        return dict(
            card, page=chance.choice([100, 110, 125]), locations=[slum["name"] for slum in slums],
            deliverables=[dict(row, name=word(40)) for row in some(card["deliverables"], 6)],
            beneficiaries=[dict(row, name=word(40)) for row in some(card["beneficiaries"], 9)],
            photos=[dict(row, caption=word(60), slot=row["id"]) for row in some(card["photos"], 9)],
            work={"locations": slums, "rows": [{"parameter_id": n, "name": word(40), "cells": [cell() for _ in slums]}
                                               for n in range(chance.randint(0, 7))]})

    def test_every_row_of_a_random_card_keeps_equal_space(self):
        for _ in range(ROUNDS):
            card = self.random_card()
            html = card_html(card, for_pdf=True)
            self.assertEqual(Tags(html).open, [])
            self.assertEqual(uneven_rows(html), [], (len(card["beneficiaries"]), len(card["photos"])))
            for box, found in (("b-card", card["beneficiaries"]), ("photo-card", card["photos"]),
                               ("deliverable-card", card["deliverables"])):
                self.assertEqual(html.count('class="%s"' % box), len(found))
                rows = [len(row) for row in donor_card.in_rows(found)]
                self.assertLessEqual(max(rows) - min(rows), 1)

    @unittest.skipUnless(HTML, "WeasyPrint is not installed")
    def test_a_few_cards_stay_on_one_page_with_nothing_overlapping(self):
        for row in Deliverable.objects.all():  # the number stands on the icon, so there has to be one
            row.icon.save("icon.png", ContentFile(image_bytes((530, 346), image_format="PNG")))
        for _ in range(8):
            card = dict(self.random_card(), page=125, remarks="A remark of ordinary length.")
            card["work"]["rows"] = card["work"]["rows"][:4]
            self.assertEqual(layout_faults(card_html(card, for_pdf=True)), [])
