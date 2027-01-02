"""Who may see and do what in the appraisal. Every page, export and mailed link asks here, and nothing else decides.

- The office (an Access row "full") prepares and runs rounds and sees everybody's results but their
  own. Nobody of the office changes their own form, its checkers or the password of those checkers.
- Management (an Access row "reads") sees every result and can export, but changes nothing.
- Being a super user gives nothing here. Only somebody with full access gives or takes access, in admin.
- Colleagues give 360 feedback (Feedback). It gives no right to see anything of that form, and nobody is shown who wrote it.
- A person answers their own form, marks the forms given to them, and sees results of the people below them.
- A personal link with the person's password opens only that person's own forms. It is not a login to the site.
"""

import logging
from datetime import timedelta
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.db import ProgrammingError
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from appraisal import constants as c
from appraisal.models import Access, Evaluator, Feedback, Form, Link, Person, Review, Round
from appraisal.services import links, passwords
from appraisal.services.paths import Paths
from appraisal.services.people import Tree

logger = logging.getLogger(__name__)
SESSION = "appraisal_link"
PENDING = "appraisal_pending"  # a link whose password still has to be typed
IDLE = timedelta(minutes=30)


class Viewer:
    def __init__(self, person, user=None, link=None):
        self.person, self.user, self.link = person, user, link
        self._level = self._below = None

    @property
    def name(self):
        return self.person.name if self.person else self.user.get_username()

    @property
    def level(self):
        if self._level is None:
            self._level = Access.objects.filter(user_id=self.user.pk).values_list("level", flat=True).first() or "" if self.user else ""
        return self._level

    @property
    def office(self):
        return self.level == c.FULL

    @property
    def management(self):
        return self.level in (c.FULL, c.READS)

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
    try:
        return Viewer(None, user=user).management or Person.objects.filter(user_id=user.pk, user__isnull=False, is_active=True).exists()
    except ProgrammingError:
        return False  # the tables are not there yet, and every page of the site draws the menu


def guards_login(user, other):
    """True where `user` may not touch the login of `other` in admin: with a new password they would get in as them."""
    return user.pk != other.pk and Access.objects.filter(user=other).exists() and not Viewer(None, user=user).office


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


def my_feedback(viewer):
    """Colleagues this viewer was asked about, until the round closes for the first time. Who checks a form gives marks
    there instead. Somebody taken out of the round gives none, except where the office named who evaluates whom."""
    if viewer.person is None:
        return Feedback.objects.none()
    checked = Review.objects.filter(person=viewer.person).values("form_id")
    left = Form.objects.filter(person=viewer.person, state=c.OUT, round__together=False).values("round_id")
    rows = Feedback.objects.filter(person=viewer.person, form__round__started_at__isnull=False, form__round__closed_at__isnull=True,
                                   form__round__feedback_over_at__isnull=True)
    return rows.exclude(form__round__in=left).exclude(form__state=c.OUT).exclude(form_id__in=checked).select_related("form", "form__round")


def feedback_for(viewer, key):
    """Feedback this viewer writes, or 404."""
    found = my_feedback(viewer).filter(key=key).exclude(state=c.DECLINED).first()
    if found is None:
        raise Http404
    return found


def sees_feedback(viewer, form):
    """The 360 groups of somebody else's form: only when nothing can be swayed or worked out from day to day any more."""
    return bool(form.round.closed_at) and is_settled(viewer, form)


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
    rows = rows.exclude(round__together=True)  # a supervisor is one of the evaluators there, so reads no report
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


def own_entry(viewer):
    """The viewer on the staff list, also while that entry is switched off: switching it off lifts no rule."""
    return viewer.person or (Person.objects.filter(user=viewer.user).first() if viewer.user else None)


def evaluated_together(person):
    """Rounds in which everybody is counted together and this person is evaluated."""
    if person is None:
        return Round.objects.none()
    return Round.objects.filter(together=True).filter(Q(pk__in=Evaluator.objects.filter(person=person).values("round_id")) | Q(pk__in=Form.objects.filter(person=person).values("round_id")))


def kept_from(viewer, round):
    """Whoever is evaluated in a round that counts everybody together cannot run it once it started: its numbers, days and
    mails would tell who evaluates them."""
    return bool(round.started_at) and evaluated_together(own_entry(viewer)).filter(pk=round.pk).exists()


def could_write_on(viewer):
    """Ids of everybody who marks the viewer's form or could be asked about them, whether or not they were: everybody
    above, the checking path of today and of running rounds, direct reports, the same boss, the same level.

    Whoever holds their email, login or password writes in their name, so the viewer changes none of these, also not in
    the office. Never narrowed to who was asked: a refusal would then tell the viewer who writes about them."""
    me = own_entry(viewer)
    if me is None:
        return set()
    tree = Tree()
    if evaluated_together(me).filter(closed_at__isnull=True).exists():
        return set(tree.people) - {me.pk}  # anybody can be named there, and a shorter list would tell who was
    me, groups = tree.people[me.pk], [(row.group_id, row.group.name) for row in me.memberships.select_related("group")]
    found = set(tree.above(me.pk)) | {one.pk for one in Paths(tree).seniors(me, groups, c.MAX_STEPS)[0]}
    found |= {one.pk for one in tree.people.values()
              if one.boss_id and one.boss_id in (me.pk, me.boss_id) or one.level_id and one.level_id == me.level_id}
    running = Form.objects.filter(person=me, round__started_at__isnull=False, round__closed_at__isnull=True)
    found |= set(Review.objects.filter(form__in=running, step__gt=c.PERSON_STEP).values_list("person_id", flat=True))
    # Who stood there when the round started, as the round asked all of them or some of them.
    found |= set(Feedback.objects.filter(form__in=running, side=c.BELOW, chosen_by=c.BY_ROUND).values_list("person_id", flat=True))
    for round_id, level in running.exclude(level_name="").values_list("round_id", "level_name"):
        found |= set(Form.objects.filter(round=round_id, level_name=level).values_list("person_id", flat=True))
    return found - {me.pk}


def would_be_near(me, person):
    """True when this person, as about to be saved, reports to the viewer, to the viewer's boss, or is on their level: the
    round asks these people about the viewer, so the viewer puts nobody there."""
    if me is None or person.pk == me.pk:
        return False
    return person.boss_id == me.pk or bool(me.boss_id and person.boss_id == me.boss_id) or bool(me.level_id and person.level_id == me.level_id)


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
