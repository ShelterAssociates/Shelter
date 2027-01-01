"""The separate access to the appraisal: what a super user without it cannot see or change, and who gives and takes it."""

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.urls import reverse

from appraisal import access
from appraisal import constants as c
from appraisal.models import Access, Event
from appraisal.tests.support import Case


class RightsTest(Case):
    def setUp(self):
        super().setUp()
        self.list, self.add = reverse("admin:appraisal_access_changelist"), reverse("admin:appraisal_access_add")
        self.start()
        self.holder = self.user("holder", c.FULL, superuser=True)
        self.other = self.user("other", superuser=True)

    def has(self, user):
        return Access.objects.filter(user=user).exists()

    def code(self, address, **body):
        return (self.client.post(address, body) if body else self.client.get(address)).status_code

    def test_a_super_user_without_access_sees_nothing(self):
        self.client.force_login(self.other)
        for view, args in (("results", ()), ("results_export", ()), ("rounds", ()), ("people", ()), ("parts", ()), ("lists", ()), ("home", ()),
                           ("round", (self.round.pk,)), ("person", (self.people["esha"].pk,)), ("result", (self.form("esha").key,)), ("office_form", (self.form("esha").key,))):
            self.assertEqual(self.get(view, *args).status_code, 403, view)
        self.assertEqual((self.code(self.list), self.code(self.add)), (403, 403))
        self.assertNotContains(self.client.get(reverse("admin:index")), self.list)
        self.assertFalse(access.uses_appraisal(self.other))
        self.assertTrue(access.uses_appraisal(self.holder))

    def test_a_super_user_cannot_give_or_take_access(self):
        self.client.force_login(self.other)
        row = self.holder.appraisal_access
        self.assertEqual(self.code(self.add, user=self.other.pk, level=c.FULL), 403)
        self.assertEqual(self.code(reverse("admin:appraisal_access_delete", args=[row.pk]), post="yes"), 403)
        self.client.post(self.list, {"action": "delete_selected", "_selected_action": row.pk, "post": "yes"})
        self.assertEqual((self.has(self.other), self.has(self.holder)), (False, True))

    def test_a_super_user_cannot_get_in_through_the_login_of_somebody_with_access(self):
        self.client.force_login(self.other)
        before = self.holder.password
        page, word = (reverse("admin:" + name, args=[self.holder.pk]) for name in ("auth_user_change", "auth_user_password_change"))
        self.assertEqual(self.code(word, password1="a-New-word-77", password2="a-New-word-77"), 403)
        self.client.post(page, {"username": "taken", "email": "x@example.org", "date_joined_0": "2026-01-01", "date_joined_1": "10:00"})
        self.client.post(reverse("admin:auth_user_delete", args=[self.holder.pk]), {"post": "yes"})
        self.holder.refresh_from_db()
        self.assertEqual((self.holder.username, self.holder.password, self.holder.is_active), ("holder", before, True))
        mine = self.user("plain")
        self.client.post(reverse("admin:auth_user_password_change", args=[mine.pk]), {"password1": "a-New-word-77", "password2": "a-New-word-77"})
        self.assertTrue(User.objects.get(pk=mine.pk).check_password("a-New-word-77"), "other logins as before")

    def test_somebody_with_full_access_gives_and_takes_it(self):
        self.client.force_login(self.holder)
        self.assertEqual(self.code(self.add, user=self.other.pk, level=c.FULL), 302)
        self.assertEqual(Access.objects.get(user=self.other).given_by, "holder")
        self.client.force_login(self.other)
        self.assertEqual(self.get("rounds").status_code, 200)
        self.assertEqual(self.code(reverse("admin:appraisal_access_delete", args=[self.holder.appraisal_access.pk]), post="yes"), 302)
        self.assertFalse(self.has(self.holder))
        self.client.force_login(self.holder)
        self.assertEqual(self.get("rounds").status_code, 403)
        self.assertEqual(set(Event.objects.filter(what__startswith="access").values_list("what", flat=True)), {"access given", "access taken"})

    def test_the_last_one_stays(self):
        self.user("reader", c.READS)
        self.client.force_login(self.holder)
        self.assertEqual(self.code(reverse("admin:appraisal_access_delete", args=[self.holder.appraisal_access.pk]), post="yes"), 403)
        self.assertTrue(self.has(self.holder))

    def test_reading_gives_no_right_to_give(self):
        reader = self.user("reader", c.READS, superuser=True)
        self.client.force_login(reader)
        self.assertEqual((self.get("results").status_code, self.get("rounds").status_code, self.code(self.list)), (200, 403, 403))

    def test_the_command_is_only_for_the_first(self):
        with self.assertRaisesMessage(CommandError, "already"):
            call_command("appraisal_access", "other")
        Access.objects.all().delete()
        with self.assertRaisesMessage(CommandError, "no active login"):
            call_command("appraisal_access", "other", "nobody")
        self.assertFalse(Access.objects.exists())
        call_command("appraisal_access", "other", "holder", stdout=open("/dev/null", "w"))
        self.assertEqual(Access.objects.filter(level=c.FULL).count(), 2)
