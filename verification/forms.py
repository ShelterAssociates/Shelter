"""The form of one level on the Levels page."""

from django import forms
from django.contrib.auth.models import Group, User

from utils.validators import reject_markup
from verification.models import CHALLAN

DONORS = "sponsor"  # the logins of donors: they never check papers


class PeopleField(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple

    def label_from_instance(self, user):
        name = user.get_full_name()
        return "{} ({})".format(name, user.username) if name else user.username


def teams():
    """Groups that are a team, not a city and not the donors."""
    return Group.objects.exclude(name__istartswith="city:").exclude(name=DONORS).order_by("name")


class LevelForm(forms.Form):
    name = forms.CharField(max_length=60, widget=forms.TextInput(attrs={"class": "ph-input", "autocomplete": "off"}))
    group = forms.ModelChoiceField(queryset=Group.objects.none(), empty_label="Choose a team", widget=forms.Select(attrs={"class": "ph-select"}))
    people = PeopleField(queryset=User.objects.none(), required=False)
    mailed = PeopleField(queryset=User.objects.none(), required=False)
    due_days = forms.IntegerField(min_value=1, max_value=90, initial=3, widget=forms.NumberInput(attrs={"class": "ph-input"}))
    allow_exception = forms.BooleanField(required=False, initial=True)
    needs_monitoring = forms.BooleanField(required=False)
    needs_agreement = forms.BooleanField(required=False)

    def __init__(self, *args, kind="", **kwargs):
        super().__init__(*args, **kwargs)
        staff = User.objects.filter(is_active=True).exclude(groups__name=DONORS).order_by("first_name", "username")
        self.fields["group"].queryset = teams()
        self.fields["people"].queryset = self.fields["mailed"].queryset = staff
        if kind != CHALLAN:
            del self.fields["needs_monitoring"], self.fields["needs_agreement"]

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        reject_markup(name)
        return name

    @classmethod
    def initial_of(cls, step):
        from verification.services import levels

        found = {field: getattr(step, field) for field in ("name", "due_days", "allow_exception", "needs_monitoring", "needs_agreement")}
        return dict(found, group=step.group_id, people=[user.pk for user in step.people.all()],
                    mailed=[user.pk for user in levels.mailed(step)])
