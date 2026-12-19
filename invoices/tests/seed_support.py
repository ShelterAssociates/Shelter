"""Old bills and cached AVNI questions, shaped the way the old admin and the form cache store them."""

from avni.models import AvniForm, AvniFormQuestion
from invoices.tests.support import DAY, NOW, make_city, make_slum, make_user
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems, MaterialType
from mastersheet.models import Vendor as OldVendor
from sponsor.models import Sponsor
from survey.models import Answer, Concept, ConceptAlias, Record

TODAY = DAY(2026, 12, 18)


class OldBills:
    """Two vendors with bills, one never billed, and the AVNI questions of the tracking form."""

    def __init__(self):
        self.user = make_user("sunita", "Account")
        self.city = make_city("Navi Mumbai")
        self.thane = make_city("Thane")
        self.slum = make_slum(self.city)
        self.krupa = OldVendor.objects.create(name="Shree Sai Krupa Enterprises", gst_number="27AGQPD9105P1ZT", city=self.city)
        self.navkar = OldVendor.objects.create(name="Navkar Hardware and Trading", gst_number="27AOXPP3224N1Z5", city=self.city)
        self.demo = OldVendor.objects.create(name="Demo vendor", gst_number="65151", city=self.city)
        self.bricks = self.material("Bricks-230 Phase-1", 1)
        self.septic = self.material("2x6 Septic Tank - Small Phase-1", 2)
        self.patra = self.material("Patra", 3)
        self.trap = self.material("P-Trap Phase-2", 4)
        self.cement = self.material("Cement-4 Bags Phase-1", 5)
        self.cement2 = self.material("Cement 2 Phase-1", 6)
        self.white = self.material("White Cement-1 kg Phase-2", 7)
        self.line(self.krupa, "K1", DAY(2026, 5, 1), self.bricks, 8.0, 5.0, 180, "1")
        self.line(self.krupa, "K2", DAY(2026, 9, 1), self.bricks, 8.5, 5.0, 180, "1")
        self.line(self.krupa, "K3", DAY(2026, 11, 1), self.bricks, 8.5, 5.0, 150, "1")
        self.line(self.krupa, "K0", DAY(2026, 10, 15), self.cement, 330.0, 18.0, 4, "1")
        self.line(self.krupa, "K3", DAY(2026, 11, 1), self.cement, 340.0, 18.0, 4, "1")
        self.line(self.navkar, "N1", DAY(2026, 6, 1), self.trap, 75.0, 0.0, 1, "2")
        self.line(self.navkar, "N2", DAY(2026, 10, 10), self.trap, 80.0, 0.0, 1, "2")
        self.line(self.navkar, "N3", DAY(2026, 10, 20), self.trap, 80.0, 0.0, 1, "2")
        self.line(self.navkar, "N4", DAY(2025, 3, 1), self.patra, 120.0, 0.0, 2, "2")
        self.line(self.navkar, "N5", DAY(2026, 10, 20), self.septic, 4000.0, 0.0, 1, "1")
        self.line(self.navkar, "N6", DAY(2026, 10, 25), self.septic, 4200.0, 0.0, 1, "1")
        form = AvniForm.objects.create(uuid="form-tracking", name="Toilet Material & Construction Tracking",
                                       form_type="ProgramEncounter")
        self.question(form, "Phase 1 vendors", ["Shree Sai Krupa Enterprises", "Navkar hardware", "Mr. Shirish Berry"])
        self.question(form, "Select Sponsor Details", ["HDFCLife", "SA Funds"])
        for name in ("Number of bricks given", "Number of cement bags given", "Number of fine sand bags given"):
            self.question(form, name, None)
        self.hdfc = Sponsor.objects.create(organization_name="HDFC Life", address="Mumbai", user=self.user)
        daily = Record.objects.create(
            provider="avni", kind="program_encounter", external_id="daily-1", subject_external_id="hh-1",
            subject_type="Household", encounter_type="Daily Reporting", slum=self.slum, city=self.city,
            record_datetime=NOW, created_at=NOW, last_modified_at=NOW, created_by="x", last_modified_by="x")
        question = Concept.objects.create(key="vendor-nmmc-bricks", name="Vendor name for NMMC for Bricks")
        answer = Concept.objects.create(key="navkar-hardware", name="Navkar hardware")
        Answer.objects.create(record=daily, question=question, answer=answer, value_text="navkar-hardware")
        code = "a1c65e87-51e4-4684-9e99-98fa6c7fee50"
        stand_in = Concept.objects.create(key=code.replace("-", "_"), name=code)
        named = Concept.objects.create(key="shree_sai_kripa", name="Shree Sai Kripa Enterprises")
        ConceptAlias.objects.create(concept=named, provider="avni", external_id=code, external_name=named.name)
        for times in range(2):
            Answer.objects.create(record=daily, question=question, answer=stand_in, value_text=code, position=times + 1)

    def material(self, name, order):
        return MaterialType.objects.create(name=name, display_flag=True, display_order=order)

    def line(self, vendor, number, day, material, rate, tax, quantity, phase):
        self.houses = getattr(self, "houses", 0) + 2
        houses = [str(self.houses - 1), str(self.houses)]
        bill, created = OldInvoice.objects.get_or_create(
            vendor=vendor, invoice_number=number,
            defaults={"invoice_date": day, "created_by": self.user, "modified_by": self.user})
        return InvoiceItems.objects.create(
            invoice=bill, material_type=material, slum=self.slum, household_numbers=houses, phase=phase,
            quantity=quantity, unit="3", rate=rate, tax=tax, created_by=self.user, modified_by=self.user)

    def question(self, form, name, answers):
        AvniFormQuestion.objects.create(form=form, uuid="q-" + name, question_name=name, concept_name=name,
                                        data_type="Coded" if answers else "Numeric", is_multi_select=bool(answers),
                                        answers=answers)
