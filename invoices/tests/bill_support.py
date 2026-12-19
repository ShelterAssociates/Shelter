"""A city ready to bill: challan 123 (Phase 1, houses 415 and 416) for Krupa, challan 124 (Phase 2, house 415) for Navkar."""

from invoices.tests.avni_support import DAY, AvniCase
from verification.models import CitySetting as VerificationSetting

BILL_DAY = DAY(2026, 12, 10)


class BillCase(AvniCase):
    def setUp(self):
        super().setUp()
        VerificationSetting.objects.create(city=self.city, verify_from=DAY(2026, 12, 1))
        self.household("hh-1", "415")
        self.household("hh-2", "416")
        self.tracking("hh-1", bricks=230, cement=4, p2_vendors=("Navkar hardware",), p2_day=DAY(2026, 12, 7))
        self.tracking("hh-2", bricks=200, cement=3, kit="Type B - 2 walls and 1 door wall")
        self.challan("ch-1", "123", ["hh-1", "hh-2"])
        self.challan("ch-2", "124", ["hh-1"], phase="Phase 2", day=DAY(2026, 12, 7))
        for challan in ("ch-1", "ch-2"):
            self.paper("challan", challan)
        for house, number in (("hh-1", "415"), ("hh-2", "416")):
            self.paper("challan_house", "ch-1", house, number=number)
            self.paper("agreement", house, house, number=number)
        self.paper("challan_house", "ch-2", "hh-1", number="415")

    def form(self, vendor=None, groups=None, **fields):
        """What the invoice page sends: the paper's fields and the chosen groups, nothing else."""
        data = {"vendor": (vendor or self.vendor).id, "bill_number": "SK/412", "bill_date": "2026-12-10",
                "bill_total": "", "transport": "0", "loading": "0", "groups": groups or [{"challan": "ch-1"}],
                "reasons": {}, "sponsor_projects": {}, "version": 0}
        data.update(fields)
        return data
