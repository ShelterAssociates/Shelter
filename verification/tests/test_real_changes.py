"""A form saved again counts only for what really changed in it, whichever form it is."""

import datetime

from django.urls import reverse

from survey.models import Record
from verification.models import AGREEMENT, CHALLAN, FACTSHEET, MONITORING, REJECTED, SENT_AGAIN, Gap, Item
from verification.services import decide, facts, mail, monitoring, present
from verification.tests.support import DAY, NOW, Case, moment, monitoring_visit

LATER = NOW + datetime.timedelta(days=2)


class RealChangeCase(Case):
    def setUp(self):
        super().setUp()
        self.household()

    def saved(self, record, when):
        Record.objects.filter(pk=record.pk).update(last_modified_at=when)

    def open_gap(self, phase="p3"):
        return Gap.objects.filter(kind="no_monitoring", phase=phase, closed_on=None).first()


class MonitoringChangeTests(RealChangeCase):
    def setUp(self):
        super().setUp()
        self.toilet(p1=DAY(2026, 12, 3), p3=DAY(2026, 12, 9))

    def ticked_early(self):
        """The door ticked on 5 Dec, before it was given on 9 Dec, and read that way by the sync."""
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase", "3rd phase"))
        self.refresh()
        self.assertIsNotNone(self.open_gap())
        return visit

    def test_saved_again_with_nothing_changed_does_not_count_and_says_so(self):
        visit = self.ticked_early()
        self.saved(visit, moment(DAY(2026, 12, 12)))
        self.refresh()
        gap = self.open_gap()
        self.assertEqual(present.gap(gap)["note"], "The monitoring form of 05-12-2026 was saved again on 12-12-2026, but its "
                                                   "ticks, photos and answers did not change")
        found = {row["code"]: row["text"] for row in self.item(MONITORING).findings}
        self.assertIn("nothing in it changed", found["S43"])
        self.assertNotIn("S46", found)

    def test_a_new_photo_or_answer_after_the_phase_was_given_counts(self):
        for question, value, words in ((facts.MONITOR_PHOTO, "https://s3.ap-south-1.amazonaws.com/media/door.jpg", "new photos"),
                                       ("Construction stage ?", "Complete", "answers were changed")):
            with self.subTest(question=question):
                house = "hh-{}".format(len(question) + 100)
                self.household(house, house[3:])
                self.toilet(house, p3=DAY(2026, 12, 9))
                visit = monitoring_visit(self, house=house, day=DAY(2026, 12, 5), phases=("3rd phase",))
                self.refresh()
                self.answer(visit, question, value)
                self.saved(visit, moment(DAY(2026, 12, 12)))
                self.refresh()
                self.assertFalse(Gap.objects.filter(household_uuid=house, kind="no_monitoring", closed_on=None).exists())
                found = {row["code"]: row["text"] for row in self.item(MONITORING, household_uuid=house).findings}
                self.assertIn(words, found["S46"])

    def test_a_change_keeps_counting_on_later_nights_and_after_an_empty_save(self):
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase",))
        self.refresh()
        self.answer(visit, facts.MONITOR_PHASES, "3rd phase")
        self.saved(visit, moment(DAY(2026, 12, 10)))
        for day in (10, 10, 14):
            self.saved(visit, moment(DAY(2026, 12, day)))
            self.refresh()
            self.assertIsNone(self.open_gap(), day)

    def test_a_change_made_before_the_phase_was_given_does_not_count_after_an_empty_save(self):
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase",))
        self.refresh()
        self.answer(visit, facts.MONITOR_PHASES, "3rd phase")
        self.saved(visit, moment(DAY(2026, 12, 7)))
        self.refresh()
        self.saved(visit, moment(DAY(2026, 12, 12)))
        self.refresh()
        self.assertIsNotNone(self.open_gap())

    def test_updated_but_the_phase_is_not_ticked_says_so(self):
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase",))
        self.refresh()
        self.saved(visit, moment(DAY(2026, 12, 12)))
        self.refresh()
        self.client.force_login(self.data)
        html = self.client.get(reverse("verification:missing"), {"kind": "no_monitoring"}).content.decode("utf-8")
        self.assertIn("was updated on 12-12-2026, but this phase is not ticked in it", html)
        rows = mail.todo_rows("Thane", [], mail.gap_groups(self.city.id))
        self.assertTrue(any("this phase is not ticked in it" in row[3] and "टिक केलेला नाही" in row[4] for row in rows))

    def test_visits_read_before_changes_were_kept_use_their_history(self):
        """On the server: the visit arrived without the door and was then updated, before this rule existed."""
        early = datetime.datetime(2026, 12, 6, 22, 0, tzinfo=NOW.tzinfo)
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("1st phase",))
        self.refresh(early)
        self.answer(visit, facts.MONITOR_PHASES, "3rd phase")
        self.saved(visit, moment(DAY(2026, 12, 10)))
        self.refresh()
        item = self.item(MONITORING)
        info = {key: value for key, value in item.info.items() if key != "known"}
        Item.objects.filter(pk=item.pk).update(info=info)
        self.refresh()
        self.assertIsNone(self.open_gap())
        self.assertEqual(self.item(MONITORING).info["known"]["ticks"]["p3"], "2026-12-10")

    def test_an_old_visit_ticked_early_with_a_history_from_before_is_not_accepted(self):
        early = datetime.datetime(2026, 12, 6, 22, 0, tzinfo=NOW.tzinfo)
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=("3rd phase",))
        self.refresh(early)
        item = self.item(MONITORING)
        Item.objects.filter(pk=item.pk).update(info={key: value for key, value in item.info.items() if key != "known"})
        self.saved(visit, moment(DAY(2026, 12, 12)))
        self.refresh()
        self.assertIsNotNone(self.open_gap())

    def test_the_mastersheet_agrees(self):
        from mastersheet.sheet import monitoring as sheet

        visit = self.ticked_early()
        self.saved(visit, moment(DAY(2026, 12, 12)))
        self.refresh()
        seen = sheet.visits_by_house(self.slum.id)["42"]
        self.assertEqual(sheet.phase_status("p3", DAY(2026, 12, 9), False, seen)[0], sheet.DUE)


