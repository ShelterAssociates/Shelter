"""Levels, the reasons a checker can send an item back, and the start day of every city.

Safe to run again: existing rows are left as they are, unless --reword is given.
"""

import datetime

from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand

from master.models import City
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, MONITORING, CheckPoint, CitySetting, Responsible, Step

START = datetime.date(2026, 12, 1)
DATA, ACCOUNT = "Data", "Account"
STEPS = (
    (CHALLAN, 1, "Data team", DATA),
    (CHALLAN, 2, "Accounts", ACCOUNT),
    (CHALLAN_HOUSE, 1, "Data team", DATA),
    (AGREEMENT, 1, "Data team", DATA),
    (FACTSHEET, 1, "Data team", DATA),
    (MONITORING, 1, "Data team", DATA),
)
# Usernames mailed for each group's levels and put in that group. Used only for a level with nobody named yet.
RESPONSIBLE = {DATA: ("Pratik", "Anita"), ACCOUNT: ("Sunita",)}
# Off: a challan verifies without monitoring; the invoice (A31) holds back houses with no visit. A level can still be
# set to need it in admin (Step.needs_monitoring).
NEEDS_MONITORING = ()
BLANK = ("Blank photo", "फोटो रिकामा आहे, काहीच दिसत नाही")
POINTS = (
    (CHALLAN, "CH7") + BLANK,
    (CHALLAN, "CH8", "Invalid photo: not a challan", "चुकीचा फोटो: हा चलनाचा फोटो नाही"),
    (CHALLAN, "CH1", "Photo is blurred, dark or cut off", "फोटो अस्पष्ट, अंधुक किंवा अर्धवट आहे"),
    (CHALLAN, "CH2", "Number on the challan differs from the number entered", "चलनावरील क्रमांक भरलेल्या क्रमांकापेक्षा वेगळा आहे"),
    (CHALLAN, "CH3", "Date on the challan differs from the delivery date entered",
     "चलनावरील तारीख भरलेल्या डिलिव्हरी तारखेपेक्षा वेगळी आहे"),
    (CHALLAN, "CH4", "No vendor name or stamp", "विक्रेत्याचे नाव किंवा शिक्का नाही"),
    (CHALLAN, "CH5", "Materials do not fit the phase entered", "चलनावरील साहित्य भरलेल्या फेजशी जुळत नाही"),
    (CHALLAN, "CH6", "More than one challan in one entry", "एका नोंदीत एकापेक्षा जास्त चलने आहेत"),
    (CHALLAN_HOUSE, "HS1", "House number or name is not on the challan", "चलनावर घर क्रमांक किंवा कुटुंबप्रमुखाचे नाव नाही"),
    (CHALLAN_HOUSE, "HS2", "Quantity for this house cannot be read", "या घरासाठी दिलेले प्रमाण वाचता येत नाही"),
    (AGREEMENT, "AG6") + BLANK,
    (AGREEMENT, "AG7", "Invalid photo: not this household's agreement", "चुकीचा फोटो: हे या घराचे करारपत्र नाही"),
    (AGREEMENT, "AG1", "A side is blurred, cut off or missing", "करारपत्राची एक बाजू अस्पष्ट, अर्धवट किंवा नाही"),
    (AGREEMENT, "AG2", "Name is not the head of household", "करारपत्रावरील नाव कुटुंबप्रमुखाचे नाही"),
    (AGREEMENT, "AG3", "House or slum does not match", "करारपत्रावरील घर क्रमांक किंवा वस्ती जुळत नाही"),
    (AGREEMENT, "AG4", "Not signed or thumb-marked by the family", "कुटुंबाची सही किंवा अंगठा नाही"),
    (AGREEMENT, "AG5", "Date differs from the date entered", "करारपत्रावरील तारीख भरलेल्या तारखेपेक्षा वेगळी आहे"),
    (FACTSHEET, "FS4") + BLANK,
    (FACTSHEET, "FS5", "Invalid photo: not this household", "चुकीचा फोटो: हा या घराचा फोटो नाही"),
    (FACTSHEET, "FS1", "Family photo does not show the family", "कुटुंबाच्या फोटोमध्ये कुटुंब दिसत नाही"),
    (FACTSHEET, "FS2", "Toilet photo does not show this house's completed toilet",
     "शौचालयाच्या फोटोमध्ये या घराचे पूर्ण झालेले शौचालय दिसत नाही"),
    (FACTSHEET, "FS3", "Name on the factsheet is wrong", "फॅक्टशीटवरील नाव चुकीचे आहे"),
    (MONITORING, "MO4") + BLANK,
    (MONITORING, "MO1", "Invalid photo: not this household's toilet", "चुकीचा फोटो: हे या घराचे शौचालय नाही"),
    (MONITORING, "MO2", "Phases ticked do not fit what was given", "टिक केलेले फेज दिलेल्या साहित्याशी जुळत नाहीत"),
    (MONITORING, "MO3", "Answers about use or repair look wrong", "वापर व दुरुस्तीबद्दलची उत्तरे चुकीची वाटतात"),
)


def seed(reword=False):
    made = {"levels": 0, "points": 0, "cities": 0}
    groups = {name: Group.objects.get_or_create(name=name)[0] for name in (DATA, ACCOUNT)}
    for kind, order, name, group in STEPS:
        _, created = Step.objects.get_or_create(kind=kind, city=None, order=order, defaults={
            "name": name, "group": groups[group], "needs_monitoring": (kind, order) in NEEDS_MONITORING})
        made["levels"] += created
    for position, (kind, code, text, text_mr) in enumerate(POINTS, start=1):
        values = {"kind": kind, "text": text, "text_mr": text_mr, "order": position}
        if reword:
            _, created = CheckPoint.objects.update_or_create(code=code, defaults=values)
        else:
            _, created = CheckPoint.objects.get_or_create(code=code, defaults=values)
        made["points"] += created
    made["people"], made["missing"] = name_responsible(groups)
    for city in City.objects.all():
        _, created = CitySetting.objects.get_or_create(city=city, defaults={"verify_from": START})
        made["cities"] += created
    return made


def name_responsible(groups):
    """Name the default people on every level that has nobody yet, and put them in its group."""
    named, missing = 0, set()
    for step in Step.objects.filter(city=None, responsible__isnull=True).select_related("group"):
        for username in RESPONSIBLE.get(step.group.name if step.group else "", ()):
            user = User.objects.filter(username=username, is_active=True).first()
            if user is None:
                missing.add(username)
                continue
            user.groups.add(groups[step.group.name])
            Responsible.objects.create(step=step, user=user)
            named += 1
    return named, ", ".join(sorted(missing)) or "nobody"


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--reword", action="store_true", help="Set every reason's wording and order back to the defaults")
        parser.add_argument("--no-monitoring-gate", action="store_true",
                            help="Let challans be verified before their houses are monitored: switch Needs monitoring off on "
                                 "every challan level (the invoice holds unmonitored houses instead)")

    def handle(self, *args, **options):
        if options["no_monitoring_gate"]:
            changed = Step.objects.filter(kind=CHALLAN, needs_monitoring=True).update(needs_monitoring=False)
            self.stdout.write("Needs monitoring switched off on {} challan level(s)".format(changed))
            return
        made = seed(reword=options["reword"])
        self.stdout.write("{levels} levels, {points} points, {cities} cities added; {people} responsible named "
                          "(not found: {missing})".format(**made))
