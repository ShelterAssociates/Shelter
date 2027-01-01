"""Keeps a login with appraisal access out of the hands of super users without it: a new password would let them in."""

from django.contrib import messages
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied

from appraisal.access import guards_login

WORDS = "This login has access to the staff appraisal. Only they, or somebody else with full access, can change it."


class GuardedLogins:
    """For the user admin. It stops the views themselves, because admin_view_permission answers has_change_permission in its own way."""

    def is_guarded(self, request, pk):
        other = self.get_object(request, unquote(pk)) if pk else None
        return other is not None and guards_login(request.user, other)

    def user_change_password(self, request, id, form_url=""):
        if self.is_guarded(request, id):
            raise PermissionDenied
        return super().user_change_password(request, id, form_url)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if self.is_guarded(request, object_id):
            if request.method != "GET":
                raise PermissionDenied
            messages.warning(request, WORDS)
        return super().changeform_view(request, object_id, form_url, extra_context)
