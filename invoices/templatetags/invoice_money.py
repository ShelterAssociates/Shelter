"""Money in invoices pages: {{ amount|rupees }} → ₹1,23,456.70, {{ rate|rate }} → ₹305.0847."""

from django import template

from invoices import money

register = template.Library()


@register.filter(name="rupees")
def rupees(value):
    return "—" if value in (None, "") else money.rupees(value)


@register.filter(name="rate")
def rate(value):
    return "—" if value in (None, "") else money.rate_text(value)


@register.filter(name="whole_rupees")
def whole_rupees(value):
    return "—" if value in (None, "") else money.rupees(value, 0)
