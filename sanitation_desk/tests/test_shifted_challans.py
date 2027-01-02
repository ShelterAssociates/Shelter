"""Shifted houses: the original challan gets the house the material went to, or a plain reason why a person must look.

The copy is written from the same records the fake AVNI serves, through the sync's own writer, so what a test proposes
from the copy and what the save reads live are two views of one thing, as in production.
"""

import copy
import json
from datetime import date
from io import StringIO
from unittest import mock

import requests
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TestCase, override_settings

from avni import paths
from avni.models import AvniFormQuestion
from avni.tests.support import located, make_city, make_slum
from invoices.models import Invoice, InvoiceHouse, InvoiceLine
from invoices.tests.support import make_material, make_vendor
from mastersheet.models import Invoice as OldInvoice, InvoiceItems, MaterialType, ToiletConstruction, Vendor as OldVendor
from notification.models import JobRequest
from sanitation_desk.models import ChangeSet, RecordChange, ShiftedChallan
from sanitation_desk.services import copy_sync, live, register, register_rules, safe_write, shifted_challans, slum_view
from sanitation_desk.tests import support
from sanitation_desk.tests.test_safe_write import LiveApi

ORIGINAL, SHIFTED_ON = "2026-11-26", "2026-12-26"
GIVER, RECEIVER, NEIGHBOUR = "hh-43", "hh-161", "hh-50"
LINE = "House 43 changed to 161: Phase 1 material shifted on 26-12-2026"


