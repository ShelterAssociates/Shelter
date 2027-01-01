"""The JSON the Tracking form keeps for extra deliveries and shifted material."""

import datetime
import json
from decimal import Decimal

from django.test import SimpleTestCase

from mastersheet import extra_material

DAY = datetime.date
BRICKS, CEMENT = "Number of bricks given", "Number of cement bags given"
ODD = (None, "", "   ", "{", "null", "[]", "3", '"text"', "{}", 7, {}, b"{}", "[" * 100000, '{"v": 2, "list": [{"items": ["Bricks"]}], "ph": {"Phase 1": {}}}')


def extra(*entries, **changes):
    return json.dumps(dict({"v": 1, "list": list(entries)}, **changes))


def entry(**changes):
    return dict({"on": "2026-12-31", "d": "2026-12-30", "items": ["Bricks"], "qty": {BRICKS: 40}, "vendors": ["Krupa"]}, **changes)


class DeliveriesTests(SimpleTestCase):
    def test_one_delivery_as_the_form_writes_it(self):
        self.assertEqual(extra_material.deliveries(extra(entry())), [
            {"on": DAY(2026, 12, 31), "day": DAY(2026, 12, 30), "items": ["Bricks"], "counts": {BRICKS: Decimal(40)}, "vendors": ["Krupa"]}])

    def test_text_that_cannot_be_read_is_no_extra(self):
        for text in ODD:
            self.assertEqual(extra_material.deliveries(text), [], str(text)[:40])
            self.assertEqual(extra_material.totals(text), {}, str(text)[:40])

    def test_odd_parts_are_left_out_and_the_rest_is_kept(self):
        for listing in ({"a": 1}, "x", None):
            self.assertEqual(extra_material.deliveries(json.dumps({"v": 1, "list": listing})), [])
        found = extra_material.deliveries(extra("x", None, {}, entry(on=5, d="30-12-2026", items="Bricks", vendors=[None, 3, "Krupa"])))
        self.assertEqual(found, [{"on": None, "day": None, "items": [], "counts": {BRICKS: Decimal(40)}, "vendors": ["Krupa"]}])

    def test_a_count_that_is_not_a_real_count_is_left_out(self):
        for count in (-1, -0.5, "40", None, True, [40], {}, float("nan"), float("inf"), 10 ** 12):
            self.assertEqual(extra_material.totals(extra(entry(qty={BRICKS: count, CEMENT: 2}))), {CEMENT: Decimal(2)}, count)
        self.assertEqual(extra_material.totals('{"v":1,"list":[{"items":["Bricks"],"qty":{"a":1e999999999,"b":1}}]}'), {"b": Decimal(1)})
        self.assertEqual(extra_material.totals(extra(entry(qty=[1, 2]))), {})

    def test_totals_add_the_deliveries_exactly(self):
        text = extra(entry(qty={BRICKS: 40, CEMENT: 0.1}), entry(qty={BRICKS: 10, CEMENT: 0.2}))
        self.assertEqual(extra_material.totals(text), {BRICKS: Decimal(50), CEMENT: Decimal("0.3")})


class ShiftSourcesTests(SimpleTestCase):
    def shifted(self, **phase):
        return json.dumps({"v": 1, "ph": {"Phase 1": phase}, "sponsor": "HDFC"})

    def test_the_giving_houses_with_dates_and_counts(self):
        found = extra_material.shift_sources(self.shifted(d="2026-11-26", sole=True, qty={BRICKS: 130},
                                                          src=[{"u": "hh-43", "n": "0043", "sd": "2026-12-26"}]))
        self.assertEqual(found, {"p1": {"day": DAY(2026, 11, 26), "counts": {BRICKS: Decimal(130)},
                                        "houses": [{"uuid": "hh-43", "number": "0043", "shifted_on": DAY(2026, 12, 26)}]}})

    def test_every_phase_has_its_code(self):
        text = json.dumps({"v": 1, "ph": {name: {"d": "2026-11-26"} for name in ("Phase 1", "Phase 2", "Phase 3 (door)", "Septic tank", "Phase 9")}})
        self.assertEqual(sorted(extra_material.shift_sources(text)), ["p1", "p2", "p3", "st"])

    def test_missing_dates_are_none(self):
        found = extra_material.shift_sources(self.shifted(src=[{"u": "hh-43", "n": "43", "sd": None}]))
        self.assertEqual((found["p1"]["day"], found["p1"]["houses"][0]["shifted_on"], found["p1"]["counts"]), (None, None, {}))

    def test_text_that_cannot_be_read_is_no_shift(self):
        for text in ODD + (json.dumps({"v": 1, "ph": ["Phase 1"]}), json.dumps({"v": 1, "ph": {"Phase 1": "43"}})):
            self.assertEqual(extra_material.shift_sources(text), {}, str(text)[:40])
        self.assertEqual(extra_material.shift_sources(self.shifted(d="2026-11-26", src=["43", {"n": "43"}, {"u": 43}, {"u": " "}]))["p1"]["houses"], [])