class SentBackTests(RealChangeCase):
    """Every kind of paper: sent back, then saved again with and without a change."""

    def setUp(self):
        super().setUp()
        self.papers = {
            AGREEMENT: self.toilet(p1=DAY(2026, 12, 5)), CHALLAN: self.challan(), FACTSHEET: self.factsheet(),
            MONITORING: monitoring_visit(self),
        }
        self.photo = {AGREEMENT: "Photo of Agreement - Front", CHALLAN: facts.CHALLAN_PHOTO, FACTSHEET: "Family Photo",
                      MONITORING: facts.MONITOR_PHOTO}
        self.refresh()
        for kind in self.papers:
            item = self.item(kind)
            decide.reject(self.data, item.pk, item.fingerprint, item.step_order, comment="The photo is not clear")
        Item.objects.update(rejected_on=NOW)
        Item.objects.exclude(status=REJECTED).update(rejected_on=None)

    def test_saved_again_with_nothing_changed_stays_sent_back_and_tells_everyone(self):
        for record in self.papers.values():
            self.saved(record, LATER)
        self.refresh(LATER)
        for kind in self.papers:
            item = self.item(kind)
            self.assertEqual(item.status, REJECTED, kind)
            self.assertEqual(present.item(item, self.data)["saved_again"], "20-12-2026 10:00", kind)
        rejected = mail.rejected_rows(self.city.id)
        self.assertEqual({row["saved_again"] for row in rejected}, {"20-12-2026"})
        for row in mail.todo_rows("Thane", rejected, []):
            self.assertIn("You saved it on 20-12-2026, but what is checked did not change", row[3])
        self.client.force_login(self.data)
        for page in (reverse("verification:tasks") + "?tab=sent_back", reverse("verification:household", args=[self.slum.id, "42"])):
            self.assertIn("nothing that is checked changed", self.client.get(page).content.decode("utf-8"), page)

    def test_a_new_photo_comes_back_as_a_re_check(self):
        for kind, record in self.papers.items():
            self.replace(record, self.photo[kind], "https://s3.ap-south-1.amazonaws.com/media/new-{}.jpg".format(kind))
            self.saved(record, LATER)
        self.refresh(LATER)
        for kind in self.papers:
            item = self.item(kind)
            self.assertEqual(item.status, SENT_AGAIN, kind)
            self.assertEqual(present.item(item, self.data)["saved_again"], "", kind)

    def test_not_saved_again_says_nothing(self):
        self.refresh(LATER)
        for kind in self.papers:
            self.assertEqual(present.item(self.item(kind), self.data)["saved_again"], "", kind)


class TwoEntriesTests(RealChangeCase):
    """A house with two entries of a form: the older one updated later is not read, so the checker is told."""

    def older(self, build, when):
        record = build()
        Record.objects.filter(pk=record.pk).update(record_datetime=when)
        return record

    def test_an_older_toilet_form_updated_later_is_pointed_out_only_when_it_differs(self):
        old = self.older(lambda: self.toilet(uuid="old", p1=DAY(2026, 12, 5)), moment(DAY(2026, 12, 2)))
        self.saved(old, moment(DAY(2026, 12, 2)))
        self.toilet(uuid="new", p1=DAY(2026, 12, 5))
        self.refresh()
        self.assertNotIn("S25", self.codes(self.item(AGREEMENT)))
        self.saved(old, LATER)
        self.refresh()
        self.assertNotIn("S25", self.codes(self.item(AGREEMENT)), "saved again, same dates")
        self.answer(old, facts.PHASE_DATES["p3"], "2026-12-15", DAY(2026, 12, 15))
        self.refresh()
        text = [row["text"] for row in self.item(AGREEMENT).findings if row["code"] == "S25"][0]
        self.assertIn("Another Tracking form of this house (dated 02-12-2026) was updated on 20-12-2026", text)
        self.assertIn("Phase 3 (door) date", text)

    def test_an_older_factsheet_updated_later_is_pointed_out(self):
        self.toilet()
        old = self.factsheet()
        Record.objects.filter(pk=old.pk).update(external_id="ff-old", record_datetime=moment(DAY(2026, 12, 2)))
        self.factsheet()
        self.saved(old, LATER)
        self.refresh()
        self.assertNotIn("S35", self.codes(self.item(FACTSHEET)))
        self.replace(old, "Family Photo", "https://s3.ap-south-1.amazonaws.com/media/better.jpg")
        self.refresh()
        self.assertIn("S35", self.codes(self.item(FACTSHEET)))


class ExportNoteTests(RealChangeCase):
    def test_the_excel_carries_the_note(self):
        from verification.services import missing

        self.toilet(p3=DAY(2026, 12, 9))
        visit = monitoring_visit(self, day=DAY(2026, 12, 5), phases=())
        self.refresh()
        self.saved(visit, moment(DAY(2026, 12, 12)))
        self.refresh()
        rows = list(missing.missing_lines(missing.missing_households(Gap.objects.filter(kind="no_monitoring"))))
        self.assertIn("this phase is not ticked in it", rows[0][6])
        self.assertEqual(monitoring.by_household(self.slum.id, DAY(2026, 12, 1))["hh-42"]["p3"]["state"], "missing")