class StampingApi(LiveApi):
    """Gives every save its own, later stamp, as AVNI does; the copy only takes a record whose stamp moved."""

    saves = 0

    def stamp(self, day):
        self.saves += 1
        return "{}T10:{:02d}:{:02d}.000Z".format(day, self.saves // 60, self.saves % 60)

    def patch(self, path, body, timeout=None):
        answer = super().patch(path, body, timeout)
        self.routes[path]["audit"]["Last modified at"] = self.stamp("2026-12-28")
        return answer


@override_settings(SANITATION_DESK_WRITES_ENABLED=True, SHIFTED_CHALLANS_AUTOMATIC=False, SHIFTED_CHALLANS_USER="")
class ShiftCase(TestCase):
    """House 43 gave its Phase 1 (challan 366 of 26-11-2026, with house 50) to house 161 on 26-12-2026."""

    def setUp(self):
        form = support.make_register_form()
        AvniFormQuestion.objects.filter(form=form, uuid="q8").update(question_name=register.COMMENTS, concept_name=register.COMMENTS)
        self.city = make_city("Thane")
        self.slum = located(make_slum(self.city))
        self.user = User.objects.create(username="data", is_superuser=True)
        self.challans, self.api = [], StampingApi({})
        for uuid, number in ((GIVER, "0043"), (RECEIVER, "161"), (NEIGHBOUR, "50")):
            self.house(uuid, number)
        self.gives()
        self.receives()
        self.entry(NEIGHBOUR, day=ORIGINAL)
        self.challan()

    # .. AVNI ..

    def house(self, uuid, number, **kwargs):
        self.api.routes[paths.subject(uuid)] = support.household(uuid, number, enrolments=("enr-" + uuid,), **kwargs)
        self.api.routes[paths.program_enrolment("enr-" + uuid)] = support.enrolment("enr-" + uuid, encounters=())

    def entry(self, house, uuid=None, phase="Phase 1", day=ORIGINAL, items=("Bricks", "Cement"), when="2026-12-26T06:00:00.000Z",
              status="Under construction", extra=None):
        uuid = uuid or "trk-" + house
        observations = {register.STATUS: status, register.GIVEN: [phase], register.PHASE_DATE[phase]: day}
        if register.items_concept(phase):
            observations[register.items_concept(phase)] = list(items)
        observations.update(extra or {})
        record = support.tracking(uuid, when=when)
        record.update({"observations": {name: value for name, value in observations.items() if value is not None},
                       "Subject ID": house, "Subject type": "Household", "Enrolment ID": "enr-" + house})
        record["audit"]["Last modified at"] = self.api.stamp("2026-12-26")
        self.api.routes[paths.program_encounter(uuid)] = record
        listed = self.api.routes[paths.program_enrolment("enr-" + house)]["encounters"]
        if uuid not in listed:
            listed.append(uuid)
        return record

    def gives(self, to=(RECEIVER,), giver=GIVER, phase="Phase 1", on=SHIFTED_ON, where=register.WITHIN_SLUM, extra=None, **kwargs):
        return self.entry(giver, phase=phase, extra=dict({register.IS_SHIFTED: where, register.SHIFTED_ON: on,
                                                          register.SHIFTED_TO[phase]: list(to) or None}, **(extra or {})), **kwargs)

    def receives(self, house=RECEIVER, giver=GIVER, number="0043", phase="Phase 1", original=ORIGINAL, on=SHIFTED_ON, extra=None, **kwargs):
        record = {"v": 1, "ph": {phase: {"d": original, "sole": True, "src": [{"u": giver, "n": number, "sd": on}]}}}
        return self.entry(house, phase=phase, extra=dict({register.SHIFTED: json.dumps(record)}, **(extra or {})),
                          **dict({"day": original}, **kwargs))

    def challan(self, uuid="ch-1", number="366", day=ORIGINAL, houses=(GIVER, NEIGHBOUR), materials=("Bricks", "Cement"), comment=None, modified=None, **kwargs):
        record = support.challan(uuid, number, day=day, households=houses, materials=materials,
                                 modified=modified or self.api.stamp("2026-12-01"), **kwargs)
        if comment is not None:
            record["observations"][register.COMMENTS] = comment
        self.api.routes[paths.subject(uuid)] = record
        self.challans = [one for one in self.challans if one["ID"] != uuid] + [record]
        self.api.routes[paths.subjects(register.SUBJECT_TYPE, live.EVERYTHING, support.LOCATION, size=live.PAGE_SIZE)] = support.page(self.challans)
        return record

    def on(self, uuid="ch-1"):
        return self.api.routes[paths.subject(uuid)]["observations"][register.HOUSEHOLDS]

    def comment(self, uuid="ch-1"):
        return self.api.routes[paths.subject(uuid)]["observations"].get(register.COMMENTS)

    def patches(self):
        return [write for write in self.api.writes if write[0] == "PATCH"]

    # .. the copy ..

    def sync(self, order=("subject", "enrolment", "program_encounter")):
        raws = {"subject": [], "enrolment": [], "program_encounter": []}
        for path, raw in self.api.routes.items():
            if not isinstance(raw, dict) or "ID" not in raw:
                continue
            raw = copy.deepcopy(raw)
            if "Encounter type" in raw:
                raws["program_encounter"].append(raw)
            elif "Program" in raw:
                raw.update({"Subject ID": raw["ID"][len("enr-"):], "Subject type": "Household", "Enrolment datetime": "2026-10-01T06:00:00.000Z"})
                raws["enrolment"].append(raw)
            else:
                raws["subject"].append(raw)
        for kind in order:
            result = copy_sync.store(kind, raws[kind], self.api)
            self.assertEqual(result["failed_records"], [])

    def lines(self):
        self.sync()
        return shifted_challans.propose(self.slum)

    def one(self):
        lines = self.lines()
        self.assertEqual(len(lines), 1, [(line["challan_number"], line["reason"]) for line in lines])
        return lines[0]

    def refused(self, *words):
        """The only line is there, cannot be done by button, and says these words."""
        line = self.one()
        for text in words:
            self.assertIn(text, line["reason"])
        self.assertFalse(line["without_doubt"])
        self.assertNotIn("shift", line)
        return line

    def press(self, line=None, user=None):
        line = line or self.one()
        with mock.patch("sanitation_desk.services.challan_io.client", return_value=self.api):
            return shifted_challans.apply(user or self.user, self.slum, line["stamp"], api=self.api)


class ProposalTests(ShiftCase):
    def test_a_shift_both_houses_record_is_proposed(self):
        line = self.one()
        self.assertEqual((line["reason"], line["without_doubt"]), ("", True))
        self.assertEqual((line["challan_uuid"], line["challan_number"], line["challan_day"], line["phase"]), ("ch-1", "366", date(2026, 11, 26), "Phase 1"))
        self.assertEqual((line["giver_number"], line["receivers"], line["shifted_on"]), ("43", [{"uuid": RECEIVER, "number": "161"}], date(2026, 12, 26)))

    def test_a_slum_without_shifts_has_no_lines(self):
        self.entry(GIVER)
        self.entry(RECEIVER)
        self.assertEqual(self.lines(), [])

    def test_the_date_may_differ_by_the_tolerance_and_no_more(self):
        for day in ("2026-11-24", "2026-11-28"):
            self.challan(day=day)
            self.assertEqual(self.one()["reason"], "", day)
        for day in ("2026-11-23", "2026-11-29"):
            self.challan(day=day)
            self.refused("more than 2 days from the original delivery date (26-11-2026)")

    def test_a_phone_day_and_a_console_day_are_the_same_day(self):
        self.challan(day="2026-11-25T18:30:00.000Z")
        self.receives(day="2026-11-25T18:30:00.000Z")
        self.assertEqual(self.one()["reason"], "")

    def test_other_phases_are_not_touched(self):
        self.challan("ch-2", "367", phase="Phase 2", materials=("Pan",))
        self.assertEqual(self.one()["challan_uuid"], "ch-1")

    def test_a_voided_challan_is_not_proposed(self):
        self.challan(voided=True)
        self.assertEqual(self.refused("No challan of Phase 1")["challan_uuid"], "")

    def test_only_the_very_house_counts(self):
        """143, 43A and 430 are other houses, on their own challans of the same day."""
        for uuid, number in (("hh-143", "143"), ("hh-43A", "43A"), ("hh-430", "430")):
            self.house(uuid, number)
            self.entry(uuid)
        self.challan("ch-2", "367", houses=("hh-143", "hh-43A", "hh-430"))
        line = self.one()
        self.assertEqual((line["challan_uuid"], line["giver_number"], line["reason"]), ("ch-1", "43", ""))

    def test_the_door_and_the_tank_have_no_materials_to_compare(self):
        for phase in ("Phase 3 (door)", "Septic tank"):
            self.gives(phase=phase)
            self.receives(phase=phase)
            self.challan(phase=phase, materials=())
            self.assertEqual(self.one()["reason"], "", phase)

    def test_the_same_copy_gives_the_same_lines_whatever_the_order_of_the_sync(self):
        first = self.lines()
        self.sync(order=("subject", "program_encounter", "enrolment"))
        self.assertEqual(shifted_challans.propose(self.slum), first)


class TwoEntriesTests(ShiftCase):
    """Everything the two houses' own entries must agree on."""

    def test_the_receiver_must_name_the_giver(self):
        self.entry(RECEIVER)
        self.refused("House 161's own entry does not say yet that Phase 1 came from house 43")

    def test_the_giver_must_name_the_receiver(self):
        self.entry(GIVER)
        self.refused("House 43's own entry does not say that Phase 1 was shifted to house 161")

    def test_the_giver_naming_another_house(self):
        self.house("hh-162", "162")
        self.entry("hh-162")
        self.gives(to=("hh-162",))
        lines = self.lines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line["reason"] for line in lines))

    def test_material_still_in_the_old_daily_reporting_form(self):
        self.api.routes.pop(paths.program_encounter("trk-" + GIVER))
        self.api.routes[paths.program_enrolment("enr-" + GIVER)]["encounters"] = ["day-43"]
        daily = support.daily_entry("day-43", GIVER)
        daily["Enrolment ID"] = "enr-" + GIVER
        self.api.routes[paths.program_encounter("day-43")] = daily
        self.challans = []
        self.challan(houses=(NEIGHBOUR,))
        line = self.refused("still in the old Daily Reporting form", "No challan of Phase 1 in the Material Delivery Register lists house 43.")
        self.assertEqual((line["giver_number"], line["challan_number"]), ("43", ""))

    def test_a_giver_that_is_no_house_of_the_slum(self):
        self.receives(giver="hh-gone", number="0099")
        self.entry(GIVER)
        self.assertEqual(self.refused("House 99, which gave the material, is not a house of this slum")["giver_number"], "99")

    def test_a_missing_shift_date(self):
        self.gives(on=None)
        self.receives(on=None)
        self.refused("The date the material was shifted is missing.")

    def test_the_givers_date_is_enough_when_the_receiver_has_none(self):
        self.receives(on=None)
        self.assertEqual(self.one()["shifted_on"], date(2026, 12, 26))

    def test_two_different_shift_dates(self):
        self.receives(on="2026-12-20")
        self.refused("do not give the same date for the shift (20-12-2026, 26-12-2026)")

    def test_a_missing_original_date(self):
        self.receives(original=None, day=ORIGINAL)
        self.refused("The original delivery date is missing in the entry of house 161.")

    def test_a_shift_before_the_delivery(self):
        self.gives(on="2026-11-20")
        self.receives(on="2026-11-20")
        self.assertTrue(all(line["reason"] for line in self.lines()))

    def test_the_receivers_own_phase_date_was_corrected(self):
        self.receives(day="2026-11-27")
        self.refused("House 161's own Phase 1 date is not the original delivery date.")

    def test_a_cancelled_receiver(self):
        self.receives(status=register.CANCELLED)
        self.refused("The agreement of house 161 is cancelled.")

    def test_a_receiver_that_shifted_the_phase_on_again(self):
        self.house("hh-200", "200")
        self.receives(house="hh-200", giver=RECEIVER, number="161", on="2026-12-28")
        self.receives(extra={register.IS_SHIFTED: register.WITHIN_SLUM, register.SHIFTED_ON: "2026-12-28",
                             register.SHIFTED_TO["Phase 1"]: ["hh-200"]})
        lines = self.lines()
        first = next(line for line in lines if line["giver_uuid"] == GIVER)
        self.assertIn("House 161 shifted Phase 1 on to another house.", first["reason"])
        self.assertTrue(all(line["reason"] for line in lines))

    def test_a_house_that_shifted_to_itself(self):
        self.gives(to=(GIVER,))
        self.entry(RECEIVER)
        self.refused("shifted the material to itself")

    def test_a_shift_out_of_the_slum_is_listed_without_a_house_to_put(self):
        self.gives(to=(), where=register.OUTSIDE_SLUM)
        self.entry(RECEIVER)
        line = self.refused("went to a house outside this slum")
        self.assertEqual((line["challan_number"], line["receivers"]), ("366", []))

    def test_unreadable_json_is_no_shift_and_no_crash(self):
        for text in ("{", "[]", '{"v":1,"ph":{"Phase 1":"43"}}', '{"v":1,"ph":{"Phase 1":{"src":[null,{"u":5}]}}}'):
            self.receives(extra={register.SHIFTED: text})
            self.refused("does not say yet")


