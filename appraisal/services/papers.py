"""Challans and agreements a person filled, and how many the data team sent back (data verification).

Papers carry the filler's AVNI name; a person's AVNI names are confirmed by the office on their page. Without one the
answer is "not known", never 0. A challan counts once however many of its houses were sent back, as on the data
verification overview. Only papers filled in the period count, so sent back is never more than filled.
"""

import datetime
from collections import Counter

from django.db.models import Min
from django.utils import timezone

from appraisal.models import FieldName
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE, WITHDRAWN, CitySetting, Event, Item


def checking_since():
    """The first day any city's papers were checked, or None."""
    return CitySetting.objects.aggregate(day=Min("verify_from"))["day"]


def day_start(day):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


def unmatched(limit=200):
    """AVNI names on papers that no person has yet, with how many papers, most first."""
    known = set(FieldName.objects.values_list("name", flat=True))
    names = Counter()
    for name in Item.objects.filter(kind__in=(CHALLAN, AGREEMENT)).exclude(uploaded_by="").values_list("uploaded_by", flat=True):
        names[name.strip().lower()] += 1
    return [(name, count) for name, count in names.most_common() if name not in known][:limit]


def figures(people_names, since, until):
    """{person id: figures} for {person id: [AVNI names]}. People without a name get {"known": False}."""
    started = checking_since()
    owner = {name: person_id for person_id, names in people_names.items() for name in names}
    found = {}
    for person_id, names in people_names.items():
        found[person_id] = {
            "known": bool(names), "since": since.isoformat(), "until": until.isoformat(),
            "checked_since": started.isoformat() if started else "", "challans": 0, "challans_back": 0, "agreements": 0,
            "agreements_back": 0, "reasons": [],
        }
    if not owner or started is None or started > until:
        for row in found.values():
            row["nothing_checked"] = started is None or started > until
        return found

    papers, item_paper = {}, {}
    rows = Item.objects.filter(kind__in=(CHALLAN, AGREEMENT)).exclude(status=WITHDRAWN).exclude(uploaded_by="").values_list(
        "id", "kind", "record_uuid", "uploaded_by", "uploaded_on", "first_seen")
    first, last = day_start(max(since, started)), day_start(until + datetime.timedelta(days=1))
    for item_id, kind, record, by, uploaded_on, first_seen in rows:
        person_id = owner.get(by.strip().lower())
        if person_id is None or not first <= (uploaded_on or first_seen) < last:
            continue
        key = (CHALLAN, record) if kind == CHALLAN else (AGREEMENT, item_id)
        papers[key] = person_id
        item_paper[item_id] = key
        found[person_id]["challans" if kind == CHALLAN else "agreements"] += 1
    challans = [record for kind, record in papers if kind == CHALLAN]
    # A house taken off the challan later still counts: the challan was sent back because of it.
    for item_id, record in Item.objects.filter(kind=CHALLAN_HOUSE, record_uuid__in=challans).values_list("id", "record_uuid"):
        item_paper[item_id] = (CHALLAN, record)

    back, reasons = set(), {person_id: Counter() for person_id in found}
    for item_id, points in Event.objects.filter(kind="rejected", item_id__in=list(item_paper)).values_list("item_id", "points"):
        key = item_paper[item_id]
        back.add(key)
        reasons[papers[key]].update(code for code, right in (points or {}).items() if right is False)
    for key in back:
        found[papers[key]]["challans_back" if key[0] == CHALLAN else "agreements_back"] += 1
    texts = reason_texts()
    for person_id, counts in reasons.items():
        found[person_id]["reasons"] = [[texts.get(code, code), count] for code, count in counts.most_common(3)]
    return found


def reason_texts():
    from verification.services.present import point_texts

    return point_texts()


def for_forms(forms, round):
    """{form id: figures}: the copy kept with a finished form, otherwise worked out now. A copy without a known AVNI name
    is worked out again, so a name set later still helps."""
    live = [form for form in forms if not form.papers.get("known")]
    names = {form.person_id: [] for form in live}
    for person_id, name in FieldName.objects.filter(person_id__in=list(names)).values_list("person_id", "name"):
        names[person_id].append(name)
    now = figures(names, round.papers_from, round.papers_until) if live else {}
    return {form.id: form.papers if form.papers.get("known") else now[form.person_id] for form in forms}
