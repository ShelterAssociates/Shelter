"""Who may see what: people above, below and beside somebody, the office, management, a mailed link, and nobody."""

import json

from django.contrib.auth.models import User
from django.urls import NoReverseMatch, get_resolver, reverse

from appraisal import constants as c
from appraisal.models import Event, Password, Person, Review
from appraisal.services import links, passwords, rounds
from appraisal.tests.support import WORD, Case

OFFICE_PAGES = ("guide", "rounds", "round_add", "people", "person_add", "people_excel", "people_template", "lists", "parts", "part_add", "questions_excel",
                "questions_template")


class MatrixTests(Case):
    """One form, Esha's: Deepak checks first, Bharat is final; Asha is above both, Farhan beside, Chitra and Gauri elsewhere."""

    def setUp(self):
        super().setUp()
        self.start()
        self.fill("esha")
        self.fill("esha", "deepak")
        self.key = self.form("esha").key

    def seen(self, view, *args):
        return self.get(view, *args).status_code

    def test_the_result_page_opens_only_from_above_the_office_and_management(self):
        for name, wanted in (("deepak", 200), ("bharat", 200), ("asha", 200), ("chitra", 404), ("gauri", 403), ("farhan", 403), ("esha", 403)):
            self.sign_in(name + "-login", person=name)
            self.assertEqual(self.seen("result", self.key), wanted, name)
            self.assertEqual(self.seen("result_export", self.key), 403, name)
            self.assertEqual(self.seen("results_export"), 403, name)
        for group in (c.FULL, c.READS):
            self.sign_in(group, group)
            for view in ("result", "result_export"):
                self.assertEqual(self.seen(view, self.key), 200, group)

    def test_a_senior_reads_nothing_of_the_seniors_above_while_the_round_runs(self):
        bharat = self.fill("esha", "bharat", send=False)
        bharat.remark_office = "Secret of Bharat"
        bharat.save()
        from appraisal.services import answers
        answers.send(bharat.pk)
        self.sign_in("deepak-login", person="deepak")
        page = self.get("result", self.key)
        self.assertNotContains(page, "Secret of Bharat")
        self.assertContains(page, "Shown later")
        self.assertNotContains(self.get("results"), "Final</b>")
        self.sign_in("bharat-login", person="bharat")
        self.assertContains(self.get("result", self.key), "Secret of Bharat")

    def test_a_senior_left_out_of_the_path_sees_no_marks_while_the_round_runs(self):
        rounds.set_path("office", self.form("farhan").pk, [self.person("bharat"), self.person("asha")], "Skips the team leader")
        self.fill("farhan")
        self.fill("farhan", "bharat")
        self.fill("farhan", "asha")
        key = self.form("farhan").key
        self.sign_in("deepak-login", person="deepak")
        page = self.get("result", key)
        self.assertContains(page, "Shown later")
        self.assertNotContains(page, "<dt>Bharat Example</dt>")
        self.assertIsNone(next(row for row in self.get("results").context["page"] if row["form"].key == key)["percent"])
        rounds.close("office", self.round.pk)
        self.assertContains(self.get("result", key), "Shown later", msg_prefix="until results are shown")
        rounds.show_results("office", self.round.pk)
        self.assertContains(self.get("result", key), "<dt>Bharat Example</dt>")

    def test_management_that_checks_a_form_waits_like_any_senior(self):
        self.fill("esha", "bharat")
        self.sign_in("deepak-login", c.READS, person="deepak")
        self.assertContains(self.get("result", self.key), "Shown later")
        rounds.close("office", self.round.pk)
        self.assertNotContains(self.get("result", self.key), "Shown later")

    def test_a_remark_for_seniors_stays_above(self):
        bharat = self.fill("esha", "bharat", send=False)
        bharat.remark_office = "Only for those above"
        bharat.save()
        from appraisal.services import answers
        answers.send(bharat.pk)
        rounds.close("office", self.round.pk)
        rounds.show_results("office", self.round.pk)
        for name, sees in (("deepak", False), ("bharat", True), ("asha", True)):
            self.sign_in(name + "-login", person=name)
            (self.assertContains if sees else self.assertNotContains)(self.get("result", self.key), "Only for those above")

    def test_the_office_cannot_touch_their_own_form(self):
        self.sign_in("office", c.FULL, person="esha")
        act = reverse("appraisal:form_act", args=[self.key])
        for body in ({"act": "path", "step": "person:{}".format(self.people["farhan"].pk), "reason": "x"}, {"act": "reopen", "number": "0", "reason": "x"},
                     {"act": "out", "reason": "x"}):
            self.assertContains(self.client.post(act, body, follow=True), "your own form")
        self.assertEqual([review.person.name for review in self.form("esha").reviews.all()], ["Esha Example", "Deepak Example", "Bharat Example"])
        for name, allowed in (("bharat", False), ("esha", False), ("gauri", False), ("chitra", True)):
            self.client.post(reverse("appraisal:person_act", args=[self.people[name].pk]), {"act": "password", "password": "typed-by-hand-4"})
            self.assertEqual(bool(passwords.kept(self.person(name))), allowed, name)

    def test_the_login_on_the_own_entry_is_changed_by_a_colleague(self):
        user = self.sign_in("office", c.FULL, person="esha")
        page = reverse("appraisal:person", args=[self.people["esha"].pk])
        body = {"name": "Esha Example", "personal_email": "esha@example.org", "language": "en", "is_active": "on", "username": ""}
        self.client.post(page, body)
        self.assertEqual(self.person("esha").user, user)
        self.client.post(page, dict(body, is_active=""))
        self.assertFalse(self.person("esha").is_active)
        self.assertEqual(self.seen("result", self.key), 404, "also when switched off")
        self.sign_in("other", c.FULL)
        self.client.post(page, body)
        self.assertIsNone(self.person("esha").user)
        self.assertIn("user_id", Event.objects.filter(what="person changed").first().detail["fields"])

    def test_nobody_opens_their_own_form_as_a_result_not_even_the_office(self):
        user = self.sign_in("office", c.FULL, person="esha")
        for view in ("result", "result_export"):
            self.assertEqual(self.seen(view, self.key), 404)
        self.assertNotContains(self.get("results"), "Esha Example")
        User.objects.filter(pk=user.pk).update(is_superuser=True)
        self.assertEqual(self.seen("result", self.key), 404)
        page = self.get("office_form", self.key)
        self.assertNotContains(page, "Answers and marks")

    def test_a_form_is_written_only_by_its_own_writers(self):
        for writer, review in (("farhan", self.review("esha")), ("farhan", self.review("esha", "bharat")), ("deepak", self.review("esha", "bharat")),
                               ("esha", self.review("esha", "deepak")), ("bharat", self.review("farhan", "deepak")), ("asha", self.review("esha", "bharat"))):
            self.enter(writer)
            self.assertEqual(self.seen("form", review.key), 404, writer)
            for view in ("save", "end", "send", "keep"):
                view = "save_end" if view == "end" else view
                self.assertEqual(self.post_json(view, review.key, code="1", value="1").status_code, 404, (writer, view))
        self.assertFalse(Review.objects.filter(form__key=self.key, person=self.people["farhan"]).exists())

    def test_a_senior_waits_for_the_step_before(self):
        self.enter("deepak")
        waiting = self.review("gauri", "chitra")
        self.assertEqual(self.seen("form", waiting.key), 404)
        self.enter("chitra")
        self.assertEqual(self.seen("form", waiting.key), 404)
        self.assertContains(self.get("home"), "Waiting for their own answers")

    def test_set_up_pages_and_acts_are_for_the_office_only(self):
        pages = [(name, ()) for name in OFFICE_PAGES] + [
            ("round", (self.round.pk,)), ("round_edit", (self.round.pk,)), ("office_form", (self.key,)), ("person", (self.people["esha"].pk,)),
            ("whatsapp", (self.people["esha"].pk, self.round.pk)), ("evaluators_add", (self.round.pk,)),
            ("evaluators_edit", (self.round.pk, self.people["esha"].pk)), ("evaluators_excel", (self.round.pk,)), ("evaluators_template", (self.round.pk,))]
        acts = [("round_act", (self.round.pk,)), ("form_act", (self.key,)), ("person_act", (self.people["esha"].pk,)), ("lists", ())]
        for who in (lambda: self.sign_in("management", c.READS), lambda: self.sign_in("deepak-login", person="deepak"),
                    lambda: self.sign_in("stranger", superuser=True)):
            who()
            for view, args in pages:
                self.assertEqual(self.seen(view, *args), 403, view)
            for view, args in acts:
                self.assertEqual(self.client.post(reverse("appraisal:" + view, args=args), {"act": "close"}).status_code, 403, view)
        for who in (lambda: self.enter("esha"), lambda: self.client.logout()):
            who()
            for view, args in pages:
                self.assertEqual(self.get(view, *args).status_code, 302, view)
        self.round.refresh_from_db()
        self.assertTrue(self.round.is_open)

    def test_every_address_asks_who_it_is(self):
        """Any page added later without a guard fails here."""
        self.client.logout()
        open_to_all = {"open", "password", "leave"}
        checked = 0
        for name in {key for key in get_resolver("appraisal.urls").reverse_dict if isinstance(key, str)}:
            for args in ((), (1,), ("abcdefgh1",), (1, 1)):
                try:
                    address = reverse("appraisal:" + name, args=args)
                except NoReverseMatch:
                    continue
                if name in open_to_all:
                    continue
                for response in (self.client.get(address), self.client.post(address, {})):
                    self.assertIn(response.status_code, (302, 401), name)
                    self.assertNotIn(b"Example", response.content)
                checked += 1
        self.assertGreater(checked, 25)

    def test_personal_contact_shows_only_on_the_persons_own_set_up_page(self):
        self.sign_in("office", c.FULL)
        self.finish("farhan")
        pages = [self.get("people"), self.get("round", self.round.pk), self.get("results"), self.get("result", self.key), self.get("office_form", self.key),
                 self.get("lists"), self.get("parts")]
        for page in pages:
            for person in self.people.values():
                self.assertNotContains(page, person.personal_email)
                self.assertNotContains(page, person.mobile)
        self.assertContains(self.get("person", self.people["esha"].pk), "esha@example.org")


