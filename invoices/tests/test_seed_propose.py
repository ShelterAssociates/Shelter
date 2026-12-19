import shutil
import tempfile
from decimal import Decimal as D
from pathlib import Path

import openpyxl
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from invoices import seeding
from invoices.tests.seed_support import TODAY, OldBills
from invoices.tests.support import DAY


class NameTests(SimpleTestCase):
    def test_normalise_drops_trade_words_and_punctuation(self):
        self.assertEqual(seeding.normalise_name("Jagdamb Traders."), "jagdamb")
        self.assertEqual(seeding.normalise_name("Navkar Hardware and Trading"), "navkarhardware")
        self.assertEqual(seeding.normalise_name("M S BUILDPRO"), "buildpro")
        self.assertEqual(seeding.normalise_name("Soheb Interprises."), "soheb")

    def test_material_stem_ignores_phase_counts_and_units(self):
        self.assertEqual(seeding.material_stem("Cement-4 Bags Phase-1"), seeding.material_stem("Cement 2 Phase-1"))
        self.assertEqual(seeding.material_stem("Bricks-230 Phase-1"), seeding.material_stem("Bricks 2 Phase 1"))
        self.assertNotEqual(seeding.material_stem("White Cement-1 kg Phase-2"), seeding.material_stem("Cement 2 Phase-1"))

    def test_material_stem_keeps_inch_and_mm_sizes(self):
        self.assertNotEqual(seeding.material_stem('4"Pipe (10 FT) Phase-2'), seeding.material_stem('2.5"Pipe Phase-2'))
        self.assertNotEqual(seeding.material_stem('4"Tee Phase-2'), seeding.material_stem("110 MM Tee"))
        self.assertNotEqual(seeding.material_stem("3FT Pipe"), seeding.material_stem("6.75FT Pipe"))
        self.assertNotEqual(seeding.material_stem('Tiles (8"X12") Phase-2'), seeding.material_stem("Tiles 12x12 Phase2"))

    def test_best_match(self):
        candidates = {1: "Navkar Hardware and Trading", 2: "Shree Sai Krupa Enterprises", 3: "Shree Sai Shraddha Enterprises"}
        self.assertEqual(seeding.best_match("Navkar hardware", candidates)[0], 1)
        self.assertEqual(seeding.best_match("Shree Sai Kripa Enterprises", candidates)[0], 2)
        self.assertEqual(seeding.best_match("Mr. Shirish Berry", candidates), (None, 0.0))
        self.assertEqual(seeding.best_match("Anything", {}), (None, 0.0))


