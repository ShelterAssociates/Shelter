"""The office's forms. Path steps, answers to pick from and conditions come as repeated fields and are read by their services."""

from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError

from appraisal import constants as c
from appraisal.access import would_be_near
from appraisal.models import Level, Part, Person, Question, Round, StaffGroup, Team
from appraisal.services import people, questions
from helpers.financial_year import current_financial_year, financial_year_choices


class DayInput(forms.DateInput):
    input_type = "date"

    def __init__(self, attrs=None):
        super().__init__(attrs, format="%Y-%m-%d")


def dressed(form):
    """The site's field classes on every box."""
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple, forms.RadioSelect)):
            continue
        widget.attrs.setdefault("class", "ph-select" if isinstance(widget, forms.Select) else "ph-input")


NOT_BY_YOU = ("This person would be on your level, or report to you or to your boss, and could be asked about you. "
              "Somebody else of the office has to do that.")
OWN_LOCKED = ("username", "boss", "level", "team", "groups")
NEAR_LOCKED = ("personal_email", "mobile", "username", "boss", "level", "is_active")


class PersonForm(forms.ModelForm):
    username = forms.CharField(label="Login of this site", required=False, max_length=150,
                               help_text="Only for somebody who signs in to this site. Others use their mailed link.")
    groups = forms.ModelMultipleChoiceField(StaffGroup.objects.all(), required=False, widget=forms.CheckboxSelectMultiple)
    field_names = forms.CharField(label="AVNI names", required=False, widget=forms.TextInput, max_length=600,
                                  help_text="The login name on the challans and agreements this person fills. Several with a comma.")

    class Meta:
        model = Person
        fields = ("name", "designation", "personal_email", "mobile", "boss", "level", "team", "language", "is_active")
        labels = {"personal_email": "Personal email", "mobile": "Personal mobile", "boss": "Reports to", "is_active": "Works here"}
        help_texts = {"personal_email": "The link and the password go here. Shown only on this page.",
                      "mobile": "For the WhatsApp button. Shown only on this page.", "boss": "Empty for the top of the hierarchy."}

    def __init__(self, *args, own=False, near=False, me=None, **kwargs):
        """me: the office member's entry on the staff list; own: this is that entry; near: somebody who could write on their form (see access.could_write_on).
        What would let them write in that person's name, or choose who checks them, is changed by a colleague."""
        super().__init__(*args, **kwargs)
        self.me, self.near = me, near
        others = Person.objects.exclude(pk=self.instance.pk)
        self.fields["boss"].queryset = others.filter(is_active=True) | others.filter(pk=self.instance.boss_id)
        self.fields["boss"].empty_label = "Nobody"
        self.fields["level"].empty_label = self.fields["team"].empty_label = "Not set"
        self.fields["mobile"].max_length, self.fields["mobile"].validators = 20, []
        self.fields["mobile"].widget = forms.TextInput(attrs={"type": "tel", "maxlength": 20, "autocomplete": "off"})
        self.fields["personal_email"].widget.attrs["autocomplete"] = "off"
        self.fields["username"].widget.attrs.update(list="logins", autocomplete="off")
        self.fields["field_names"].widget.attrs.update(list="names", autocomplete="off")
        if self.instance.pk:
            self.initial["groups"] = list(self.instance.memberships.values_list("group_id", flat=True))
            self.initial["field_names"] = ", ".join(self.instance.field_names.values_list("name", flat=True))
            self.initial["username"] = self.instance.user.get_username() if self.instance.user else ""
        for name in OWN_LOCKED if own else NEAR_LOCKED if near else ():
            self.fields[name].disabled = True
            self.fields[name].help_text = "Somebody else of the office has to change this{}.".format(" on your own entry" if own else "")
        dressed(self)

    def clean_personal_email(self):
        return people.clean_email(self.cleaned_data["personal_email"])

    def clean_mobile(self):
        return people.clean_mobile(self.cleaned_data["mobile"])

    def clean_field_names(self):
        return people.clean_field_names(self.cleaned_data["field_names"])

    def clean_username(self):
        name = self.cleaned_data["username"].strip()
        if not name:
            return None
        user = User.objects.filter(username=name).first()
        if user is None:
            raise ValidationError("There is no login {} on this site.".format(name))
        other = Person.objects.filter(user=user).exclude(pk=self.instance.pk).first()
        if other:
            raise ValidationError("This login already belongs to {}.".format(other.name))
        return user

    def clean(self):
        found = super().clean()
        wanted = Person(pk=self.instance.pk, boss=found.get("boss"), level=found.get("level"))
        if not self.near and would_be_near(self.me, wanted):
            raise ValidationError(NOT_BY_YOU)
        return found

    def store(self, who):
        """Saves through the service, which checks circles and doubles. Its ValidationError becomes a message of the form."""
        person = self.instance
        person.user = self.cleaned_data["username"]
        return people.save(who, person, list(self.cleaned_data["groups"]), self.cleaned_data["field_names"])