class SeveralHousesTests(ShiftCase):
    def split(self):
        self.house("hh-162", "162")
        self.gives(to=(RECEIVER, "hh-162"))
        self.receives("hh-162")

    def test_a_phase_split_over_two_houses_puts_both_on_the_challan(self):
        self.split()
        line = self.one()
        self.assertEqual((line["reason"], [house["number"] for house in line["receivers"]]), ("", ["161", "162"]))
        self.assertEqual(self.press(line)["state"], "verified")
        self.assertEqual(self.on(), [NEIGHBOUR, RECEIVER, "hh-162"])
        self.assertIn("House 43 changed to 161 and 162", self.comment())

    def test_one_of_two_houses_not_opened_yet_holds_both(self):
        self.split()
        self.entry("hh-162")
        self.refused("House 162's own entry does not say yet")

    def test_the_same_phase_from_two_givers(self):
        """161 got half from 43 and half from 44: each giver's challan is its own line, and the second one waits."""
        self.house("hh-44", "44")
        self.gives(giver="hh-44")
        sources = [{"u": GIVER, "n": "0043", "sd": SHIFTED_ON}, {"u": "hh-44", "n": "44", "sd": SHIFTED_ON}]
        self.receives(extra={register.SHIFTED: json.dumps({"v": 1, "ph": {"Phase 1": {"d": ORIGINAL, "src": sources}}})})
        self.challan("ch-2", "367", houses=("hh-44",))
        lines = self.lines()
        self.assertEqual([(line["giver_number"], line["reason"]) for line in lines], [("43", ""), ("44", "")])
        self.assertEqual(self.press(lines[0])["state"], "verified")
        self.assertIn("House 161 is already in challan 366", self.one()["reason"])


