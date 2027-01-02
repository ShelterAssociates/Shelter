"""Download Excel on the Missing page: what the filters show, every page of it, for the user's cities only."""

import html
import io

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from notification.models import EmailPurpose
from notification.services import routine
from verification.models import Gap, GapNote, Item, OPEN_STATUSES
from verification.tests.qa_support import Base
from verification.services import decide, present
from verification.tests.support import DAY, make_city, make_slum


class ExportCase(Base):
    def setUp(self):
        super().setUp()
        Gap.objects.all().delete()
        self.quiet = make_slum(self.city, name="Quiet Nagar", code="QN1")
        self.gap("no_challan", "42", "p3", detail={"given": "2026-12-09"})
        self.gap("no_challan", "42", "p1")
        self.gap("no_photo", "7", "p1", slum=self.quiet)

    def gap(self, kind, house, phase="", slum=None, city=None, **fields):
        return Gap.objects.create(kind=kind, slum=slum or self.slum, city=city or self.city, household_number=house,
                                  phase=phase, **fields)

    def book(self, **query):
        response = self.client.get(reverse("verification:missing"), dict(query, format="xlsx"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        self.assertIn(".xlsx", response["Content-Disposition"])
        return load_workbook(io.BytesIO(response.content))

    def lines(self, **query):
        return [list(row) for row in self.book(**query).worksheets[0].iter_rows(min_row=2, values_only=True)]

    def shown(self, **query):
        rows = self.client.get(reverse("verification:missing"), query).context["pager"].paginator.object_list
        return sorted((row["slum"].name, row["house"], gap["kind_name"], gap["phase_name"]) for row in rows for gap in row["gaps"])


class MissingExportTests(ExportCase):
    def test_every_filter_gives_the_papers_the_page_shows(self):
        for query in ({}, {"kind": "no_challan"}, {"q": "quiet"}, {"house": "42"}, {"slum": self.quiet.pk},
                      {"city": self.city.pk}, {"city": self.city.pk, "kind": "no_challan", "q": self.slum.name, "house": "42"},
                      {"kind": "no_factsheet"}, {"city": "abc", "slum": "²"}):
            with self.subTest(query=query):
                exported = sorted((row[0], row[2], row[3], row[4] or "") for row in self.lines(**query))
                self.assertEqual(exported, self.shown(**query))
        self.assertEqual(len(self.lines(kind="no_challan")), 2)
        self.assertEqual(self.lines(kind="no_factsheet"), [])

    def test_a_line_says_what_where_since_when_and_what_to_do(self):
        row = [row for row in self.lines(house="42") if row[5]][0]
        self.assertEqual(row[:6], [self.slum.name, "Thane", "42", "Material given, no challan", "Phase 3 (door)", "09-12-2026"])
        self.assertIn("Upload the challan", row[6])
        self.assertEqual(row[8], 0)

    def test_every_page_is_in_the_file(self):
        for number in range(100, 230):
            self.gap("no_challan", str(number), "p2")
        page = self.client.get(reverse("verification:missing"), {"kind": "no_challan", "page": 2})
        self.assertGreater(page.context["pager"].paginator.num_pages, 1)
        self.assertEqual(len(self.lines(kind="no_challan", page=2)), page.context["missing_total"])

    def test_to_check_is_exported_with_its_filters(self):
        self.assertEqual(len(self.lines(view="check")), Item.objects.filter(status__in=OPEN_STATUSES).count())
        self.assertGreater(len(self.lines(view="check", house="42")), 0)
        self.assertEqual(self.lines(view="check", q="quiet"), [])

    def test_the_filters_are_written_in_the_file(self):
        used = dict(self.book(city=self.city.pk, kind="no_challan", house="42")["Filters used"].iter_rows(min_row=2, values_only=True))
        self.assertEqual((used["City"], used["What is missing"], used["House"], used["Papers"]),
                         ("Thane", "Material given, no challan", "42", 2))
        used = dict(self.book(slum=self.quiet.pk)["Filters used"].iter_rows(min_row=2, values_only=True))
        self.assertEqual(used["Slum"], "Quiet Nagar")

    def test_other_cities_and_closed_gaps_stay_out(self):
        pune = make_city("Pune")
        self.gap("no_challan", "9", "p1", slum=make_slum(pune, name="Far Nagar", code="FN1"), city=pune)
        self.gap("no_challan", "8", "p1", closed_on=timezone.now(), closed_as="corrected")
        self.as_user(self.user("reader", "Thane"))
        self.assertEqual({row[2] for row in self.lines()}, {"42", "7"})
        self.assertEqual(self.lines(city=pune.pk), [])

    def test_text_that_looks_like_a_formula_or_holds_control_characters_is_safe(self):
        self.gap("no_challan", "=1+1", "p1")
        self.gap("no_challan", "5\x0b", "p1")
        houses = {row[2] for row in self.lines()}
        self.assertTrue({"'=1+1", "5"} <= houses, houses)

    def test_the_button_keeps_the_filters_and_signed_out_people_get_nothing(self):
        html = self.client.get(reverse("verification:missing"), {"slum": self.quiet.pk}).content.decode("utf-8")
        self.assertIn('name="format" value="xlsx"', html)
        self.assertIn('name="slum" value="{}"'.format(self.quiet.pk), html)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("verification:missing"), {"format": "xlsx"}).status_code, 302)


