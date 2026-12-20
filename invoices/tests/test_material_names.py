from io import StringIO

from django.core.management import call_command
from django.urls import reverse
from django.test import SimpleTestCase, TestCase

from invoices import api, rate_upload, seeding, setup
from invoices.models import AvniCount, Material, SetupChange, Vendor, VendorRate
from invoices.tests.support import DAY, make_city, make_user
from mastersheet.models import MaterialType


class TidyNameTests(SimpleTestCase):
    def test_counts_and_phase_are_dropped_sizes_kept(self):
        for name, tidy in (("Bricks-230 Phase-1", "Bricks"), ("Cement-4 Bags Phase-1", "Cement"), ("Sand Phase-1", "Sand"),
                           ("Sanla/Wall Putty/Neeru Phase-1", "Sanla/Wall Putty/Neeru"), ("Tiles 12x12 Phase2", "Tiles 12x12"),
                           ('Pan (16"X20") Phase-2', 'Pan (16"X20")'), ("White Cement-1 kg Phase-2", "White Cement (1 kg)"),
                           ("Solvent/ Solution-100 ml Phase-2", "Solvent/Solution (100 ml)"), ("Door Phase-3", "Door"),
                           ('4"Pipe (10 FT) Phase-2', '4"Pipe (10 FT)'), ("Bricks 2 Phase 1", "Bricks 2"),
                           ("Hardware extra-2", "Hardware extra-2"), ("2x6 Septic Tank - Small Phase-1", "2x6 Septic Tank - Small"),
                           ("Ready-mix Plaster", "Ready-mix Plaster")):
            self.assertEqual(seeding.tidy_name(name), tidy, name)


class TidyMaterialsTests(TestCase):
    def setUp(self):
        self.admin = make_user("admin", superuser=True)
        self.bricks = self.material("Bricks-230 Phase-1")
        self.cement = self.material("Cement-4 Bags Phase-1")
        self.old_cement = self.material("Cement Phase-1", active=False)

    def material(self, name, active=True, phase="p1"):
        old = MaterialType.objects.create(name=name, display_flag=True, display_order=0)
        return Material.objects.create(name=name, phase=phase, is_active=active, old_material=old)

    def test_names_are_tidied_logged_and_a_second_run_changes_nothing(self):
        renamed = setup.tidy_material_names(self.admin)
        self.assertIn(("Bricks-230 Phase-1", "Bricks"), renamed)
        self.assertEqual(Material.objects.get(pk=self.bricks.pk).name, "Bricks")
        self.assertTrue(SetupChange.objects.filter(kind="material", object_id=self.bricks.pk, before="Bricks-230 Phase-1",
                                                   after="Bricks").exists())
        self.assertEqual(setup.tidy_material_names(self.admin), [])

    def test_a_switched_off_twin_is_marked_old(self):
        setup.tidy_material_names(self.admin)
        self.assertEqual(Material.objects.get(pk=self.cement.pk).name, "Cement")
        self.assertEqual(Material.objects.get(pk=self.old_cement.pk).name, "Cement (old)")

    def test_the_twin_in_use_keeps_the_name(self):
        Material.objects.filter(pk=self.cement.pk).update(is_active=False)
        Material.objects.filter(pk=self.old_cement.pk).update(is_active=True)
        AvniCount.objects.create(question="Number of cement bags given", material=self.old_cement)
        setup.tidy_material_names(self.admin)
        self.assertEqual(Material.objects.get(pk=self.old_cement.pk).name, "Cement")
        self.assertEqual(Material.objects.get(pk=self.cement.pk).name, "Cement (old)")

    def test_an_excel_with_the_old_name_finds_the_material(self):
        city = make_city("Navi Mumbai")
        vendor = Vendor.objects.create(name="Om Traders", city=city, gst_mode="none")
        setup.tidy_material_names(self.admin)
        row = {"row": 2, "material": "Bricks-230 Phase-1", "phase": "", "unit": "", "rate": "8.5", "price": "", "gst": "",
               "from": ""}
        found = rate_upload.plan_row(vendor, row, DAY(2026, 12, 20))
        self.assertEqual((found["material"], found["new"]), (Material.objects.get(pk=self.bricks.pk), None))
        self.assertFalse(VendorRate.objects.exists())

    def test_the_seed_command_prints_each_rename(self):
        out = StringIO()
        call_command("seed_invoices", "--tidy-names", stdout=out)
        self.assertIn("Bricks-230 Phase-1 -> Bricks", out.getvalue())


class CaseOnLineTests(SimpleTestCase):
    def house(self, number, kit):
        return {"uuid": str(number), "number": str(number), "quantity": 1, "qty_source": "avni", "kit_type": kit,
                "shifted_from": "", "sponsor": None, "avni_sponsor": "", "sponsor_projects": [], "sponsor_project": None,
                "eligible": True, "missing_papers": []}

    def test_phase_1_houses_are_grouped_by_case(self):
        self.assertEqual(api.cases([self.house(849, "B"), self.house(415, "A"), self.house(12, "B"), self.house(7, "")], "p1"),
                         [["Case 1", ["415"]], ["Case 2", ["12", "849"]], ["Case not set", ["7"]]])

    def test_no_case_on_other_phases_or_without_kit_types(self):
        self.assertEqual(api.cases([self.house(415, "A")], "p2"), [])
        self.assertEqual(api.cases([self.house(415, "")], "p1"), [])


class SeveralCountQuestionsTests(TestCase):
    def setUp(self):
        self.admin = make_user("admin", superuser=True)
        self.sand = Material.objects.create(name="Sand", phase="p1", unit="3")
        self.bricks = Material.objects.create(name="Bricks", phase="p1", unit="3")
        for question in ("Number of river sand bags given", "Number of sand bags given"):
            AvniCount.objects.create(question=question, material=self.sand)
        AvniCount.objects.create(question="Number of bricks given", material=self.bricks)
        self.client.force_login(self.admin)

    def post(self, *questions, unit="2"):
        return self.client.post(reverse("invoices:material", args=[self.sand.pk]), {
            "name": "Sand", "phase": "p1", "unit": unit, "display_order": "0", "is_active": "on",
            "count_question": list(questions)})

    def questions(self):
        return sorted(AvniCount.objects.filter(material=self.sand).values_list("question", flat=True))

    def test_the_unit_changes_and_both_questions_stay(self):
        page = self.post("Number of river sand bags given", "Number of sand bags given")
        self.assertEqual(page.status_code, 302)
        self.assertEqual(Material.objects.get(pk=self.sand.pk).get_unit_display(), "Bags")
        self.assertEqual(self.questions(), ["Number of river sand bags given", "Number of sand bags given"])

    def test_an_untick_takes_one_question_off(self):
        self.post("Number of sand bags given")
        self.assertEqual(self.questions(), ["Number of sand bags given"])

    def test_a_question_of_another_material_is_refused_not_a_crash(self):
        page = self.post("Number of sand bags given", "Number of bricks given")
        self.assertIn(page.status_code, (200, 302))
        self.assertEqual(AvniCount.objects.get(question="Number of bricks given").material, self.bricks)
        self.assertEqual(Material.objects.get(pk=self.sand.pk).unit, "3")

    def test_the_edit_page_ticks_every_question(self):
        page = self.client.get(reverse("invoices:material", args=[self.sand.pk]))
        self.assertContains(page, 'value="Number of river sand bags given" checked')
        self.assertContains(page, 'value="Number of sand bags given" checked')