class ChallanDoubtTests(ShiftCase):
    def test_the_receiver_already_on_the_challan_only_takes_the_giver_off(self):
        self.challan(houses=(GIVER, RECEIVER))
        line = self.one()
        self.assertEqual((line["reason"], line["without_doubt"]), ("", False))
        self.assertEqual(self.press(line)["state"], "verified")
        self.assertEqual(self.on(), [RECEIVER])

    def test_the_receiver_on_another_challan_for_that_material(self):
        self.challan("ch-2", "367", houses=(RECEIVER,), day="2026-11-27")
        self.refused("House 161 is already in challan 367 for Bricks, Cement.")

    def test_the_receiver_on_another_challan_for_other_material(self):
        self.challan("ch-2", "367", houses=(RECEIVER,), materials=("Sanala",))
        self.assertEqual(self.one()["reason"], "")

    def test_the_giver_on_two_challans_of_the_phase_for_the_same_material(self):
        self.challan("ch-2", "367")
        lines = self.lines()
        self.assertEqual([line["challan_number"] for line in lines], ["366", "367"])
        for line in lines:
            self.assertIn("House 43 is on more than one challan of Phase 1 for the same material.", line["reason"])

    def test_the_giver_on_two_challans_with_different_material(self):
        """Phase 1 came in two loads: both went along."""
        self.challan(materials=("Bricks",))
        self.challan("ch-2", "367", materials=("Cement",), day="2026-11-27")
        lines = self.lines()
        self.assertEqual([(line["challan_number"], line["reason"]) for line in lines], [("366", ""), ("367", "")])
        for line in lines:
            self.press(line)
        self.assertEqual((self.on(), self.on("ch-2")), ([NEIGHBOUR, RECEIVER], [NEIGHBOUR, RECEIVER]))
        self.assertEqual(shifted_challans.propose(self.slum), [])

    def started_again(self, materials=("Bricks", "Cement")):
        self.gives(uuid="trk-old", when="2026-12-26T06:00:00.000Z")
        self.entry(GIVER, day="2026-12-28", when="2026-12-28T06:00:00.000Z")
        self.challan("ch-new", "400", day="2026-12-28", houses=(GIVER,), materials=materials)

    def test_a_giver_that_started_again_with_its_own_new_challan_is_for_a_person(self):
        """The form refuses the receiving house on the original challan then, so the phone could not save that challan."""
        self.started_again()
        line = self.refused("The form would refuse this challan after the change: house 161, Phase 1 came by shifting")
        self.assertEqual(line["challan_number"], "366")
        with self.assertRaises(safe_write.Refused):
            self.press(line)
        self.assertEqual(self.patches(), [])

    def test_a_new_challan_for_other_materials_does_not_stand_in_the_way(self):
        self.started_again(materials=("Sanala",))
        self.assertEqual(self.press(self.one())["state"], "verified")
        self.assertEqual(self.on("ch-new"), [GIVER])
        self.assertEqual(shifted_challans.propose(self.slum), [])

    def test_a_new_challan_that_only_avni_has_stops_the_change(self):
        line = self.one()
        self.challan("ch-new", "400", day="2026-12-28", houses=(GIVER,))
        result = self.press(line)
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("came by shifting", result["message"])
        self.assertEqual(self.patches(), [])

    def test_only_the_new_challan_lists_the_giver(self):
        self.challans = []
        self.challan("ch-new", "400", day="2026-12-28", houses=(GIVER,))
        self.api.routes.pop(paths.subject("ch-1"))
        self.assertEqual(self.refused("a later one is its own new material")["challan_uuid"], "")

    def test_a_challan_without_a_date_or_materials(self):
        self.challan(day=None, materials=())
        self.refused("The challan has no delivery date.", "The challan has no materials recorded.")

    def test_material_the_receiver_does_not_have(self):
        self.challan(materials=("Bricks", "Cement", "Sanala"))
        self.refused("The challan has Sanala, which the entry of house 161 does not have.")