class CameInDailyTests(ExportCase):
    """A challan whose photo is in the old Daily Reporting form is shown under its own name, not as missing."""

    NAME = "Challan came in the old Daily Reporting form"

    def setUp(self):
        super().setUp()
        self.daily_house("50", ("p1", "p2"))
        self.daily_house("51", ("p1",))
        self.refresh()

    def test_it_is_marked_and_leaves_the_missing_list_phase_by_phase(self):
        challans = {(row[2], row[4]) for row in self.lines() if row[2] in ("50", "51") and row[3] == "Material given, no challan"}
        self.assertEqual(challans, {("51", "Phase 2")})
        self.assertNotIn(self.NAME, {row[3] for row in self.lines()})
        page = self.client.get(reverse("verification:missing"))
        self.assertContains(page, "3 challans came in the old Daily Reporting form")
        self.assertEqual(page.context["missing_total"], len(self.lines()))
        self.assertEqual(page.context["missing_count"], len({row[2] for row in self.lines()}), "the header counts the same houses")
        tasks = self.client.get(reverse("verification:tasks"), {"tab": "gaps"})
        self.assertNotContains(tasks, self.NAME)
        self.assertEqual(self.client.get(reverse("verification:overview")).status_code, 200)

    def test_the_marked_ones_have_a_list_and_a_file_of_their_own(self):
        row = self.lines(house="50", kind="in_daily")[0]
        self.assertIn("already in Daily Reporting", row[6])
        page = self.client.get(reverse("verification:missing"), {"house": "50", "kind": "in_daily"})
        self.assertContains(page, "<i></i>" + self.NAME)

    def test_each_filter_shows_only_its_own(self):
        self.assertEqual({(row[2], row[4]) for row in self.lines(kind="in_daily")},
                         {("50", "Phase 1"), ("50", "Phase 2"), ("51", "Phase 1")})
        self.assertNotIn("50", {row[2] for row in self.lines(kind="no_challan")})
        self.assertEqual(self.client.get(reverse("verification:missing"), {"kind": "in_daily"}).context["missing_total"], 3)
        used = dict(self.book(kind="in_daily")["Filters used"].iter_rows(min_row=2, values_only=True))
        self.assertEqual(used["What is missing"], self.NAME)

    def test_the_household_file_says_so_and_it_is_still_not_ready(self):
        page = self.client.get(reverse("verification:household", args=[self.slum.pk, "50"]))
        self.assertContains(page, "<i></i>Came in the old form")
        self.assertNotIn("Accept as an exception</button>", page.content.decode("utf-8").split(self.NAME)[1].split("</tr>")[0])
        slum = self.client.get(reverse("verification:slum", args=[self.slum.pk]))
        self.assertContains(slum, "<i></i>Came in the old form", count=3)
        self.assertNotContains(page, "Material given, no challan")
        self.assertFalse(page.context["entry"]["ready"], "nobody has checked that photo")

    def test_it_closes_once_the_register_lists_the_house(self):
        self.challan("ch-50", number="900", houses=("hh-50",))
        self.refresh()
        self.assertEqual({row[4] for row in self.lines(house="50", kind="in_daily")}, {"Phase 2"})

    def move_to_tracking(self):
        self.toilet("hh-50", uuid="tracking-50", p1=DAY(2026, 12, 5), p2=DAY(2026, 12, 9))
        self.refresh()

    def test_after_the_move_to_tracking_it_is_still_known_and_closes_with_the_register(self):
        first = set(Gap.objects.filter(household_uuid="hh-50", kind="no_challan").values_list("pk", flat=True))
        self.move_to_tracking()
        gaps = Gap.objects.filter(household_uuid="hh-50", kind="no_challan")
        self.assertEqual({gap.detail["form"] for gap in gaps}, {"Tracking form"})
        self.assertEqual({row[4] for row in self.lines(house="50", kind="in_daily")}, {"Phase 1", "Phase 2"})
        self.challan("ch-50", number="900", houses=("hh-50",))
        self.challan("ch-51", number="901", phase="Phase 2", day=DAY(2026, 12, 9), houses=("hh-50",))
        self.refresh()
        self.assertEqual(self.lines(house="50", kind="in_daily"), [])
        self.assertEqual(set(gaps.values_list("pk", "closed_as")), {(pk, "corrected") for pk in first})

    def test_an_exception_accepted_before_the_move_stands_after_it(self):
        gap = Gap.objects.get(household_uuid="hh-50", kind="no_challan", phase="p1")
        decide.accept_gap(self.data, gap.pk, "paper_lost", "The paper was lost in the flood")
        self.move_to_tracking()
        self.assertEqual({row[4] for row in self.lines(house="50", kind="in_daily")}, {"Phase 2"})
        self.assertEqual(Gap.objects.filter(household_uuid="hh-50", kind="no_challan", phase="p1").count(), 1)


