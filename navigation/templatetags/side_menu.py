from django import template

from navigation.menu import menu_for

register = template.Library()


@register.inclusion_tag("navigation/side_menu.html", takes_context=True)
def side_menu(context):
    request = context.get("request")
    return menu_for(request.user) if request is not None else {"sections": [], "archived": []}
