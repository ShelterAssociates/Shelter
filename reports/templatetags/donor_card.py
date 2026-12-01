"""Draws a cleaned donor card layout as style text; every number is formatted here, never taken from stored text."""

import os

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def fresh_static(path):
    """A static file's address with its change time added, so a browser never runs an older copy of it."""
    found = finders.find(path)
    return "%s?v=%d" % (static(path), int(os.path.getmtime(found)) if found else 0)


@register.simple_tag
def block_style(layout, kind, number=None, width=None, height=None, max_width=None, max_height=None):
    """The style attribute for one movable block, or nothing when it sits at its designed place and size.

    width / height / max_width / max_height are the block's designed sizes in px; a stored scale multiplies them.
    """
    key = kind if number is None else "%s:%s" % (kind, number)
    entry = layout.get(key) if isinstance(layout, dict) else None
    if not isinstance(entry, dict):
        return ""
    try:
        dx, dy, scale = int(entry.get("dx", 0)), int(entry.get("dy", 0)), float(entry.get("scale", 1))
    except (TypeError, ValueError):
        return ""
    parts = []
    if dx or dy:
        parts.append("position:relative;left:%dpx;top:%dpx" % (dx, dy))
    if scale != 1:
        sizes = (("width", width), ("height", height), ("max-width", max_width), ("max-height", max_height))
        parts.extend("%s:%dpx" % (name, round(base * scale)) for name, base in sizes if base)
    return format_html(' style="{}"', ";".join(parts)) if parts else ""
