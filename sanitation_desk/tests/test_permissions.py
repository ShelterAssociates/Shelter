"""Who may open the desk and who may save to AVNI."""

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings

from avni.tests.support import make_city, make_slum
from sanitation_desk import permissions


@override_settings(AVNI_SYNC_GROUPS=["Data readers"], AVNI_WRITE_GROUPS=["Data team"])
class PermissionTests(TestCase):
    def user(self, name, *groups, **extra):
        user = User.objects.create(username=name, **extra)
        for group in groups:
            user.groups.add(Group.objects.get_or_create(name=group)[0])
        return user

    def test_only_administrators_and_the_desk_editors_group_may_save(self):
        self.assertTrue(permissions.can_save(self.user("root", is_superuser=True)))
        editor = self.user("editor", permissions.EDITOR_GROUP)
        self.assertTrue(permissions.can_save(editor) and permissions.can_open(editor))
        self.assertFalse(permissions.can_save(self.user("writer", "Data team")))      # the console's write group alone is not enough
        self.assertFalse(permissions.can_save(self.user("staff", is_staff=True)))

    def test_the_editors_group_is_created_by_its_command(self):
        from django.core.management import call_command
        call_command("seed_sanitation_desk")
        self.assertTrue(Group.objects.filter(name=permissions.EDITOR_GROUP).exists())

    def test_a_console_reader_opens_the_desk_but_cannot_save(self):
        reader = self.user("reader", "Data readers")
        self.assertTrue(permissions.can_open(reader))
        self.assertFalse(permissions.can_save(reader))


    def test_someone_in_neither_group_is_kept_out(self):
        self.assertFalse(permissions.can_open(self.user("field")))

    def test_a_slum_outside_the_users_cities_is_refused(self):
        slum = make_slum(make_city("Thane"))
        self.assertTrue(permissions.slum_allowed(self.user("thane", "Data team", "ulb:Thane"), slum))
        self.assertFalse(permissions.slum_allowed(self.user("pune", "Data team", "ulb:Pune"), slum))
        self.assertTrue(permissions.slum_allowed(self.user("root", is_superuser=True), slum))
