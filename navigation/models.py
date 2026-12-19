from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models

from navigation.items import BADGES, BY_KEY, ICONS, PLACEMENTS, SECTIONS


class MenuItem(models.Model):
    """How one side menu item is shown; the item itself (link, who may see it) is in navigation/items.py."""
    key = models.CharField(max_length=40, unique=True, editable=False)
    name = models.CharField(max_length=40, blank=True, help_text="Blank: the name in code.")
    badge = models.CharField(max_length=6, choices=BADGES, blank=True)
    badge_text = models.CharField(max_length=12, blank=True, help_text="The badge's words when Badge is Other text.")
    placement = models.CharField(max_length=8, choices=PLACEMENTS, default="menu")
    section = models.CharField(max_length=10, choices=SECTIONS, help_text="Where it sits when In the menu.")
    position = models.PositiveIntegerField(help_text="Lower comes first within its section and in Archived.")
    icon = models.CharField(max_length=20, choices=[(name, name) for name in ICONS])
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_on = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("section", "position")

    def __str__(self):
        return self.shown_name()

    def shown_name(self):
        code = BY_KEY.get(self.key)
        return self.name or (code.name if code else self.key)

    def clean(self):
        self.name, self.badge_text = self.name.strip(), self.badge_text.strip()
        if self.badge == "other" and not self.badge_text:
            raise ValidationError({"badge_text": "Write the badge's words, or pick another badge."})
