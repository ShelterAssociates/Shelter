"""How many challans and agreements of a person were sent back, counted from the data team's checks."""

from appraisal.management.commands.seed_appraisal import example
from appraisal.models import Access, FieldName, Person, Round
from appraisal.services import papers
from verification.models import Event, Item
from verification.tests import support

DAY = support.DAY


class PapersTests(support.Case):
    def setUp(self):
        super().setUp()
        example()
        self.esha = Person.objects.get(name="Esha Example")
        FieldName.objects.create(person=self.esha, name="asha@shelter")
        for number in range(1, 5):
            self.household("hh-{}".format(number), str(number))
            self.challan("ch-{}".format(number), number=str(number), houses=("hh-{}".format(number),))
        self.toilet("hh-1")
        self.refresh()

    def figures(self, since=DAY(2026, 4, 1), until=DAY(2027, 3, 31)):
        return papers.figures({self.esha.pk: ["asha@shelter"]}, since, until)[self.esha.pk]

    def reject(self, item, points=("CH2",)):
        Event.objects.create(item=item, kind="rejected", points={code: False for code in points})

    def test_counts(self):
        challans = list(Item.objects.filter(kind="challan").order_by("pk"))
        self.assertEqual((self.figures()["challans"], self.figures()["challans_back"]), (4, 0))
        self.reject(challans[0])
        self.reject(challans[0], ("CH2", "CH3"))
        self.reject(challans[1])
        found = self.figures()
        self.assertEqual((found["challans"], found["challans_back"]), (4, 2), "sent back twice counts once")
        self.assertEqual(found["reasons"][0][1], 3)
        self.assertEqual(found["agreements"], 1)
        self.assertEqual(self.figures(until=DAY(2026, 11, 30))["challans"], 0)

    def test_not_known_is_not_zero(self):
        other = Person.objects.get(name="Farhan Example")
        self.assertFalse(papers.figures({other.pk: []}, DAY(2026, 4, 1), DAY(2027, 3, 31))[other.pk]["known"])
        self.assertEqual(papers.unmatched(), [])
        FieldName.objects.all().delete()
        self.assertEqual(papers.unmatched(), [("asha@shelter", 5)])

    def test_the_figures_stand_beside_the_marks_and_never_in_them(self):
        from appraisal.services import rounds
        round = Round.objects.get()
        round.papers_from, round.papers_until = DAY(2026, 4, 1), DAY(2027, 3, 31)
        round.save()
        rounds.start("office", round.pk, set())
        self.reject(Item.objects.filter(kind="challan").first())
        form = self.esha.forms.get()
        office = self.user("hr")
        Access.objects.create(user=office, given_by="test")
        self.client.force_login(office)
        page = self.client.get("/appraisal/results/{}/".format(form.key))
        self.assertContains(page, "1 of 4")
        self.assertIsNone(form.percent)
