from django import template

from verification.permissions import can_view
from verification.services.present import shown_day

register = template.Library()


@register.filter
def vf_day(value):
    """2026-12-05 -> 05-12-2026."""
    return shown_day(value)


@register.filter
def can_verify_data(user):
    return can_view(user)


@register.filter
def vf_state(value):
    """ok -> Verified, not_due -> Not due yet, ..."""
    from verification.services.readiness import STATE_NAMES

    return STATE_NAMES.get(value, value)


@register.simple_tag
def vf_exception_categories():
    from verification.models import EXCEPTION_CATEGORIES

    return EXCEPTION_CATEGORIES