class NoteTests(ExportCase):
    """A note to the city team on missing papers, from the same bar as accepting them."""

    def note(self, gaps, text="Please ask the vendor for this challan"):
        return self.client.post(reverse("verification:missing_note"), {"gap": [gap.pk for gap in gaps], "reason": text,
                                                                       "back": "view=missing"}, follow=True)

    def test_one_note_on_every_ticked_paper_shows_on_the_page_and_in_the_file(self):
        gaps = list(Gap.objects.filter(household_number="42"))
        page = self.note(gaps, "<b>Ask</b> the vendor")
        self.assertContains(page, "Note saved on {} papers.".format(len(gaps)))
        self.assertContains(page, "Note to the team: &lt;b&gt;Ask&lt;/b&gt; the vendor")
        shown = page.context["pager"].paginator.object_list
        self.assertEqual({note["state"] for row in shown for gap in row["gaps"] for note in gap["team_notes"]},
                         {"goes in the team's next mail"})
        self.assertEqual([row[9] for row in self.lines(house="42")], ["<b>Ask</b> the vendor"] * len(gaps))
        self.assertEqual(Gap.objects.filter(pk__in=[gap.pk for gap in gaps], closed_on=None).count(), len(gaps),
                         "a note closes nothing")

    def test_with_the_mails_off_no_screen_promises_a_mail(self):
        gaps = list(Gap.objects.filter(household_number="42"))
        for on in (True, False):
            EmailPurpose.objects.update_or_create(key=routine.PURPOSE, defaults={"display_name": "All", "is_active": on})
            GapNote.objects.all().delete()
            page = self.note(gaps)
            text = html.unescape(page.content.decode())
            for words in ("It goes in the city team's next mail.", "goes in the team's next mail",
                          "The note goes in the city team's next mail", "told in the next 9 AM email"):
                self.assertEqual(words in text, on, words)
            for words in ("so tell the team yourself. The note stays", "not mailed, scheduled mails are off",
                          "off, so tell the team yourself\"", "so tell the city team yourself"):
                self.assertEqual(words in text, not on, words)

    def test_a_note_that_was_mailed_says_so_with_the_mails_off(self):
        gap = Gap.objects.filter(household_number="42").first()
        self.note([gap])
        Gap.objects.filter(pk=gap.pk).update(reminded_on=timezone.now())
        with override_settings(ROUTINE_EMAILS_DEFAULT=False):
            self.assertIn("sent to the team on", present.gap(Gap.objects.get(pk=gap.pk))["team_notes"][0]["state"])

    def test_who_may_write_and_what_is_refused(self):
        gap = Gap.objects.filter(household_number="42").first()
        self.as_user(self.user("reader", "Thane"))
        self.assertContains(self.note([gap]), "Only the data team can write")
        self.assertNotContains(self.client.get(reverse("verification:missing")), "Tell the team</button>")
        self.as_user(self.user("checker", "Data", "Pune"))
        self.note([gap])
        self.assertEqual(gap.notes.count(), 0)
        self.as_user(self.user("boss", superuser=True))
        self.assertContains(self.note([gap], "   "), "Write the note first")
        page = self.note([gap])
        self.assertEqual(gap.notes.count(), 1)
        self.assertNotContains(page, "Accept ticked as exceptions")
        Gap.objects.filter(pk=gap.pk).update(closed_on=timezone.now(), closed_as="corrected")
        self.assertContains(self.note([gap]), "already closed")
        self.assertEqual(self.client.get(reverse("verification:missing_note")).status_code, 405)