class BillTests(ShiftCase):
    def setUp(self):
        super().setUp()
        self.bricks = make_material()

    def bill(self, status="entered", **changes):
        invoice = Invoice.objects.create(vendor=make_vendor(self.city, "Krupa"), bill_number="B-7", bill_date=date(2026, 12, 1),
                                         status=status, created_by=self.user, modified_by=self.user)
        return InvoiceLine.objects.create(invoice=invoice, slum=self.slum, material=self.bricks, phase="p1", source="challan",
                                          rate=1, gst_percent=0, **changes)

    def billed_house(self, line, number, phase="p1"):
        return InvoiceHouse.objects.create(line=line, slum=self.slum, household_number=number, material=self.bricks, phase=phase,
                                           quantity=1, qty_source="kit")

    def test_a_bill_on_the_challan_does_not_stop_it_because_the_bill_follows(self):
        self.billed_house(self.bill(challan_uuid="ch-1", challan_number="366"), "43")
        for status in ("draft", "entered", "paid", "cancelled"):
            Invoice.objects.update(status=status)
            self.assertEqual(self.one()["reason"], "", status)

    def test_the_bill_names_the_new_house_as_soon_as_the_challan_does(self):
        row = self.billed_house(self.bill(challan_uuid="ch-1", challan_number="366", challan_date=date(2026, 11, 26)), "43")
        self.assertEqual(self.press()["state"], "verified")
        row.refresh_from_db()
        self.assertEqual((row.household_number, row.shifted_from), ("161", "43"))

    def test_a_bill_stops_a_shift_it_does_not_follow(self):
        self.billed_house(self.bill(challan_uuid="ch-1", challan_number="366"), "43")
        for first_day in (None, "2027-01-01"):
            with override_settings(SHIFTED_BILLS_FROM=first_day):
                self.refused("Bill B-7 (Krupa) holds this challan.")

    def test_a_bill_for_the_house_and_phase_without_a_challan(self):
        self.billed_house(self.bill(), "0043")
        self.assertEqual(self.one()["reason"], "")
        with override_settings(SHIFTED_BILLS_FROM=None):
            self.refused("Bill B-7 (Krupa) holds Phase 1 of house 43.")

    def test_a_bill_that_was_changed_for_this_shift(self):
        row = self.billed_house(self.bill(), "161")
        InvoiceHouse.objects.filter(pk=row.pk).update(shifted_from="43")
        self.assertEqual(self.one()["reason"], "")

    def test_a_bill_for_the_receiver(self):
        self.billed_house(self.bill(), "161")
        self.refused("Bill B-7 (Krupa) holds Phase 1 of house 161.")

    def test_a_bill_for_another_phase_or_house_or_challan_does_not(self):
        line = self.bill()
        self.billed_house(line, "43", phase="p2")
        self.billed_house(line, "143")
        InvoiceHouse.objects.create(line=InvoiceLine.objects.create(
            invoice=line.invoice, slum=self.slum, material=self.bricks, phase="p1", source="challan", rate=1, gst_percent=0,
            challan_uuid="ch-new"), slum=self.slum, household_number="43", material=self.bricks, phase="p1", quantity=1, qty_source="kit")
        self.assertEqual(self.one()["reason"], "")

    def old_bill(self, **changes):
        vendor = OldVendor.objects.create(name="Krupa", city=self.city)
        old = OldInvoice.objects.create(vendor=vendor, invoice_number="55", invoice_date=date(2026, 12, 1), created_by=self.user,
                                        modified_by=self.user, **changes)
        kind = MaterialType.objects.create(name="Bricks", display_flag=True, display_order=1)
        return InvoiceItems.objects.create(invoice=old, material_type=kind, slum=self.slum, phase="1", household_numbers=["143", "0043"],
                                           quantity=1, rate=1, created_by=self.user, modified_by=self.user)

    def test_the_old_screen(self):
        item = self.old_bill(challan_number="12")
        self.refused("Bill 55 (Krupa) of the old screen lists house 43 for this phase.")
        copied = Invoice.objects.create(vendor=make_vendor(self.city, "Krupa"), bill_number="55", bill_date=date(2026, 12, 1), status="entered",
                                        source="copied", old_invoice=item.invoice, old_id=item.invoice_id, created_by=self.user, modified_by=self.user)
        self.assertEqual(self.one()["reason"], "", "its copy on the new page follows the shift, and the old bill with it")
        copied.delete()
        for houses, phase in ((["143", "43A"], "1"), (["43"], "2")):
            item.household_numbers, item.phase = houses, phase
            item.save()
            self.assertEqual(self.one()["reason"], "")
        item.phase = None
        item.save()
        self.refused("Bill 55 (Krupa) of the old screen lists house 43 without a phase.")

    def test_the_old_screen_naming_the_challan(self):
        item = self.old_bill(challan_number="12, 0366")
        item.household_numbers = ["143"]
        item.save()
        self.refused("Bill 55 (Krupa) of the old screen names this challan.")


