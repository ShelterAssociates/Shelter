"""Who may see and do what in the appraisal. Every page, export and mailed link asks here, and nothing else decides.

- The office (group "Appraisal office", and superusers) prepares and runs rounds and sees everybody's results but their
  own. Nobody of the office changes their own form, its checkers or the password of those checkers.
- Management (group "Appraisal management") sees every result and can export, but changes nothing.
- A person answers their own form, marks the forms given to them, and sees results of the people below them.
- A personal link with the person's password opens only that person's own forms. It is not a login to the site.
"""

import logging
from datetime import timedelta
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from appraisal import constants as c
from appraisal.models import Form, Link, Person, Review
from appraisal.services import links, passwords
from appraisal.services.people import Tree

logger = logging.getLogger(__name__)
SESSION = "appraisal_link"
PENDING = "appraisal_pending"  # a link whose password still has to be typed
IDLE = timedelta(minutes=30)


class Viewer:
    def __init__(self, person, user=None, link=None):
        self.person, self.user, self.link = person, user, link
        self._groups = self._below = None

    @property
    def name(self):
        return self.person.name if self.person else self.user.get_username()

    def groups(self):
        if self._groups is None:
            self._groups = set(self.user.groups.values_list("name", flat=True)) if self.user else set()
        return self._groups

    @property
    def office(self):
        return bool(self.user and (self.user.is_superuser or c.OFFICE_GROUP in self.groups()))

    @property
    def management(self):
        return self.office or c.MANAGEMENT_GROUP in self.groups()

    def below(self):
        if self._below is None:
            self._below = Tree().below(self.person.id) if self.person else set()
        return self._below

    @property
    def sees_results(self):
        """Opens the results page: management, and seniors signed in to the site (only their people)."""
        return bool(self.user) and (self.management or bool(self.below()))


def viewer_of(request):
    """The Viewer behind this request, or None. Looked up once per request."""
    if not hasattr(request, "_appraisal_viewer"):
        request._appraisal_viewer = _viewer(request)
    return request._appraisal_viewer


def _viewer(request):
    user = request.user
    if user.is_authenticated:
        person = Person.objects.filter(user=user, is_active=True).select_related("level", "team").first()
        return Viewer(person, user=user)
    kept = request.session.get(SESSION)
    if not kept:
        return None
    link = link_of(kept)
    now = timezone.now().timestamp()
    if link is None or kept.get("stamp") != passwords.stamp(link.person) or now - kept.get("at", 0) > IDLE.total_seconds():
        request.session.pop(SESSION, None)
        request.session[PENDING] = {"link": kept.get("link"), "serial": kept.get("serial")}
        return None
    request.session[SESSION] = dict(kept, at=now)
    return Viewer(link.person, link=link)


def link_of(kept):
    """The usable Link a session points to, or None."""
    link = Link.objects.select_related("round", "person__user").filter(pk=kept.get("link"), serial=kept.get("serial")).first()
    return link if link and links.is_usable(link) else None


def waiting_link(request):
    """The link opened on this phone whose password is still to be typed."""
    kept = request.session.get(PENDING)
    return link_of(kept) if kept and not request.user.is_authenticated else None


def enter(request, link):
    """Starts a visit after the right password: a new session id, and never a site login."""
    request.session.cycle_key()
    request.session.pop(PENDING, None)
    request.session[SESSION] = {"link": link.pk, "serial": link.serial, "stamp": passwords.stamp(link.person),
                                "at": timezone.now().timestamp()}


def uses_appraisal(user):
    """For the side menu: the office, management, and everybody on the staff list."""
    if Viewer(None, user=user).management:
        return True
    return Person.objects.filter(user=user, is_active=True).exists()


def my_reviews(viewer):
    """Forms this viewer writes on, as the person or as a senior, in rounds that are open."""
    if viewer.person is None:
        return Review.objects.none()
    rows = Review.objects.filter(person=viewer.person, form__round__started_at__isnull=False, form__round__closed_at__isnull=True)
    return rows.exclude(form__state=c.OUT).select_related("form", "form__round")


def review_for(viewer, key):
    """A review this viewer writes, or 404. A form further up, down or beside answers exactly like one that is not there."""
    review = my_reviews(viewer).filter(key=key).first()
    if review is None or (review.state == c.WAITING and review.step != c.PERSON_STEP) or review.state == c.SKIPPED:
        raise Http404
    return review


