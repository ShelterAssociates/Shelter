"""Words on pages that do not know the reader's language yet, and the small helpers of the office pages."""

from django import template

from appraisal.words import TEXTS

register = template.Library()


@register.simple_tag
def both_words(name):
    return TEXTS[name]


@register.filter
def with_name(words, name):
    return words.format(name=name)


@register.filter
def percent(value):
    """A mark as whole per cent; nothing finer is meant."""
    return "" if value is None else "{:.0f}".format(value)
