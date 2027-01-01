"""One line per important act. Names and counts only; an answer's words are kept only when a sent form is opened again."""

from appraisal.models import Event


def note(who, what, round=None, form=None, person=None, **detail):
    return Event.objects.create(who=str(who)[:150], what=what, round=round, form=form, person=person, detail=detail)