def results(viewer):
    """Forms whose result this viewer may see among other people's. Their own form is never in this list, also when
    their entry on the staff list is switched off."""
    rows = Form.objects.filter(round__started_at__isnull=False).select_related("round")
    if not viewer.user:
        return rows.none()
    rows = rows.exclude(person__in=Person.objects.filter(user=viewer.user).values("pk"))
    if viewer.management:
        return rows
    if not viewer.person:
        return rows.none()
    mine = Form.objects.filter(reviews__person=viewer.person, reviews__step__gt=c.PERSON_STEP,
                               reviews__state__in=(c.OPEN, c.SENT)).values("id")
    return rows.filter(Q(person_id__in=viewer.below()) | Q(id__in=mine)).exclude(state=c.OUT)


def old_forms(viewer):
    """The viewer's own forms of rounds that are over: their answers always, the marks only once results are shown."""
    if viewer.person is None:
        return Form.objects.none()
    rows = Form.objects.filter(person=viewer.person, round__closed_at__isnull=False).exclude(state=c.OUT)
    return rows.select_related("round").order_by("-round__year", "-round_id")


def place_of(viewer, reviews):
    """The step this viewer has on a form, or None."""
    return next((row.step for row in reviews if viewer.person and row.person_id == viewer.person.id), None)


def is_settled(viewer, form):
    """Nothing can be swayed any more: for management once the round is closed, for seniors once results are shown."""
    return bool(form.round.results_at or (viewer.management and form.round.closed_at))


def reviews_seen(viewer, form, reviews):
    """The steps of somebody else's form this viewer may read; the person's answers and every mark show only once sent.

    While the round runs a senior never sees what the seniors above them gave, whether they are on this form's path or
    were left out of it. That holds for management too on a form they check themselves.
    """
    place = place_of(viewer, reviews)
    rows = [row for row in reviews if row.state == c.SENT or row.step == place]
    if is_settled(viewer, form):
        return rows
    if place is not None:
        return [row for row in rows if row.step <= place]
    if viewer.management:
        return rows
    return [row for row in rows if row.step == c.PERSON_STEP or row.person_id in viewer.below()]


def sees_final(viewer, form, reviews):
    """May read the final mark: whoever may read every mark it rests on, and is not waited for further up."""
    place = place_of(viewer, reviews)
    if is_settled(viewer, form) or (viewer.management and place is None):
        return True
    if place is not None:
        return place == max(row.step for row in reviews)
    return all(row.person_id in viewer.below() for row in reviews if row.step > c.PERSON_STEP)


def reads_office_remark(viewer, reviews, review):
    """A remark for seniors and management: the senior who wrote it, the seniors above, the office and management."""
    place = place_of(viewer, reviews)
    return viewer.management or (place is not None and review.step <= place) or review.person_id in viewer.below()


def checks_own_form(viewer, person):
    """True when this person checks a running form of the viewer, or is the viewer."""
    if viewer.person is None:
        return False
    return person.pk == viewer.person.pk or Review.objects.filter(
        person=person, step__gt=c.PERSON_STEP, form__person=viewer.person, form__round__closed_at__isnull=True).exists()


# ---------------------------------------------------------------- guards

def private(response):
    """Nothing of the appraisal stays in a shared computer's or proxy's cache, or in the next site's log."""
    add_never_cache_headers(response)
    response["Cache-Control"] = "no-store, private"
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex"
    return response


def wants_json(request):
    return request.path.endswith(".json")


def refuse(request):
    if wants_json(request):
        return JsonResponse({"error": "signed_out"}, status=401)
    if waiting_link(request):
        return redirect("appraisal:password")
    return render(request, "appraisal/signed_out.html", status=401)


def guard(allowed, for_links):
    def decorate(view):
        @wraps(view)
        def guarded(request, *args, **kwargs):
            viewer = viewer_of(request)
            if viewer is None or (viewer.link and not for_links):
                if not for_links and not wants_json(request):
                    return private(redirect_to_login(request.path))
                return private(refuse(request))
            if not allowed(viewer):
                if wants_json(request):
                    return private(JsonResponse({"error": "not_allowed"}, status=403))
                return private(render(request, "appraisal/not_allowed.html", status=403))
            try:
                return private(view(request, viewer, *args, **kwargs))
            except Http404:
                if wants_json(request):
                    return private(JsonResponse({"error": "not_there"}, status=404))
                raise
        return guarded
    return decorate


task_page = guard(lambda viewer: viewer.person is not None, for_links=True)
home_page = guard(lambda viewer: viewer.person is not None or viewer.management, for_links=True)
results_page = guard(lambda viewer: viewer.sees_results, for_links=False)
export_page = guard(lambda viewer: viewer.management, for_links=False)
office_page = guard(lambda viewer: viewer.office, for_links=False)