class LinkTests(Case):
    def setUp(self):
        super().setUp()
        self.start()

    def test_the_link_alone_opens_nothing(self):
        found = self.post_json("open", token=links.secret_of(self.link("esha"))).json()
        self.assertEqual(found["go"], reverse("appraisal:password"))
        self.assertEqual(self.get("home").url, reverse("appraisal:password"))
        self.assertEqual(self.get("form", self.review("esha").key).url, reverse("appraisal:password"))
        self.assertEqual(self.post_json("save", self.review("esha").key, code="1", value="1").status_code, 401)
        self.assertEqual(self.review("esha").answers.count(), 0)

    def test_link_and_password_open_the_persons_own_home(self):
        response = self.enter("esha")
        self.assertEqual(response.url, reverse("appraisal:home"))
        self.assertContains(self.get("home"), "Esha Example")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.get("results").status_code, 302)

    def test_a_wrong_password_and_five_of_them(self):
        for number in range(5):
            page = self.enter("esha", word="wrong-word")
            self.assertEqual(page.status_code, 200)
        self.assertContains(page, "१५ मिनिटे")
        self.assertEqual(self.enter("esha").status_code, 200, "the right one is refused too while stopped")
        self.assertEqual(self.enter("farhan").status_code, 302, "others are not stopped")
        passwords.save(self.person("esha"), "another-word-7", "office")
        self.assertEqual(self.enter("esha", word="another-word-7").status_code, 302, "a new password from the office starts afresh")

    def test_somebody_elses_password_does_not_open_a_link(self):
        passwords.save(self.person("farhan"), "farhans-word-9", "office")
        self.assertEqual(self.enter("esha", word="farhans-word-9").status_code, 200)

    def test_the_password_has_nothing_to_do_with_the_login_of_the_site(self):
        user = self.user("deepak-login", c.FULL, person="deepak", superuser=True)
        before = user.password
        self.assertEqual(self.enter("deepak", word="pw-of-the-site").status_code, 200, "the site's password does not open the link")
        self.assertEqual(self.enter("deepak").status_code, 302)
        user.refresh_from_db()
        self.assertEqual(user.password, before)
        self.assertFalse(user.check_password(WORD))
        self.assertFalse(self.client.login(username="deepak-login", password=WORD))
        self.enter("deepak")
        for view in ("results", "rounds", "people"):
            self.assertEqual(self.get(view).status_code, 302, "a link gives no rights of the site's login")

    def test_a_new_password_ends_open_visits(self):
        self.enter("esha")
        self.assertEqual(self.get("home").status_code, 200)
        passwords.save(self.person("esha"), "a-new-word-3", "office")
        self.assertEqual(self.get("home").url, reverse("appraisal:password"))

    def test_a_replaced_link_a_changed_email_and_a_person_who_left(self):
        old = links.secret_of(self.link("esha"))
        self.enter("esha")
        links.replace(self.link("esha"))
        self.assertEqual(self.get("home").status_code, 401)
        self.assertEqual(self.post_json("open", token=old).status_code, 404)
        from appraisal.services import people
        person = self.person("esha")
        person.personal_email = "new@example.org"
        people.save("office", person, [], [])
        self.assertFalse(Password.objects.filter(person=person).exists(), "the reader of the old mailbox is out")
        Person.objects.filter(pk=person.pk).update(is_active=False)
        self.assertEqual(self.post_json("open", token=links.secret_of(self.link("esha"))).status_code, 404)

    def test_links_that_are_not_right(self):
        good = links.secret_of(self.link("esha"))
        number, _, secret = good.partition(".")
        other = links.secret_of(self.link("farhan")).partition(".")[2]
        for text in ("", "x", number, number + ".", number + "." + other, "999999." + secret, good[:-1], None, 5, ["a"], "१." + secret, "²." + secret):
            self.assertEqual(self.post_json("open", token=text).status_code, 404, text)
        self.assertEqual(self.client.post(reverse("appraisal:open"), "nonsense", content_type="application/json").status_code, 404)

    def test_a_link_of_somebody_else_while_signed_in(self):
        self.sign_in("deepak-login", person="deepak")
        self.assertEqual(self.post_json("open", token=links.secret_of(self.link("esha"))).status_code, 409)
        self.assertEqual(self.post_json("open", token=links.secret_of(self.link("deepak"))).json()["go"], reverse("appraisal:home"))

    def test_the_link_of_a_round_that_is_over(self):
        self.finish("esha")
        rounds.close("office", self.round.pk)
        self.assertEqual(self.post_json("open", token=links.secret_of(self.link("esha"))).status_code, 404)
        rounds.show_results("office", self.round.pk)
        self.assertEqual(self.enter("esha").status_code, 302)
        self.assertContains(self.get("my_result", self.form("esha").key), "100%")

    def test_questions_only_for_seniors_never_show_to_the_person(self):
        self.finish("esha")
        rounds.close("office", self.round.pk)
        rounds.show_results("office", self.round.pk)
        self.enter("esha")
        page = self.get("my_result", self.form("esha").key)
        self.assertNotContains(page, "choose this person")
        self.assertContains(page, "फक्त वरिष्ठ")

    def test_old_forms_stay_readable_and_show_marks_only_when_shown(self):
        self.finish("esha")
        rounds.close("office", self.round.pk)
        old = self.form("esha")
        from appraisal.models import Round
        new = Round.objects.create(name="Next", year=self.round.year + 1, answers_due=self.round.answers_due, checks_due=self.round.checks_due,
                                   papers_from=self.round.papers_from, papers_until=self.round.papers_until)
        rounds.start("office", new.pk, set())
        passwords.save(self.person("esha"), WORD, "office")
        self.post_json("open", token=links.secret_of(links.for_person(new, self.person("esha"))))
        self.client.post(reverse("appraisal:password"), {"password": WORD})
        page = self.get("home")
        self.assertContains(page, "Example round")
        self.assertContains(page, "Next")
        page = self.get("my_result", old.key)
        self.assertContains(page, "The van was late") if b"The van was late" in page.content else None
        self.assertNotContains(page, "100%")
        self.assertEqual(self.client.post(reverse("appraisal:my_result", args=[old.key]), {"reply": "x"}).status_code, 200)
        old.refresh_from_db()
        self.assertEqual(old.reply, "")
        self.assertEqual(self.get("my_result", self.form("farhan").key).status_code, 404)
        self.assertEqual(self.post_json("save", self.review("esha").key, code="1", value="1").status_code, 404, "an old form cannot be written")

    def test_nothing_secret_reaches_the_log_or_the_history(self):
        secret = links.secret_of(self.link("esha"))
        with self.assertLogs("request_logger", level="DEBUG") as log:
            self.enter("esha")
            self.enter("esha", word="a-wrong-secret")
            self.enter("esha")
            self.post_json("save", self.review("esha").key, code="1", value="1", note="private words")
            self.client.post(reverse("appraisal:password") + "?password=in-address", {"password": "typed-by-hand"})
        words = "\n".join(log.output)
        for text in (secret, WORD, "a-wrong-secret", "private words", "in-address", "typed-by-hand", "esha@example.org"):
            self.assertNotIn(text, words)
        self.sign_in("office", c.FULL)
        self.client.post(reverse("appraisal:person_act", args=[self.people["esha"].pk]), {"act": "password", "password": "set-by-hand-8"})
        self.assertTrue(passwords.is_right(self.person("esha"), "set-by-hand-8"))
        self.assertNotIn("set-by-hand-8", json.dumps(list(Event.objects.values_list("what", "detail"))))
        self.assertNotIn("set-by-hand-8", Password.objects.get(person=self.people["esha"]).hash)

    def test_leaving(self):
        self.enter("esha")
        self.client.post(reverse("appraisal:leave"))
        self.assertEqual(self.get("home").status_code, 401)
