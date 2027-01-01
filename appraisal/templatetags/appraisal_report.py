"""Shows a text in every language it has."""

from django import template
from django.utils.html import format_html_join

register = template.Library()


@register.filter
def english(texts):
    """The first language only, for the office's pages."""
    return texts[0]["text"] if texts else ""


@register.filter
def said(texts):
    return format_html_join(" ", '<span class="in-{}">{}</span>', ((one["lang"] or "own", one["text"]) for one in texts))