class PartForm(forms.ModelForm):
    class Meta:
        model = Part
        fields = ("name", "name_mr", "name_hi", "order", "replaces", "is_active")
        labels = {"name_mr": "Name in Marathi", "name_hi": "Name in Hindi (optional)", "order": "Place", "replaces": "Only this part", "is_active": "In use"}
        help_texts = {"replaces": "Whoever gets this part gets no other questions.", "order": "1 comes first in the form."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        dressed(self)


class QuestionForm(forms.ModelForm):
    class Meta:
        model = Question
        fields = ("code", "order", "topic_en", "topic_mr", "title_en", "title_mr", "text_en", "text_mr", "topic_hi", "title_hi", "text_hi", "kind", "asked", "required", "allow_na",
                  "max_chars", "min_value", "max_value", "scored", "max_mark", "show_match", "to_settle", "is_active")
        labels = {
            "order": "Place in this part", "topic_en": "Topic", "topic_mr": "Topic in Marathi", "title_en": "Question", "title_mr": "Question in Marathi",
            "text_en": "Explanation", "text_mr": "Explanation in Marathi", "topic_hi": "Topic in Hindi (optional)", "title_hi": "Question in Hindi (optional)",
            "text_hi": "Explanation in Hindi (optional)", "kind": "Type", "asked": "Who answers", "required": "Needs an answer",
            "allow_na": "Can be left out", "max_chars": "Most characters", "min_value": "Lowest", "max_value": "Highest", "scored": "Counts in the mark",
            "max_mark": "Most marks", "show_match": "Show it if", "to_settle": "Open point", "is_active": "In use"}
        help_texts = {
            "scored": "", "order": "", "required": "", "is_active": "", "code": "A short name that never changes, like 9A.", "allow_na": "Offers Does not apply; for a senior, I cannot say.",
            "max_mark": "The most a senior can give. 0: the senior only reads it.", "to_settle": "Something still to decide. Asked before an evaluation starts."}
        widgets = {"text_en": forms.Textarea(attrs={"rows": 2}), "text_mr": forms.Textarea(attrs={"rows": 2, "lang": "mr"}), "text_hi": forms.Textarea(attrs={"rows": 2, "lang": "hi"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["max_chars"] = forms.IntegerField(label="Most characters", help_text="Up to {}.".format(c.MAX_TEXT_LENGTH))
        self.fields["max_mark"].required = self.fields["max_chars"].required = False
        dressed(self)

    def clean_code(self):
        if not questions.CODE.match(self.cleaned_data["code"]):
            raise ValidationError(questions.CODE_WORDS)
        return self.cleaned_data["code"]

    def clean_max_mark(self):
        value = self.cleaned_data["max_mark"] or 0
        if not 0 <= value <= 999:
            raise ValidationError("From 0 to 999.")
        return value

    def clean_max_chars(self):
        value = self.cleaned_data["max_chars"]
        if value is None:
            return c.DEFAULT_TEXT_LENGTH
        if not 1 <= value <= c.MAX_TEXT_LENGTH:
            raise ValidationError("From 1 to {}.".format(c.MAX_TEXT_LENGTH))
        return value


NOTICES_TOGETHER = {
    "notice_en": "Your answers are read only by the appraisal office and by management. They are used only for your appraisal. For a complaint or a case of "
                 "harassment, please do not use this form: speak to the office.",
    "notice_mr": "तुमची उत्तरे फक्त मूल्यमापन कार्यालय आणि व्यवस्थापन वाचतात. ती फक्त तुमच्या मूल्यमापनासाठी वापरली जातात. तक्रार किंवा छळाची बाब असल्यास कृपया हा फॉर्म "
                 "वापरू नका; थेट कार्यालयाशी बोला."}
NOTICES = {"notice_en": c.NOTICE_EN, "notice_mr": c.NOTICE_MR}


class RoundForm(forms.ModelForm):
    WAYS = ((False, "Seniors check step by step, colleagues beside them"), (True, "Everybody together, one report per person"))
    FEEDBACK = ("feedback_on", "feedback_choose", "feedback_same", "feedback_least")
    WEIGHTS = ("weight_seniors", "weight_same", "weight_below")
    # Kept from the start on: nobody sets these after seeing a result, and two results cannot be compared.
    FIXED = ("year", "together", "levels", "lock_each", "feedback_on", "feedback_same", "feedback_least") + WEIGHTS
    # These do nothing where everybody is counted together; they are not asked and stay as they are.
    STEPS_ONLY = ("checks_due", "levels", "feedback_on", "feedback_choose", "feedback_same") + WEIGHTS
    LEAST_STEPS, LEAST_TOGETHER = c.LEAST_GIVERS, c.LEAST_TOGETHER
    LIMITS = {"levels": (1, c.MAX_STEPS), "feedback_same": (0, 30), "feedback_least": (c.LEAST_GIVERS, 10),
              "weight_seniors": (0, 100), "weight_same": (0, 100), "weight_below": (0, 100)}

    class Meta:
        model = Round
        fields = ("together", "name", "year", "answers_due", "checks_due", "papers_from", "papers_until", "levels", "lock_each", "feedback_on", "feedback_choose",
                  "feedback_same", "feedback_least", "weight_seniors", "weight_same", "weight_below", "notice_en", "notice_mr")
        labels = {
            "answers_due": "Own answers until", "checks_due": "Seniors' marks until", "papers_from": "Count papers from", "papers_until": "Count papers until",
            "levels": "Usual way up", "lock_each": "Lock every answer at once", "feedback_on": "Ask colleagues for feedback",
            "feedback_choose": "People may pick somebody themselves", "feedback_same": "Colleagues of the same level",
            "feedback_least": "Fewest people before a result shows", "weight_seniors": "Weight of the seniors", "weight_same": "Weight of the same level",
            "weight_below": "Weight of those below", "notice_en": "Text before the first question",
            "notice_mr": "The same text in Marathi"}
        help_texts = {
            "papers_from": "Challans and agreements filled in these days are counted.", "levels": "How many levels above check somebody without a checking path.",
            "feedback_least": "", "lock_each": "Off: answers can be corrected until Send. On: each answer is final once confirmed.",
            "feedback_on": "Direct reports and colleagues of the same level say how they see a person.",
            "feedback_choose": "Everybody may also give feedback about up to {} people of their own choice.".format(c.MOST_CHOSEN),
            "feedback_same": "How many of them are asked about each person. Everybody who reports to the person is asked anyway.",
            "weight_seniors": "How much the final mark of the seniors counts in the 360 mark.",
            "weight_same": "How much the colleagues of the same level count.", "weight_below": "How much the people below count."}
        widgets = {name: DayInput() for name in ("answers_due", "checks_due", "papers_from", "papers_until")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        fixed = bool(self.instance.started_at)
        self.together_now = self.instance.together if fixed else self.data.get(self.add_prefix("together"), str(self.instance.together)) == "True"
        self.fields["together"] = forms.TypedChoiceField(label="How people are evaluated", choices=self.WAYS, coerce=lambda value: value == "True",
                                                         required=False, widget=forms.RadioSelect)
        self.initial["together"] = str(self.instance.together)
        self.limits = dict(self.LIMITS, feedback_least=(c.LEAST_TOGETHER if self.together_now else c.LEAST_GIVERS, 10))
        self.fields["year"] = forms.TypedChoiceField(label="Year", coerce=int, choices=financial_year_choices(), initial=current_financial_year())
        for name, (lowest, highest) in self.limits.items():
            self.fields[name].widget.attrs.update(min=lowest, max=highest)
        for name in ("notice_en", "notice_mr"):
            self.fields[name].widget = forms.Textarea(attrs={"rows": 4})
        if fixed:
            for name in self.FIXED:
                self.fields[name].disabled = True
        dressed(self)

    def clean(self):
        found = super().clean()
        found["together"] = self.together_now
        if self.together_now:
            for name in self.STEPS_ONLY:
                self.errors.pop(name, None)
                found[name] = getattr(self.instance, name)
            found["checks_due"] = found.get("answers_due") or found["checks_due"]
        usual, other = (NOTICES_TOGETHER, NOTICES) if self.together_now else (NOTICES, NOTICES_TOGETHER)
        found.update({name: usual[name] for name in usual if found.get(name) == other[name]})
        for name, (lowest, highest) in self.limits.items():
            if name in found and not lowest <= found[name] <= highest:
                self.add_error(name, "From {} to {}.".format(lowest, highest))
        weights = [found.get(name) for name in self.WEIGHTS]
        if None not in weights and sum(weights) != 100:
            self.add_error(self.WEIGHTS[-1], "The three weights must be 100 together. Now they are {}.".format(sum(weights)))
        for first, last, text in (("answers_due", "checks_due", "The seniors' day cannot be before the day for the own answers."),
                                  ("papers_from", "papers_until", "This day cannot be before the first one.")):
            if found.get(first) and found.get(last) and found[first] > found[last]:
                self.add_error(last, text)
        return found


class NameForm(forms.Form):
    """Adds or renames one level, team or group."""

    MODELS = {"level": Level, "team": Team, "group": StaffGroup}
    kind = forms.ChoiceField(choices=[(name, name) for name in MODELS])
    name = forms.CharField(max_length=80)
    rank = forms.IntegerField(required=False, min_value=1, max_value=99)