class DateFilterTests(ExportCase):
    """Billing cycle and custom dates, the same on the page, in its counts and in the file."""

    def setUp(self):
        super().setUp()
        self.gap("no_challan", "50", "p1", detail={"given": "2026-12-05"})
        self.gap("no_challan", "51", "p1", detail={"given": "2026-12-06"})
        self.gap("date_mismatch", "52", "p1", detail={"challan_day": "2026-12-20", "form_day": "2026-12-22"})
        self.gap("no_factsheet", "53", detail={"completed": "2026-12-21"})

    def houses(self, **query):
        page = self.client.get(reverse("verification:missing"), query)
        self.assertEqual(page.status_code, 200)
        shown = [row["house"] for row in page.context["pager"].paginator.object_list for gap in row["gaps"]]
        self.assertEqual(sorted(shown), sorted(row[2] for row in self.lines(**query)), "the page and the file differ")
        self.assertEqual(page.context["missing_total"], len(shown))
        return set(shown)

    def test_a_cycle_shows_its_first_to_its_last_day(self):
        self.assertEqual(self.houses(cycle="2026-11-21"), {"50"})
        self.assertEqual(self.houses(cycle="2026-12-06"), {"42", "51", "52"})
        self.assertEqual(self.houses(cycle="2026-12-06", kind="no_challan", house="51"), {"51"})

    def test_custom_dates_with_one_end_or_both(self):
        self.assertEqual(self.houses(cycle="custom", **{"from": "2026-12-06", "to": "2026-12-09"}), {"51", "42"})
        self.assertEqual(self.houses(cycle="custom", **{"from": "2026-12-20"}), {"52", "53"})
        self.assertEqual(self.houses(cycle="custom", to="2026-12-05"), {"50"})
        self.assertEqual(self.houses(cycle="custom", **{"from": "2026-12-09", "to": "2026-12-06"}), {"51", "42"})

    def test_dates_that_mean_nothing_filter_nothing(self):
        every = self.houses()
        for query in ({"cycle": "custom"}, {"cycle": "abc"}, {"cycle": "9999-12-21"}, {"cycle": "2026-12-07"},
                      {"cycle": "custom", "from": "2026-13-45", "to": "\x00"}, {"cycle": "", "from": "2026-12-20"}):
            with self.subTest(query=query):
                self.assertEqual(self.houses(**query), every)

    def test_a_missing_photo_has_the_date_of_its_paper(self):
        paper = self.item("challan")
        self.gap("no_photo", "60", detail={"what": "challan", "label": paper.label}).__class__.objects.filter(
            household_number="60").update(record_uuid=paper.record_uuid, household_uuid=paper.household_uuid)
        self.assertEqual(self.houses(cycle="2026-11-21"), {"50", "60"})

    def test_papers_to_check_follow_the_dates(self):
        every = self.lines(view="check")
        columns = [cell.value for cell in self.book(view="check").worksheets[0][1]]
        days = [row[columns.index("Paper date")] for row in every]
        self.assertTrue(all(days), days)
        for query, wanted in (({"cycle": "2026-11-21"}, lambda day: "2026-11-21" <= day <= "2026-12-05"),
                              ({"cycle": "custom", "from": "2026-12-06"}, lambda day: day >= "2026-12-06")):
            found = [day for day in days if wanted("-".join(reversed(day.split("-"))))]
            self.assertEqual(len(self.lines(view="check", **query)), len(found))
            page = self.client.get(reverse("verification:missing"), dict(query, view="check"))
            self.assertEqual(page.context["check_total"], len(found))

    def test_the_dates_stay_in_the_links_and_are_written_in_the_file(self):
        page = self.client.get(reverse("verification:missing"), {"cycle": "custom", "from": "2026-12-06"})
        self.assertIn("from=2026-12-06", page.context["keep"])
        self.assertIn("from=2026-12-06", page.context["filtered"])
        self.assertContains(page, 'type="date" name="from" value="2026-12-06"')
        self.assertNotContains(self.client.get(reverse("verification:missing")), 'type="date"')
        for query, words in (({"cycle": "2026-12-06"}, "6-20 Dec 2026"), ({}, "Every date"),
                             ({"cycle": "custom", "from": "2026-12-06", "to": "2026-12-09"}, "from 06-12-2026 to 09-12-2026")):
            used = dict(self.book(**query)["Filters used"].iter_rows(min_row=2, values_only=True))
            self.assertEqual(used["Dates"], words)
