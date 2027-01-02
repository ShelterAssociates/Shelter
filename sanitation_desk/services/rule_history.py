"""The rules of every AVNI form, kept by date.

The nightly form cache refresh stores each form's export in AvniForm.definition.
`snapshot` runs after it and keeps one row per distinct rule text, so the table
is the history of every rule change. The desk copies some of those rules in
Python (register_rules); `notice` says when a copied rule has changed in AVNI
since it was copied.
"""

import hashlib

from django.utils import timezone

from avni.models import AvniForm
from sanitation_desk.models import FormRuleSnapshot
from sanitation_desk.services import days, register

FORM_RULES = ("validationRule", "decisionRule", "visitScheduleRule", "editFormRule", "checklistsRule", "taskScheduleRule")

# Fingerprints of the AVNI rules the desk's Python checks were copied from (production, 2026-12-17; Households served
# 2026-12-18; save rule 2026-12-24).
# Change these only after re-reading the rule in AVNI and updating the Python copy.
PORTED = {
    register.FORM_UUID: {
        "form:validationRule": "843a44081ad6920cb6ab7081f9d43c894085339c64558caa1ed5f63e8c1bf04c",   # E6 per phase + E7 no comma, 2026-12-24
        "question:885b1901-93f4-44ff-8495-73c3e0607a81": "9ea496a7562f8e14d1befe825a13f3d2921e56154a62c5cf1da6113ecc2b54ee",
        "question:b87af9ef-c9b3-4f58-930d-060defc240d9": "47c8dfe151a11f3a915d825efccc4acf8212375251467ae92cb6c4496a6e7803",
        # Households served: + shifted material (W11), 2026-12-18; + extra deliveries and the original challan, 2026-12-31;
        # extra deliveries of every household, 2027-01-02
        "question:7f153327-8ded-47f7-9820-60d9832c28a8": "d9ca5b8332e237426c984c2bdb621e0a655691d295e57d311a1870bd2b6a9dd8",
    },
}


def fingerprint(rule_text):
    return hashlib.sha256((rule_text or "").strip().encode("utf-8")).hexdigest()


def rules_of(definition):
    """[(place, label, rule text)] for every non-empty rule of a form export; voided questions are left out."""
    found = []
    for name in FORM_RULES:
        if (definition.get(name) or "").strip():
            found.append(("form:" + name, name, definition[name]))
    for group in definition.get("formElementGroups") or ():
        if group.get("voided"):
            continue
        if (group.get("rule") or "").strip():
            found.append(("page:" + group["uuid"], "Page: " + (group.get("name") or ""), group["rule"]))
        for element in group.get("formElements") or ():
            if element.get("voided") or not (element.get("rule") or "").strip():
                continue
            label = (element.get("concept") or {}).get("name") or element.get("name") or ""
            found.append(("question:" + element["uuid"], label, element["rule"]))
    return found


def snapshot(now=None):
    """Store every rule that is new or changed; move `last_seen` on the rest. {"new": n, "seen": n}."""
    now = now or timezone.now()
    counts = {"new": 0, "seen": 0}
    for form in AvniForm.objects.filter(is_active=True).exclude(definition__isnull=True):
        if not isinstance(form.definition, dict):
            continue
        for place, label, text in rules_of(form.definition):
            digest = fingerprint(text)
            moved = FormRuleSnapshot.objects.filter(form_uuid=form.uuid, place=place, sha256=digest).update(
                last_seen=now, label=label[:500], form_name=form.name)
            if moved:
                counts["seen"] += 1
                continue
            FormRuleSnapshot.objects.create(
                form_uuid=form.uuid, form_name=form.name, place=place, label=label[:500], rule_text=text,
                sha256=digest, first_seen=now, last_seen=now,
            )
            counts["new"] += 1
    return counts


def current(form_uuid):
    """The rule in force at each place of a form: the row seen most recently, for places the latest refresh still saw.

    A rule removed in AVNI is not seen again, so it is not current any more.
    """
    rows = list(FormRuleSnapshot.objects.filter(form_uuid=form_uuid).order_by("last_seen", "first_seen"))
    if not rows:
        return []
    latest = max(row.last_seen for row in rows)
    newest = {}
    for row in rows:
        newest[row.place] = row
    return sorted((row for row in newest.values() if row.last_seen == latest), key=lambda row: row.place)


def history(form_uuid):
    """{place: [rows, oldest first]} for the places whose rule changed at least once."""
    places = {}
    for row in FormRuleSnapshot.objects.filter(form_uuid=form_uuid).order_by("last_seen", "first_seen"):
        places.setdefault(row.place, []).append(row)        # oldest first by when it was last in force
    return {place: rows for place, rows in places.items() if len(rows) > 1}


def notice(form_uuid, ported=None):
    """Text for the screen when a copied rule no longer matches AVNI; empty when all match or nothing is stored yet."""
    wanted = (PORTED if ported is None else ported).get(form_uuid) or {}
    now = current(form_uuid)
    changed = [row for row in now if row.place in wanted and row.sha256 != wanted[row.place]]
    held = {row.place for row in now}
    removed = [place for place in wanted if now and place not in held]
    if removed:
        return "A rule the desk copies was removed from the form in AVNI ({}). These checks may be out of date.".format(
            ", ".join(sorted(removed)))
    if not changed:
        return ""
    since = max(row.first_seen for row in changed)
    return "The form's rules changed in AVNI on {} ({}). These checks may be out of date.".format(
        days.show(since), ", ".join(sorted(row.label for row in changed)))
