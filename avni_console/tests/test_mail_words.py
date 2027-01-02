"""The console pages say what is true while the scheduled mails are off."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse


class MailWordsTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser("words_admin", "words@example.org", "x"))

    def pages(self):
        return [self.client.get(reverse("avni_console:" + name)).content.decode() for name in ("index", "subjects")]

    @override_settings(ROUTINE_EMAILS_DEFAULT=True)
    def test_mails_on(self):
        for page in self.pages():
            self.assertIn("9 AM summary email", page)

    @override_settings(ROUTINE_EMAILS_DEFAULT=False)
    def test_mails_off(self):
        for page in self.pages():
            self.assertNotIn("9 AM", page)
            self.assertIn("with your name.", page)