class ApplyTests(ShiftCase):
    def test_the_giver_comes_off_the_receiver_goes_on_and_the_comment_says_so(self):
        result = self.press()
        self.assertEqual((result["state"], result["message"]), ("verified", ""))
        self.assertEqual(self.patches(), [("PATCH", paths.subject("ch-1"), {"Subject type": register.SUBJECT_TYPE, "observations": {
            register.HOUSEHOLDS: [NEIGHBOUR, RECEIVER], register.COMMENTS: LINE}})])
        change = ChangeSet.objects.get()
        self.assertEqual((change.user, change.reason_category, change.reason, change.source), (self.user, "shifted", LINE, "challan"))
        self.assertEqual(shifted_challans.propose(self.slum), [])
        self.assertFalse(ShiftedChallan.objects.exists())

    def test_the_line_goes_under_a_long_comment_which_stays_whole(self):
        long = "Bricks counted twice.\n" + "x" * 5000
        self.challan(comment=long)
        self.press()
        self.assertEqual(self.comment(), long + "\n" + LINE)

    def test_pressing_twice_changes_once(self):
        line = self.one()
        self.press(line)
        with self.assertRaises(safe_write.Refused) as refused:
            self.press(line)
        self.assertTrue(refused.exception.redo)
        self.assertEqual(len(self.patches()), 1)

    def test_two_people_at_once_change_it_once(self):
        """The second press comes while the first is between its review and its write."""
        line, second, real = self.one(), [], safe_write.confirm

        def confirm(*args, **kwargs):
            if not second:
                second.append(None)
                second[0] = self.press(line)
            return real(*args, **kwargs)

        with mock.patch("sanitation_desk.services.shifted_challans.safe_write.confirm", side_effect=confirm):
            first = self.press(line)
        self.assertEqual(second[0]["state"], "verified")
        self.assertNotEqual(first["state"], "verified")
        self.assertEqual(len(self.patches()), 1)
        self.assertEqual(self.comment(), LINE)

    def test_a_challan_changed_on_a_phone_meanwhile(self):
        line = self.one()
        record = self.api.routes[paths.subject("ch-1")]
        record["observations"][register.HOUSEHOLDS] = [GIVER]
        record["audit"].update({"Last modified at": "2026-12-20T05:00:00.000Z", "Last modified by": "asha@shelter"})
        result = self.press(line)
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("changed in AVNI after the list was made (asha@shelter", result["message"])
        self.assertEqual(self.patches(), [])

    def test_a_challan_voided_meanwhile(self):
        line = self.one()
        self.api.routes[paths.subject("ch-1")]["Voided"] = True
        self.assertEqual(self.press(line)["state"], "not_applied")
        self.assertEqual(self.patches(), [])

    def test_a_shift_corrected_in_avni_that_the_copy_does_not_know_yet(self):
        line = self.one()
        for change in (self.gives, self.receives):
            saved = copy.deepcopy(self.api.routes)
            change(on="2026-12-24")
            result = self.press(line)
            self.assertEqual(result["state"], "not_applied")
            self.assertIn("no longer records this shift", result["message"])
            self.api.routes.clear(); self.api.routes.update(saved)
        self.assertEqual(self.patches(), [])
        self.assertEqual(JobRequest.objects.get().params["subject_ids"], [GIVER, RECEIVER])      # the copy is brought up to date

    def test_the_receiver_put_on_another_challan_meanwhile(self):
        line = self.one()
        self.challan("ch-2", "367", houses=(RECEIVER,))
        result = self.press(line)
        self.assertEqual(result["state"], "not_applied")
        self.assertIn("367", result["message"])
        self.assertEqual(self.patches(), [])

    def test_a_challan_changed_in_the_last_day_waits_for_a_person(self):
        from django.utils import timezone
        self.challan(modified=timezone.now().strftime("%Y-%m-%dT%H:%M:%S.000Z"))
        result = self.press()
        self.assertEqual(result["state"], "not_applied")
        self.assertEqual(self.patches(), [])

    def test_writes_off_is_a_dry_run(self):
        with override_settings(SANITATION_DESK_WRITES_ENABLED=False):
            self.assertEqual(self.press()["state"], "dry_run")
        self.assertEqual(self.patches(), [])
        self.assertEqual(self.on(), [GIVER, NEIGHBOUR])

    def test_a_user_who_may_not_save_is_refused_before_anything(self):
        reader = User.objects.create(username="reader")
        line = self.one()
        self.api.calls.clear()
        with self.assertRaises(safe_write.Refused):
            self.press(line, user=reader)
        self.assertEqual(self.api.calls, [])

    def test_a_line_with_a_reason_cannot_be_forced(self):
        self.challan("ch-2", "367")
        line = self.lines()[0]
        with self.assertRaises(safe_write.Refused):
            self.press(line)
        self.assertEqual(self.patches(), [])

    def test_the_frozen_write_offs_are_not_touched(self):
        for number in ("50", "43"):       # another house of the challan, whose change goes on; then the giving house, which stops it
            ToiletConstruction.objects.filter(household_number=number).delete()      # the row the sync made
            row = ToiletConstruction.objects.create(slum=self.slum, household_number=number, status="7", comment="Written off")
            before = ToiletConstruction.objects.filter(pk=row.pk).values().get()
            if number == "50":
                self.assertEqual(self.press()["state"], "verified")
                self.challan()
            else:
                self.refused("House 43 is written off in the mastersheet.")
            self.assertEqual(ToiletConstruction.objects.filter(pk=row.pk).values().get(), before)


