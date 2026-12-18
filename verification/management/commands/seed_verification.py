"""Levels, points to confirm and the start day of every city. Safe to run again: existing rows are left as they are."""

import datetime

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand

from master.models import City
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, FACTSHEET, MONITORING, CheckPoint, CitySetting, Step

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
# Accounts verify a challan only once every house on it has a monitoring visit for that phase.
NEEDS_MONITORING = ((CHALLAN, 2),)
POINTS = (
    (CHALLAN, "CH1", "Photo is clear and complete", "फोटो स्पष्ट आणि पूर्ण आहे"),
    (CHALLAN, "CH2", "Number on the challan is the number entered", "चलनावरील क्रमांक आणि भरलेला क्रमांक एकच आहे"),
    (CHALLAN, "CH3", "Date on the challan is the delivery date entered", "चलनावरील तारीख आणि भरलेली डिलिव्हरी तारीख एकच आहे"),
    (CHALLAN, "CH4", "Vendor name or stamp is visible", "विक्रेत्याचे नाव किंवा शिक्का दिसतो"),
    (CHALLAN, "CH5", "Materials on the challan fit the phase entered", "चलनावरील साहित्य भरलेल्या फेजशी जुळते"),
    (CHALLAN, "CH6", "The entry holds one challan only", "एका नोंदीत एकच चलन आहे"),
    (CHALLAN_HOUSE, "HS1", "House number or head of household is written on the challan",
     "चलनावर घर क्रमांक किंवा कुटुंबप्रमुखाचे नाव लिहिले आहे"),
    (CHALLAN_HOUSE, "HS2", "Quantity for this house is readable", "या घरासाठी दिलेले प्रमाण वाचता येते"),
    (AGREEMENT, "AG1", "Both sides are clear", "करारपत्राच्या दोन्ही बाजू स्पष्ट आहेत"),
    (AGREEMENT, "AG2", "Name on the agreement is the head of household", "करारपत्रावरील नाव कुटुंबप्रमुखाचे आहे"),
    (AGREEMENT, "AG3", "House and slum on the agreement match", "करारपत्रावरील घर क्रमांक आणि वस्ती जुळते"),
    (AGREEMENT, "AG4", "Signed or thumb-marked by the family", "कुटुंबाची सही किंवा अंगठा आहे"),
    (AGREEMENT, "AG5", "Date on the agreement is the date entered", "करारपत्रावरील तारीख आणि भरलेली तारीख एकच आहे"),
    (FACTSHEET, "FS1", "Family photo shows the family", "कुटुंबाच्या फोटोमध्ये कुटुंब दिसते"),
    (FACTSHEET, "FS2", "Toilet photo shows a completed toilet of this house",
     "शौचालयाच्या फोटोमध्ये या घराचे पूर्ण झालेले शौचालय दिसते"),
    (FACTSHEET, "FS3", "Name on the factsheet is right", "फॅक्टशीटवरील नाव बरोबर आहे"),
    (MONITORING, "MO1", "Photo shows this household's toilet", "फोटोमध्ये याच घराचे शौचालय दिसते"),
    (MONITORING, "MO2", "The phases ticked fit what was given", "टिक केलेले फेज दिलेल्या साहित्याशी जुळतात"),
    (MONITORING, "MO3", "Answers about use and repair look right", "वापर व दुरुस्तीबद्दलची उत्तरे योग्य वाटतात"),
)


def seed():
    made = {"levels": 0, "points": 0, "cities": 0}
    groups = {name: Group.objects.get_or_create(name=name)[0] for name in (DATA, ACCOUNT)}
    for kind, order, name, group in STEPS:
        _, created = Step.objects.get_or_create(kind=kind, city=None, order=order, defaults={
            "name": name, "group": groups[group], "needs_monitoring": (kind, order) in NEEDS_MONITORING})
        made["levels"] += created
    for position, (kind, code, text, text_mr) in enumerate(POINTS, start=1):
        _, created = CheckPoint.objects.get_or_create(
            code=code, defaults={"kind": kind, "text": text, "text_mr": text_mr, "order": position})
        made["points"] += created
    for city in City.objects.all():
        _, created = CitySetting.objects.get_or_create(city=city, defaults={"verify_from": START})
        made["cities"] += created
    return made


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        made = seed()
        self.stdout.write("{levels} levels, {points} points, {cities} cities added".format(**made))
