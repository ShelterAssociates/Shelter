import datetime
import io
from decimal import Decimal as D

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from invoices import bills, rate_upload
from invoices.models import Material, SetupChange, Vendor, VendorRate
from invoices.tests.test_dashboard import TODAY, DashboardCase

HEADER = list(rate_upload.COLUMNS)


def workbook(rows, header=HEADER):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Rates"
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()


def upload(rows, name="rates.xlsx", header=HEADER):
    return SimpleUploadedFile(name, workbook(rows, header),
                              content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class FormatTests(DashboardCase):
    def test_the_format_has_the_rates_in_use_and_reads_back_as_no_change(self):
        name, data = rate_upload.template(self.vendor, TODAY)
        self.assertTrue(name.startswith("rates-shree-sai-krupa-enterprises-"))
        book = openpyxl.load_workbook(io.BytesIO(data))
        self.assertEqual(book.sheetnames, ["Rates", "Read me", "Materials"])
        rows = rate_upload.read(io.BytesIO(data))
        self.assertEqual({row["material"] for row in rows}, {self.bricks.name, self.cement.name, self.pan.name})
        plan = rate_upload.check(self.vendor, rows, TODAY)
        self.assertEqual({entry["action"] for entry in plan}, {"same"})


class CheckTests(DashboardCase):
    def plan(self, rows, vendor=None):
        return rate_upload.check(vendor or self.vendor, rate_upload.read(io.BytesIO(workbook(rows))), TODAY)

    def test_what_each_row_does(self):
        plan = self.plan([
            ["Cement-4 Bags Phase-1", "Phase 1", "", 374, None, 18, "15-12-2026"],
            ["Door frame", "Phase 3", "Nos", None, 1180, 18, None],
            ["Bricks-230 Phase-1", "", "", 8.5, None, 5, None],
        ])
        cement, door, bricks = plan
        self.assertEqual((cement["action"], cement["version"], cement["change"], cement["big"]), ("new_version", 2, D("10.0"), True))
        self.assertEqual((door["action"], door["rate"], door["since"], door["phase_name"]), ("new_material", D("1000.0000"), TODAY, "Phase 3 (door)"))
        self.assertEqual(bricks["action"], "same")

    def test_problems(self):
        plan = self.plan([
            ["Door frame", "", "", 100, None, 18, None],
            ["Cement-4 Bags Phase-1", "Phase 9", "", 300, None, 18, None],
            ["Pan (16\"X20\") Phase-2", "", "", 300, 350, 18, None],
            ["Pan (16\"X20\") Phase-2", "", "", 300, None, 17, None],
            ["Pan (16\"X20\") Phase-2", "", "", 300, None, 18, "31-02-2026"],
            ["Bricks-230 Phase-1", "", "", 9, None, 5, None],
            ["Bricks-230 Phase-1", "", "", 10, None, 5, None],
        ])
        problems = [entry["problem"] for entry in plan]
        self.assertIn("give its Phase and Unit", problems[0])
        self.assertIn("Phase 9", problems[1])
        self.assertIn("one of the two", problems[2])
        self.assertIn("GST % must be one of", problems[3])
        self.assertIn("not a date", problems[4])
        self.assertEqual(problems[5], "")
        self.assertIn("Same material and day as row 7", problems[6])

    def test_no_gst_vendor_and_switched_off_material(self):
        Material.objects.filter(pk=self.trap.pk).update(is_active=False)
        plan = self.plan([["Pan (16\"X20\") Phase-2", "", "", 600, None, 18, None], ["P-Trap Phase-2", "", "", 90, None, None, None]],
                         vendor=self.navkar)
        self.assertIn("No GST added", plan[0]["problem"])
        self.assertIn("switched off under Materials", plan[1]["problem"])

    def test_bad_files(self):
        for rows, header, words in (([["x"]], ["Material", "Rate"], "has no column"), ([], HEADER, "no rows")):
            with self.assertRaises(bills.Refused) as refused:
                rate_upload.read(io.BytesIO(workbook(rows, header)))
            self.assertIn(words, refused.exception.message)
        with self.assertRaises(bills.Refused):
            rate_upload.read(io.BytesIO(b"not a workbook"))
        with self.assertRaises(bills.Refused) as refused:
            rate_upload.read(io.BytesIO(workbook([["Bricks", "", "", 1, None, 5, None]] * (rate_upload.MAX_ROWS + 1))))
        self.assertIn("At most", refused.exception.message)


class SaveTests(DashboardCase):
    def rows(self, rows):
        return rate_upload.read(io.BytesIO(workbook(rows)))

    def test_saves_everything_or_nothing(self):
        good = [["Cement-4 Bags Phase-1", "", "", 374, None, 18, None], ["Door frame", "Phase 3", "Nos", 1000, None, 18, None],
                ["Door frame", "Phase 3", "Nos", 1100, None, 18, "30-12-2026"]]
        with self.assertRaises(bills.Refused):
            rate_upload.save(self.accounts, self.vendor, self.rows(good + [["Nothing", "", "", 1, None, 18, None]]), TODAY)
        self.assertFalse(Material.objects.filter(name="Door frame").exists())
        added, same = rate_upload.save(self.accounts, self.vendor, self.rows(good + [["Pan (16\"X20\") Phase-2", "", "", 500, None, 18, None]]), TODAY)
        self.assertEqual((added, same), (3, 1))
        door = Material.objects.get(name="Door frame")
        self.assertEqual(door.phase, "p3")
        self.assertEqual(VendorRate.objects.filter(vendor=self.vendor, material=door).count(), 2)
        self.assertEqual(VendorRate.on(self.vendor, self.cement, datetime.date.today()).rate, D("374"))
        self.assertTrue(SetupChange.objects.filter(kind="material", label="Door frame").exists())


class PageTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts)
        self.url = reverse("invoices:rates_vendor", args=[self.vendor.pk])

    def test_upload_check_and_save(self):
        page = self.client.get(self.url)
        self.assertContains(page, "Many materials? Download the Excel")
        self.assertContains(page, "What goes in the file?")
        fmt = self.client.get(reverse("invoices:rates_format", args=[self.vendor.pk]))
        self.assertEqual(fmt["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.client.post(self.url, {"action": "upload", "file": upload([["Cement-4 Bags Phase-1", "", "", 374, None, 18, None]])})
        page = self.client.get(self.url)
        self.assertContains(page, "Check before saving: rates.xlsx")
        self.assertContains(page, "New version v2")
        self.assertContains(page, "▲ 10.0%")
        self.client.post(self.url, {"action": "upload_save"})
        self.assertEqual(VendorRate.on(self.vendor, self.cement, datetime.date.today()).rate, D("374"))
        self.assertNotContains(self.client.get(self.url), "Check before saving")

    def test_a_file_with_a_problem_cannot_be_saved(self):
        self.client.post(self.url, {"action": "upload", "file": upload([["Nothing", "", "", 1, None, 18, None]])})
        page = self.client.get(self.url)
        self.assertContains(page, "1 row with a problem")
        self.assertNotContains(page, 'value="upload_save"')
        self.client.post(self.url, {"action": "upload_save"})
        self.assertFalse(Material.objects.filter(name="Nothing").exists())
        self.client.post(self.url, {"action": "upload_cancel"})
        self.assertNotContains(self.client.get(self.url), "Check before saving")

    def test_only_xlsx(self):
        response = self.client.post(self.url, {"action": "upload", "file": SimpleUploadedFile("rates.csv", b"a,b")}, follow=True)
        self.assertContains(response, "Only .xls and .xlsx")
        response = self.client.post(self.url, {"action": "upload", "file": SimpleUploadedFile(
            "rates.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 100)}, follow=True)
        self.assertContains(response, "Save the file as .xlsx")

    def test_a_new_vendor_lands_on_its_rates_with_the_upload_popup(self):
        response = self.client.post(reverse("invoices:vendors") + "?city={}".format(self.city.id),
                                    {"name": "Om Traders", "gst_mode": "added"})
        vendor = Vendor.objects.get(name="Om Traders")
        self.assertRedirects(response, reverse("invoices:rates_vendor", args=[vendor.pk]) + "?added=1", fetch_redirect_response=False)
        page = self.client.get(reverse("invoices:rates_vendor", args=[vendor.pk]), {"added": "1"})
        self.assertContains(page, "Om Traders is added. Now its materials and rates")
        self.assertContains(page, 'id="rt-file-popup"')