class UndoAndCorrectionTests(ShiftCase):
    def undo(self):
        source, item = safe_write.revert_item(RecordChange.objects.latest("id"))
        self.assertEqual(source, "challan")
        with mock.patch("sanitation_desk.services.challan_io.client", return_value=self.api):
            review = safe_write.preview(self.user, self.slum, source, [item], api=self.api)
            keys = [warning["key"] for record in review["records"] for warning in record["warnings"]]
            return safe_write.confirm(self.user, review["token"], keys, "undo", "The shift was entered wrong.", api=self.api)

    def test_undo_restores_the_houses_and_the_comment(self):
        for comment in (None, "Bricks counted twice."):
            with self.subTest(comment=comment), transaction.atomic():
                self.challan(comment=comment)
                self.press()
                self.undo()
                self.assertEqual((sorted(self.on()), self.comment()), (sorted([GIVER, NEIGHBOUR]), comment))
                transaction.set_rollback(True)

    def test_a_change_that_was_undone_is_not_done_again(self):
        self.press()
        self.undo()
        line = self.refused("has been changed back since")
        self.assertTrue(line["change_set_id"])

    def test_a_shift_removed_after_the_change_is_listed_not_reversed(self):
        self.press()
        self.entry(GIVER)
        self.entry(RECEIVER)
        line = self.refused("The shift was corrected after this challan was changed")
        self.assertEqual(line["change_set_id"], ChangeSet.objects.get().pk)
        self.assertEqual(len(self.patches()), 1)
        self.assertEqual(self.on(), [NEIGHBOUR, RECEIVER])

    def test_a_shift_corrected_to_another_house_after_the_change(self):
        self.press()
        self.house("hh-162", "162")
        self.gives(to=("hh-162",))
        self.entry(RECEIVER)
        self.receives("hh-162")
        lines = self.lines()
        self.assertTrue(lines and all(line["reason"] for line in lines))
        self.assertTrue(any("was corrected" in line["reason"] for line in lines))


class StoredListTests(ShiftCase):
    def test_running_it_twice_gives_the_same_list(self):
        self.sync()
        self.assertEqual(shifted_challans.refresh(), 1)
        first = list(ShiftedChallan.objects.values_list("stamp", "reason", "giver_number"))
        self.assertEqual(shifted_challans.refresh(), 1)
        self.assertEqual(list(ShiftedChallan.objects.values_list("stamp", "reason", "giver_number")), first)

    def test_a_slum_whose_shift_is_gone_loses_its_line(self):
        self.sync()
        shifted_challans.refresh()
        self.entry(GIVER)
        self.entry(RECEIVER)
        self.sync()
        shifted_challans.refresh()
        self.assertFalse(ShiftedChallan.objects.exists())

    def test_one_slum_that_fails_does_not_stop_the_others(self):
        self.sync()
        shifted_challans.refresh()
        with mock.patch("sanitation_desk.services.shifted_challans.propose", side_effect=RuntimeError("odd data")), \
                self.assertLogs("sanitation_desk.services.shifted_challans", "ERROR"):
            shifted_challans.refresh()
        self.assertEqual(ShiftedChallan.objects.count(), 1)      # the old lines stay

    def test_slums_without_a_shift_are_not_read(self):
        self.entry(GIVER)
        self.entry(RECEIVER)
        self.sync()
        with self.assertNumQueries(3):
            self.assertEqual(list(shifted_challans.slums_to_read()), [])


