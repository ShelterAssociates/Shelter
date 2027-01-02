from django import template
from django.utils.html import format_html, json_script
from django.utils.safestring import mark_safe

from notification.services import routine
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
def mail_words(mailed, seen):
    """The words that are true now: with the scheduled mails on, or with them off."""
    return routine.words(mailed, seen)


@register.simple_tag(takes_context=True)
def json_block(context, name, value):
    """json_script with the page's nonce, which every inline script of the site carries."""
    return format_html('<script nonce="{}"{}', context.get("csp_nonce", ""), mark_safe(json_script(value, name)[len("<script"):]))


@register.simple_tag
def vf_exception_categories():
    from verification.models import EXCEPTION_CATEGORIES

    return EXCEPTION_CATEGORIES


# Email clients drop or ignore a <style> block, so the email body carries each style on the element itself.
EMAIL_STYLES = (
    ('<table class="data">', '<table class="data" cellpadding="0" cellspacing="0" width="100%" '
                             'style="width:100%;border-collapse:collapse;font-size:13px;margin:4px 0 14px;">'),
    ("<th>", '<th style="text-align:left;padding:7px 8px;background:#eceded;color:#696e72;font-size:12px;'
             'font-weight:bold;border-bottom:1px solid #dcdedf;">'),
    ("<td>", '<td style="padding:7px 8px;border-bottom:1px solid #e6e7e8;vertical-align:top;color:#2d3033;">'),
    ("<h3>", '<h3 style="margin:22px 0 8px;font-size:15px;line-height:1.4;color:#2d3033;font-weight:bold;">'),
    ("<p>", '<p style="margin:0 0 12px;">'),
    ('class="muted"', 'class="muted" style="color:#696e72;font-size:12.5px;"'),
    ('class="note"', 'class="note" style="margin:0 0 14px;background:#e6ecf2;padding:9px 12px;border-radius:6px;"'),
    ('class="gentle"', 'class="gentle" style="margin:0 0 14px;background:#f3f4f4;border-left:3px solid #3d6a96;'
                       'padding:9px 12px;border-radius:6px;color:#2d3033;"'),
    ("<a href=", '<a style="color:#3d6a96;" href='),
)


@register.filter(is_safe=True)
def email_inline(html):
    """The email body with the styles written onto its elements (tables, cells, headings, notes, links)."""
    for plain, styled in EMAIL_STYLES:
        html = html.replace(plain, styled)
    return mark_safe(html)
