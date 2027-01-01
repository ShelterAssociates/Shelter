"""Created and last-updated dates, kept by the model itself on every kind of write.

Both are empty on rows older than the dates; nothing is guessed for them.
"""

from django.db import models
from django.utils import timezone

NOT_RECORDED = "Not recorded"
DATE_FIELDS = ("created_on", "updated_on")


class SaveDateField(models.DateTimeField):
    """The time of the save. auto_now is not used: adding such a column dates every old row with the migration's day."""

    def __init__(self, *args, first_save_only=False, **kwargs):
        self.first_save_only = first_save_only
        kwargs.update(null=True, blank=True, editable=False)
        super().__init__(*args, **kwargs)

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        if self.first_save_only:
            kwargs["first_save_only"] = True
        return name, path, args, kwargs

    def pre_save(self, instance, add):
        if add or not self.first_save_only:
            setattr(instance, self.attname, timezone.now())
        return super().pre_save(instance, add)


class DatedQuerySet(models.QuerySet):
    """.update() and .bulk_update() skip save(), so the date is set here."""

    def update(self, **kwargs):
        kwargs.setdefault("updated_on", timezone.now())
        return super().update(**kwargs)

    update.alters_data = True


class Updated(models.Model):
    """For a model that already has its own created date."""

    updated_on = SaveDateField()

    objects = DatedQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, force_insert=False, force_update=False, using=None, update_fields=None):
        self.updated_on = timezone.now()
        if update_fields:
            update_fields = set(update_fields) | {"updated_on"}
        super().save(force_insert=force_insert, force_update=force_update, using=using, update_fields=update_fields)


class Dated(Updated):
    created_on = SaveDateField(first_save_only=True)

    class Meta:
        abstract = True


def without_dates(row):
    """A .values() row without the two dates, for answers that show or send every column."""
    return {name: value for name, value in row.items() if name not in DATE_FIELDS}


def shown(moment):
    return timezone.localtime(moment).strftime("%d %b %Y, %I:%M %p") if moment else NOT_RECORDED


class DatedAdminMixin:
    """For a ModelAdmin of a Dated or Updated model: the dates in the list and on the form, "Not recorded" for old rows."""

    def created(self, obj):
        return shown(obj.created_on)

    def last_updated(self, obj):
        return shown(obj.updated_on)

    def with_dates(self, names):
        has_created = any(field.name == "created_on" and isinstance(field, models.DateTimeField)
                          for field in self.model._meta.fields)
        return tuple(names) + (("created",) if has_created and "created_on" not in names else ()) + ("last_updated",)

    def get_list_display(self, request):
        return self.with_dates(super().get_list_display(request))

    def get_readonly_fields(self, request, obj=None):
        return self.with_dates(super().get_readonly_fields(request, obj))