class AutomaticTests(ShiftCase):
    def after_sync(self):
        self.sync()
        with mock.patch("sanitation_desk.services.challan_io.client", return_value=self.api), \
                mock.patch("sanitation_desk.services.safe_write.client", return_value=self.api):
            return shifted_challans.after_sync()

    def test_it_is_off_by_default_and_only_lists(self):
        from django.conf import settings
        from shelter import settings as shipped
        self.assertIs(shipped.SHIFTED_CHALLANS_AUTOMATIC, False)
        self.assertIs(settings.SHIFTED_CHALLANS_AUTOMATIC, False)
        self.after_sync()
        self.assertEqual((self.patches(), ShiftedChallan.objects.count()), ([], 1))

    @override_settings(SHIFTED_CHALLANS_AUTOMATIC=True, SHIFTED_CHALLANS_USER="data")
    def test_switched_on_it_changes_what_is_without_doubt_as_the_named_user(self):
        self.after_sync()
        self.assertEqual(self.on(), [NEIGHBOUR, RECEIVER])
        self.assertEqual(ChangeSet.objects.get().user, self.user)
        self.after_sync()
        self.assertEqual(len(self.patches()), 1)

    @override_settings(SHIFTED_CHALLANS_AUTOMATIC=True, SHIFTED_CHALLANS_USER="data")
    def test_a_line_a_person_should_press_is_left(self):
        self.challan(houses=(GIVER, RECEIVER))
        self.after_sync()
        self.assertEqual(self.patches(), [])

    @override_settings(SHIFTED_CHALLANS_AUTOMATIC=True, SHIFTED_CHALLANS_USER="data", SANITATION_DESK_WRITES_ENABLED=False)
    def test_without_the_desks_write_switch_nothing_happens(self):
        self.after_sync()
        self.assertFalse(ChangeSet.objects.exists())

    def test_without_a_user_who_may_save_nothing_happens(self):
        User.objects.create(username="reader")
        for name in ("", "nobody", "reader"):
            with override_settings(SHIFTED_CHALLANS_AUTOMATIC=True, SHIFTED_CHALLANS_USER=name), \
                    self.assertLogs("sanitation_desk.services.shifted_challans", "ERROR"):
                self.after_sync()
        self.assertEqual(self.patches(), [])

    def test_it_stops_when_avni_does_not_answer(self):
        self.sync()
        shifted_challans.refresh()
        with mock.patch("sanitation_desk.services.shifted_challans.apply", side_effect=requests.exceptions.ConnectionError()):
            self.assertEqual(shifted_challans.apply_certain(self.user, api=self.api), {"stopped": 1})


class CommandTests(ShiftCase):
    def run_command(self, *args):
        out = StringIO()
        with mock.patch("sanitation_desk.services.challan_io.client", return_value=self.api), \
                mock.patch("sanitation_desk.services.safe_write.client", return_value=self.api):
            call_command("shifted_challans", *args, stdout=out)
        return out.getvalue()

    def test_list_prints_and_writes_nothing(self):
        self.sync()
        text = self.run_command("--list")
        self.assertIn("challan 366 of 26-11-2026 | Phase 1 | 43 -> 161 | shifted 26-12-2026 | can be changed", text)
        self.assertIn("1 line, 1 can be changed.", text)
        self.assertFalse(ShiftedChallan.objects.exists())

    def test_apply_needs_a_user_who_may_save(self):
        for args in ((), ("--user", "nobody")):
            with self.assertRaises(CommandError):
                self.run_command("--apply", *args)

    def test_apply_changes_as_that_user(self):
        self.sync()
        text = self.run_command("--apply", "--user", "data")
        self.assertIn("verified: 1", text)
        self.assertEqual(self.on(), [NEIGHBOUR, RECEIVER])

    @override_settings(SANITATION_DESK_WRITES_ENABLED=False)
    def test_apply_with_writes_off_says_so(self):
        self.sync()
        self.assertIn("Dry run", self.run_command("--apply", "--user", "data"))
        self.assertEqual(self.patches(), [])


class DeskAttentionTests(ShiftCase):
    """The slum page after the change: nothing to complain about on the challan that was put right."""

    def test_the_new_house_on_the_original_challan_needs_no_attention(self):
        self.press()
        self.sync()
        row = slum_view.challan_rows(self.slum)["rows"][0]
        self.assertNotIn("came by shifting", json.dumps(row))

    def test_beside_the_giver_it_is_right_too_since_the_form_of_december_31(self):
        self.challan(houses=(GIVER, RECEIVER))
        self.sync()
        self.assertNotIn("came by shifting", json.dumps(slum_view.challan_rows(self.slum)["rows"][0], default=str))

    def test_the_giver_is_not_missing_a_challan(self):
        self.press()
        self.sync()
        self.assertNotIn(GIVER, json.dumps(slum_view.missing_challans(self.slum, slum_view.copy_challans(self.slum)), default=str))

    def test_went_by_shifting(self):
        base = {register.GIVEN: ["Phase 1"], register.IS_SHIFTED: register.WITHIN_SLUM, register.SHIFTED_TO["Phase 1"]: [RECEIVER]}
        self.assertTrue(register_rules.went_by_shifting(base, "Phase 1"))
        self.assertFalse(register_rules.went_by_shifting(base, "Phase 2"))
        self.assertFalse(register_rules.went_by_shifting(dict(base, **{register.IS_SHIFTED: "No"}), "Phase 1"))
        self.assertTrue(register_rules.went_by_shifting({register.GIVEN: ["Phase 1"], register.IS_SHIFTED: register.OUTSIDE_SLUM}, "Phase 1"))
