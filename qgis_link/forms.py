"""Forms of the control page. What a form refuses is refused here, whatever the browser sent."""

from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError

from qgis_link import access, columns
from qgis_link.models import Profile, SlumVerdict


def too_long(what, most):
    return {"max_length": "{} can have {} letters at most.".format(what, most)}


def out_of_range(what, least, most):
    """One sentence for every way a number can be wrong: it stands above the form, so it names its field."""
    text = "{}: type a whole number from {} to {}.".format(what, least, most)
    return {"invalid": text, "min_value": text, "max_value": text}


class KeysField(forms.MultipleChoiceField):
    """Ticked keys. An unknown key is dropped by the form, not an error: columns come and go."""

    def __init__(self, **kwargs):
        super().__init__(required=False, **kwargs)

    def valid_value(self, value):
        return True


class ProfileForm(forms.Form):
    name = forms.CharField(max_length=80, error_messages=dict(too_long("The name", 80), required="Give the profile a name."))
    groups = KeysField()
    columns = KeysField()
    personal = KeysField()
    may_make_maps = forms.BooleanField(required=False)
    may_get_latest = forms.BooleanField(required=False)
    latest_gap_minutes = forms.IntegerField(min_value=1, max_value=1440, required=False,
                                            error_messages=out_of_range("Minutes between two syncs", 1, 1440))
    latest_daily_limit = forms.IntegerField(min_value=1, max_value=50, required=False,
                                            error_messages=out_of_range("Most a person can ask in a day", 1, 50))

    def __init__(self, data, by, profile=None):
        super().__init__(data)
        self.by = by
        self.profile = profile

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        same = Profile.objects.filter(name__iexact=name)
        if self.profile:
            same = same.exclude(pk=self.profile.pk)
        if same.exists():
            raise ValidationError("There is already a profile with this name.")
        return name

    def clean_personal(self):
        wanted = self.cleaned_data["personal"]
        if wanted and not self.by.is_superuser:
            raise ValidationError("Only an administrator can share names, phone numbers, Aadhaar numbers or menstrual cups.")
        offered = [column["key"] for column in columns.personal_columns() + columns.cup_columns()]
        return [key for key in offered if key in wanted]

    def clean_latest_gap_minutes(self):
        return self.cleaned_data["latest_gap_minutes"] or 60

    def clean_latest_daily_limit(self):
        return self.cleaned_data["latest_daily_limit"] or 5

    def clean(self):
        """Only groups and columns that may be shared at all are kept, and columns only of a ticked group."""
        found = super().clean()
        ticked_groups, ticked = set(found.get("groups", [])), set(found.get("columns", []))
        groups, kept = [], []
        for group in columns.page_groups():
            if group["key"] not in ticked_groups:
                continue
            groups.append(group["key"])
            for column in group["columns"]:
                key = column["key"]
                if key in ticked and key not in kept and key not in columns.NEVER_KEYS and key not in columns.OWN_TICK_KEYS:
                    kept.append(key)
        found["groups"], found["columns"] = groups, kept
        return found

    def save(self):
        profile = self.profile or Profile()
        for name in ("name", "groups", "columns", "personal", "may_make_maps", "may_get_latest", "latest_gap_minutes",
                     "latest_daily_limit"):
            setattr(profile, name, self.cleaned_data[name])
        profile.save()
        return profile


class PersonProfileForm(forms.Form):
    user = forms.ModelChoiceField(User.objects.all(), error_messages={
        "required": "Choose a person.", "invalid_choice": "This account cannot be used."})
    profile = forms.ModelChoiceField(Profile.objects.all(), required=False, error_messages={
        "invalid_choice": "This profile no longer exists."})

    def __init__(self, data, by):
        super().__init__(data)
        self.by = by

    def clean(self):
        """Taking a profile away is always possible. Giving one is not, to a shared or closed account."""
        found = super().clean()
        user, profile = found.get("user"), found.get("profile")
        if not user or not profile:
            return found
        if access.is_shared(user):
            raise ValidationError("A shared login cannot use the plugin. Give each person their own account.")
        if not user.is_active:
            raise ValidationError("This account is switched off on the website.")
        if profile.personal and not self.by.is_superuser:
            raise ValidationError("Only an administrator can give a profile that shares personal details.")
        return found


class VerdictForm(forms.Form):
    verdict = forms.ChoiceField(choices=SlumVerdict.VERDICTS, error_messages={
        "required": "Choose a verdict.", "invalid_choice": "Choose a verdict from the list."})
    note = forms.CharField(max_length=500, required=False, error_messages=too_long("The note", 500))


class ReportAnswerForm(forms.Form):
    status = forms.ChoiceField(choices=(("fixed", "Fixed"), ("not_a_problem", "Not a problem")), error_messages={
        "required": "Choose an answer.", "invalid_choice": "Choose an answer from the list."})
    answer = forms.CharField(max_length=1000, required=False, error_messages=too_long("The answer", 1000))

    def clean(self):
        found = super().clean()
        if found.get("status") == "not_a_problem" and not found.get("answer"):
            raise ValidationError("Write why it is not a problem. The person who reported it sees this.")
        return found


class RequestAnswerForm(forms.Form):
    state = forms.ChoiceField(choices=(("accepted", "Accept"), ("refused", "Refuse")), error_messages={
        "required": "Choose an answer.", "invalid_choice": "Choose an answer from the list."})
    note = forms.CharField(max_length=1000, required=False, error_messages=too_long("The note", 1000))

    def clean(self):
        found = super().clean()
        if found.get("state") == "refused" and not found.get("note"):
            raise ValidationError("Write why the change is refused. The person who asked for it sees this.")
        return found


class ReleaseForm(forms.Form):
    """The file itself is read and refused by releases.save."""

    file = forms.FileField(error_messages={
        "required": "Choose the plugin's zip file.", "empty": "This file is empty. Choose the plugin's zip file."})
    message = forms.CharField(max_length=500, required=False, error_messages=too_long("What is new", 500))


class StageForm(forms.Form):
    stage = forms.ChoiceField(choices=(("pilot", "Pilot"), ("everyone", "Everyone"), ("withdrawn", "Withdrawn")), error_messages={
        "required": "Choose who gets it.", "invalid_choice": "Choose who gets it from the list."})
    users = forms.ModelMultipleChoiceField(User.objects.filter(is_active=True, qgis_profiles__isnull=False).distinct(), required=False,
                                           error_messages={"invalid_choice": "One of the chosen people has no sharing profile."})
    compulsory = forms.BooleanField(required=False)

    def clean(self):
        found = super().clean()
        if found.get("stage") == "pilot" and not found.get("users"):
            raise ValidationError("Choose at least one person for the pilot.")
        return found
