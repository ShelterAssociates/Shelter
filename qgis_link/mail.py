"""The monthly mail: surveyed houses that are not on the map, one mail per city. It holds slum names and numbers only."""

import logging

from django.conf import settings
from django.db.models import Sum

from avni.jobs.duplicates import purpose_key
from helpers.services.send_email import send_email
from master.models import City
from notification.services import contacts, reporting
from qgis_link import usage, workbook
from qgis_link.models import HouseCount

logger = logging.getLogger(__name__)
TEMPLATE = "qgis_link/house_gaps_email.html"


def marked(count, households):
    """A slum to look at first: many houses, or a large share of its households."""
    if count >= settings.QGIS_MAIL_MARK_HOUSES:
        return True
    return bool(count and households) and count * 100 >= settings.QGIS_MAIL_MARK_SHARE * households


def rows_of(city, month):
    """The city's slums with surveyed houses that are not on the map, most first, with the change since last month."""
    in_city = {"slum__" + usage.SLUM_CITY: city.pk}
    before = dict(HouseCount.objects.filter(month=usage.months_back(month, 1), **in_city)
                  .values_list("slum_id", "surveyed_not_on_map"))
    rows = []
    for slum_id, name, households, missing, extra in HouseCount.objects.filter(
            month=month, surveyed_not_on_map__gt=0, **in_city).order_by("-surveyed_not_on_map", "slum__name").values_list(
            "slum_id", "slum__name", "households", "surveyed_not_on_map", "on_map_not_surveyed"):
        rows.append({
            "name": name, "households": households, "surveyed_not_on_map": missing, "on_map_not_surveyed": extra,
            "marked": marked(missing, households), "since": change_text(missing, before.get(slum_id)),
        })
    return rows


def change_text(count, before):
    if before is None:
        return "first count"
    return "no change" if count == before else "{:+d}".format(count - before)


def city_change(city, month, total):
    last = HouseCount.objects.filter(month=usage.months_back(month, 1), **{"slum__" + usage.SLUM_CITY: city.pk}).aggregate(
        total=Sum("surveyed_not_on_map"))["total"]
    return change_text(total, last)


def send_house_gaps(month, test_to=None):
    """Mail each city with such houses to the people of its duplicates mail. Returns {city name: slums mailed}.

    With `test_to` every mail goes to that address only, marked TEST. A city without a mail list is named in the job's
    note; that is not a failure."""
    month = month.replace(day=1)
    sent, no_list = {}, []
    for city in City.objects.select_related("name").defer("shape").order_by("name__city_name"):
        name = city.name.city_name
        rows = rows_of(city, month)
        if not rows:
            continue
        to, cc, bcc = contacts.recipients_for(purpose_key(name))
        test_note = ""
        if not to:
            no_list.append(name)
        if test_to:
            test_note = "TEST - would go to: {}{}".format(", ".join(to) or "nobody yet", "; cc: " + ", ".join(cc) if cc else "")
            to, cc, bcc = [test_to], [], []
        if not to:
            continue
        with reporting.record(city=name, city_id=city.pk, key=name):
            try:
                send_city(city, month, rows, to, cc, bcc, test_note)
                sent[name] = len(rows)
            except Exception as exc:  # noqa: BLE001 - one city must not stop the others
                logger.exception("House gaps mail for %s not sent", name)
                reporting.fail(exc)
    if no_list:
        reporting.note(cities_without_mail_list=", ".join(no_list))
    return sent


def send_city(city, month, rows, to, cc, bcc, test_note):
    name, total = city.name.city_name, sum(row["surveyed_not_on_map"] for row in rows)
    counted = "1 surveyed house is" if total == 1 else "{} surveyed houses are".format(total)
    headline = "{}: {} not on the map".format(name, counted)
    send_email(
        to, "{}{}".format("[TEST] " if test_note else "", headline), template_name=TEMPLATE,
        context={
            "city": name, "headline": headline, "total": total, "rows": rows, "month": month.strftime("%B %Y"),
            "since": city_change(city, month, total), "test_note": test_note, "any_marked": any(row["marked"] for row in rows),
            "mark_houses": settings.QGIS_MAIL_MARK_HOUSES, "mark_share": settings.QGIS_MAIL_MARK_SHARE,
        },
        plain_message="{}. The attached sheet lists the house numbers.".format(headline),
        cc=cc, bcc=bcc, attachments=[workbook.house_gaps_workbook(city)])