class ProposeTests(TestCase):
    def setUp(self):
        self.old = OldBills()

    def test_propose_vendor_gst_mode_and_activity(self):
        rows = {r["name"]: r for r in seeding.vendor_rows(TODAY)}
        self.assertEqual((rows["Navkar Hardware and Trading"]["gst_mode"], rows["Shree Sai Krupa Enterprises"]["gst_mode"]),
                         ("none", "added"))
        self.assertEqual((rows["Shree Sai Krupa Enterprises"]["lines_with_gst"], rows["Shree Sai Krupa Enterprises"]["active"]),
                         (5, "yes"))
        self.assertEqual(rows["Shree Sai Krupa Enterprises"]["last_bill_date"], DAY(2026, 11, 1))

    def test_propose_gst_mode_by_recent_majority_and_mixed_note(self):
        self.old.line(self.old.krupa, "K9", DAY(2026, 11, 3), self.old.trap, 90.0, 0.0, 1, "2")
        row = {r["name"]: r for r in seeding.vendor_rows(TODAY)}["Shree Sai Krupa Enterprises"]
        self.assertEqual((row["gst_mode"], row["gst_note"]), ("added", "mixed: 5 lines with GST, 1 without in 24 months"))
        navkar = {r["name"]: r for r in seeding.vendor_rows(TODAY)}["Navkar Hardware and Trading"]
        self.assertEqual((navkar["gst_mode"], navkar["gst_note"]), ("none", ""))

    def test_propose_gstin_failing_the_checksum_goes_to_old_gstin(self):
        self.old.krupa.gst_number = "27CEQPS3087FIZW"
        self.old.krupa.save()
        row = {r["name"]: r for r in seeding.vendor_rows(TODAY)}["Shree Sai Krupa Enterprises"]
        self.assertEqual((row["gstin"], row["old_gstin"]), ("", "27CEQPS3087FIZW"))

    def test_propose_vendor_never_billed(self):
        row = {r["name"]: r for r in seeding.vendor_rows(TODAY)}["Demo vendor"]
        self.assertEqual((row["active"], row["last_bill_date"], row["lines_with_gst"], row["gstin"]), ("no", None, 0, ""))

    def test_propose_material_phase_from_name_septic_and_history(self):
        rows = {r["name"]: r for r in seeding.material_rows(TODAY)}
        self.assertEqual((rows["Bricks-230 Phase-1"]["phase"], rows["2x6 Septic Tank - Small Phase-1"]["phase"],
                          rows["Patra"]["phase"], rows["White Cement-1 kg Phase-2"]["phase"]), ("p1", "st", "p2", "p2"))
        self.assertEqual((rows["Patra"]["active"], rows["White Cement-1 kg Phase-2"]["active"]), ("yes", "no"))

    def test_propose_avni_vendor_match(self):
        rows = {r["avni_name"]: r for r in seeding.avni_vendor_rows()}
        self.assertEqual(rows["Navkar hardware"]["old_vendor_id"], self.old.navkar.pk)
        self.assertEqual(rows["Navkar hardware"]["seen_in"], "tracking, daily reporting")
        self.assertEqual(rows["Navkar hardware"]["answers"], 1)
        self.assertEqual(rows["Shree Sai Krupa Enterprises"]["old_vendor_id"], self.old.krupa.pk)
        self.assertIsNone(rows["Mr. Shirish Berry"]["old_vendor_id"])

    def test_propose_avni_vendor_names_coded_answers_by_their_alias(self):
        rows = {r["avni_name"]: r for r in seeding.avni_vendor_rows()}
        self.assertNotIn("a1c65e87-51e4-4684-9e99-98fa6c7fee50", rows)
        self.assertEqual((rows["Shree Sai Kripa Enterprises"]["answers"], rows["Shree Sai Kripa Enterprises"]["old_vendor_id"]),
                         (2, self.old.krupa.pk))

    def test_propose_avni_vendor_ok_only_for_exact_matches(self):
        rows = {r["avni_name"]: r for r in seeding.avni_vendor_rows()}
        self.assertEqual((rows["Navkar hardware"]["ok"], rows["Shree Sai Kripa Enterprises"]["ok"], rows["Mr. Shirish Berry"]["ok"]),
                         ("yes", "yes", ""))

    def test_sure_needs_a_close_unique_match_of_a_real_name(self):
        self.assertEqual([seeding.sure(name, score) for name, score in (
            ("Shree Sai Kripa Enterprises", 0.92), ("Shree Sai Enterprises", 0.76), ("Shree Sai Shradha Building Material", 0.88),
            ("A B", 0.95), ("Mudra Hardware", 0.96))], ["yes", "", "", "", "yes"])

    def test_propose_material_flags_look_alike_names(self):
        rows = {r["name"]: r for r in seeding.material_rows(TODAY)}
        self.assertEqual(rows["Cement-4 Bags Phase-1"]["looks_like"], "Cement 2 Phase-1")
        self.assertEqual(rows["Cement 2 Phase-1"]["looks_like"], "Cement-4 Bags Phase-1")
        self.assertEqual(rows["White Cement-1 kg Phase-2"]["looks_like"], "")

    def test_propose_rate_lists_other_rates_of_the_month(self):
        rows = {r["material_name"]: r for r in seeding.rate_rows(TODAY)}
        septic = rows["2x6 Septic Tank - Small Phase-1"]
        self.assertEqual((septic["rate"], septic["taken_from"], septic["other_rates_in_month"]),
                         (D("4200.0"), "Oct 2026", "4000.0 @ 0.0%"))
        self.assertEqual(rows["Bricks-230 Phase-1"]["other_rates_in_month"], "")

    def test_propose_avni_sponsor_match(self):
        rows = {r["avni_name"]: r for r in seeding.avni_sponsor_rows()}
        self.assertEqual(rows["HDFCLife"]["sponsor_id"], self.old.hdfc.pk)
        self.assertIsNone(rows["SA Funds"]["sponsor_id"])

    def test_propose_counts(self):
        rows = {r["question"]: r for r in seeding.count_rows(TODAY)}
        self.assertEqual(rows["Number of bricks given"]["old_material_id"], self.old.bricks.pk)
        self.assertEqual(rows["Number of cement bags given"]["old_material_id"], self.old.cement.pk)
        self.assertIsNone(rows["Number of fine sand bags given"]["old_material_id"])

    def test_propose_rate_takes_november_then_its_run(self):
        row = [r for r in seeding.rate_rows(TODAY) if r["material_name"] == "Bricks-230 Phase-1"][0]
        self.assertEqual((row["rate"], row["gst_percent"], row["valid_from"], row["bills_at_this_rate"], row["taken_from"]),
                         (D("8.5"), D("5.0"), DAY(2026, 9, 1), 2, "Nov 2026"))

    def test_propose_rate_prefers_november_over_october(self):
        row = [r for r in seeding.rate_rows(TODAY) if r["material_name"] == "Cement-4 Bags Phase-1"][0]
        self.assertEqual((row["rate"], row["valid_from"], row["bills_at_this_rate"], row["taken_from"]),
                         (D("340.0"), DAY(2026, 11, 1), 1, "Nov 2026"))

    def test_propose_rate_ok_only_when_nothing_needs_a_look(self):
        rows = {r["material_name"]: r for r in seeding.rate_rows(TODAY)}
        self.assertEqual((rows["Bricks-230 Phase-1"]["ok"], rows["Bricks-230 Phase-1"]["check"]), ("yes", ""))
        self.assertEqual((rows["Patra"]["ok"], rows["Patra"]["check"]), ("", "rate from older bills"))
        self.assertEqual(rows["2x6 Septic Tank - Small Phase-1"]["check"], "other rates billed that month")
        self.assertEqual((rows["Cement-4 Bags Phase-1"]["ok"], rows["Cement-4 Bags Phase-1"]["check"]), ("yes", ""))

    def test_propose_rate_flags_a_jump_and_a_rate_equal_to_another_material(self):
        self.old.line(self.old.navkar, "N8", DAY(2026, 9, 1), self.old.white, 35.0, 0.0, 1, "2")
        self.old.line(self.old.navkar, "N9", DAY(2026, 11, 2), self.old.white, 80.0, 0.0, 1, "2")
        rows = {(r["vendor_name"], r["material_name"]): r for r in seeding.rate_rows(TODAY)}
        check = rows[("Navkar Hardware and Trading", "White Cement-1 kg Phase-2")]["check"]
        self.assertIn("up 129% on the rate before", check)
        self.assertIn("same rate as P-Trap Phase-2", check)

    def test_propose_same_rate_flagged_only_on_a_rate_that_changed(self):
        self.old.line(self.old.krupa, "K8", DAY(2026, 11, 2), self.old.white, 8.5, 5.0, 1, "2")
        rows = {r["material_name"]: r for r in seeding.rate_rows(TODAY) if r["vendor_name"].startswith("Shree")}
        self.assertEqual(rows["White Cement-1 kg Phase-2"]["check"], "")
        self.assertEqual(rows["Bricks-230 Phase-1"]["check"], "same rate as White Cement-1 kg Phase-2")

    def test_propose_rate_rounds_float_rates_to_the_rate_card(self):
        self.old.line(self.old.navkar, "N7", DAY(2026, 11, 5), self.old.patra, 25 / 3, 0.0, 1 / 3, "2")
        row = {r["material_name"]: r for r in seeding.rate_rows(TODAY)}["Patra"]
        self.assertEqual(row["rate"], D("8.3333"))

    def test_propose_rate_falls_back_to_october_then_older(self):
        rows = {r["material_name"]: r for r in seeding.rate_rows(TODAY)}
        self.assertEqual((rows["P-Trap Phase-2"]["rate"], rows["P-Trap Phase-2"]["valid_from"], rows["P-Trap Phase-2"]["taken_from"]),
                         (D("80.0"), DAY(2026, 10, 10), "Oct 2026"))
        self.assertEqual((rows["Patra"]["rate"], rows["Patra"]["taken_from"]), (D("120.0"), "older"))

    def test_propose_kit_excludes_counted_materials_and_repeats_for_each_type(self):
        kits = seeding.kit_rows(TODAY, counted_material_ids={self.old.bricks.pk, self.old.cement.pk})
        trap = [r for r in kits if r["material_name"] == "P-Trap Phase-2"]
        self.assertEqual({r["kit_type"] for r in trap}, {"A", "B", "C", "D"})
        self.assertEqual({(r["phase"], r["qty_per_house"], r["valid_from"]) for r in trap}, {("p2", D("1.0"), DAY(2026, 12, 1))})
        self.assertEqual(trap[0]["based_on"], "3 lines, 100% at this quantity")
        self.assertFalse([r for r in kits if r["material_name"] == "Bricks-230 Phase-1"])
        self.assertEqual({r["phase"] for r in kits if r["material_name"].startswith("2x6")}, {"st"})

    def test_propose_cities(self):
        self.assertEqual(seeding.city_rows(), [{"city": "Navi Mumbai", "stage": "", "challan_from": DAY(2026, 12, 1)}])

    def test_propose_writes_every_sheet(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = str(Path(folder) / "proposal.xlsx")
        call_command("seed_invoices", "--propose", path, "--today", "2026-12-18")
        book = openpyxl.load_workbook(path)
        self.assertEqual(book.sheetnames, ["Read me"] + [name for name, columns in seeding.SHEETS])
        for name, columns in seeding.SHEETS:
            self.assertEqual([cell.value for cell in book[name][1]], list(columns), name)
