"""Set up the curated map filters the mobile app offers: the form filters and the answer filters.

Version 1 of the preset listed every active form of three subject types, which gave the dropdown
46 rows on the Household map, several of them the same thing twice. Version 2 lists only the forms
the teams have used in the last six months, keeps the old and the new toilet form apart, and names
the questions worth colouring the map by.

Safe to re-run: every row is looked up before it is created, and anything an admin has since
changed by hand is left alone. Version 1 is not touched.

Nothing reaches a phone until it is asked for:
  seed_map_filters                                        prepares version 2; phones keep version 1
  seed_map_filters --slum <id> --with-answer-filters      trial on one slum (answer filters go everywhere)
  seed_map_filters --global-scope --with-answer-filters   go live
To go back, switch version 2 off in the admin (Map filter presets) and the new rows off under Map filters.

Run it after the AVNI form cache has been refreshed at least once, because every item points at a
cached form. It makes no calls to AVNI itself.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from avni import filter_menu
from avni.metadata import active_mappings
from avni.models import (DATE_QUESTION, AvniFilterPreset, AvniFilterPresetItem, AvniFilterPresetScope,
                         AvniFollowUpRule, AvniFormQuestion, AvniMapFilter, AvniStageFilter)
from master.models import City, Slum

DEFAULT_NAME = "Shelter default"
PRESET_VERSION = 2

HOUSEHOLD = "Household"
DETAILED = "Detailed Socio Economic Survey"
MEMBER = "Family Member"
SANITATION = "Sanitation program"
MENSTRUAL_HYGIENE = "Menstrual hygiene"

DAILY_REPORTING = (HOUSEHOLD, SANITATION, "Daily Reporting")
TRACKING = (HOUSEHOLD, SANITATION, "Toilet Material & Construction Tracking")
OHOT_PRE = (HOUSEHOLD, SANITATION, "OHOT Pre Impact Assessment")
OHOT_POST = (HOUSEHOLD, SANITATION, "OHOT Post Impact Assessment")
MHM_PRE = (MEMBER, MENSTRUAL_HYGIENE, "MHM Pre Impact Assessment")
MHM_POST = (MEMBER, MENSTRUAL_HYGIENE, "MHM Post Impact Assessment")

# (subject type, program, encounter type) -> how the form is offered. Only these reach the phone:
# every form listed is read for every house when the filters are built, so a form nobody fills
# costs time on a large slum and adds a row nobody uses.
#   required  counts for the "Required forms" filter
#   label     shown instead of the encounter type name
#   show      False keeps the form out of the dropdown (it is only there for its pre/post pair)
#   anchor    the date question a date window compares against, instead of the visit's own date
FORMS = [
    ((HOUSEHOLD, "", "Water"), {"required": True}),
    ((HOUSEHOLD, "", "Waste"), {"required": True}),
    ((HOUSEHOLD, "", "Sanitation"), {"required": True}),
    ((HOUSEHOLD, "", "Electricity"), {"required": True}),
    ((HOUSEHOLD, "", "Monitoring Form"), {}),
    ((HOUSEHOLD, "", "Property tax"), {}),
    (DAILY_REPORTING, {"label": "Toilet (old form)", "anchor": "Date of agreement"}),
    (TRACKING, {"label": "Toilet (new form)", "anchor": "Date of agreement"}),
    ((HOUSEHOLD, SANITATION, "Family factsheet"), {}),
    (OHOT_PRE, {"label": "OHOT impact pre/post", "show": False}),
    (OHOT_POST, {"show": False}),
    ((DETAILED, "", "Water INP"), {"required": True}),
    ((DETAILED, "", "Waste INP"), {"required": True}),
    ((DETAILED, "", "Sanitation INP"), {"required": True}),
    ((DETAILED, "", "Electricity INP"), {"required": True}),
    ((DETAILED, "", "Housing INP"), {"required": True}),
    ((DETAILED, "", "Monitoring Form"), {}),
    ((MEMBER, MENSTRUAL_HYGIENE, ""), {"anchor": "Date of menstrual cup giving"}),
    ((MEMBER, MENSTRUAL_HYGIENE, "Menstrual hygiene Follow-up"), {}),
    (MHM_PRE, {"label": "MHM impact pre/post", "show": False}),
    (MHM_POST, {"show": False}),
]
MEMBER_SUBJECT_TYPES = [MEMBER]

# A pre-impact form and the post form that should follow it: one "pre only / both / post only" filter.
PAIRS = [(OHOT_PRE, OHOT_POST), (MHM_PRE, MHM_POST)]

# Toilet construction, in the order the mastersheet tracks it. A house shows the furthest stage it
# has a date for; a cancelled agreement wins over any progress.
PROGRESS_STAGES = [
    ("Agreement done", "#F1C40F"),
    ("Septic tank given", "#E67E22"),
    ("Phase 1 material", "#E74C3C"),
    ("Phase 2 material", "#9B59B6"),
    ("Phase 3 door", "#3498DB"),
    ("Construction started", "#1ABC9C"),
    ("Toilet complete", "#1F8A4C"),
]
CANCELLED_STAGE = ("Agreement cancelled", "Date on which agreement is cancelled", "#7F8C8D")

# The date question(s) that say a stage was reached, per toilet form. The old form records every
# material on its own date, so a phase is reached when any of its materials has one; the phases
# are grouped as avni/sync/program_encounters.py groups them for the mastersheet.
STAGE_QUESTIONS = {
    DAILY_REPORTING: {
        "Agreement done": ["Date of agreement"],
        "Septic tank given": ["Date on which septic tank is given"],
        "Phase 1 material": [
            "Date on which bricks are given",
            "Date on which sand is given",
            "Date on which crush sand is given",
            "Date on which river sand is given",
            "Date on which cement is given",
            "Date on which Pre mix plaster are given ?",
            "Date on which Sanala are given ?",
        ],
        "Phase 2 material": [
            "Date on which other hardware items are given",
            "Date on which pan is given",
            "Date on which Tiles are given",
        ],
        "Phase 3 door": ["Date on which door is given"],
        "Construction started": ["Date on which toilet construction has started"],
        "Toilet complete": ["Date on which toilet construction is complete"],
    },
    TRACKING: {
        "Agreement done": ["Date of agreement"],
        "Septic tank given": ["Date on which septic tank is given"],
        "Phase 1 material": ["Phase 1 delivery date (latest)"],
        "Phase 2 material": ["Phase 2 delivery date (latest)"],
        "Phase 3 door": ["Date on which door is given"],
        "Construction started": ["Date on which toilet construction has started"],
        "Toilet complete": ["Date on which toilet construction is complete"],
    },
}

# The questions the map can be coloured by, in dropdown order. Chosen from what was answered in
# the last six months with answers that actually differ; caste, religion, income and the member
# questions are left out on purpose. The app offers a question only on the map whose forms carry
# it and only to a worker whose AVNI groups may view that form.
MAP_FILTERS = [
    "Functioning of the structure",
    "Type of structure occupancy_1",
    "Type of structure of the house_1",
    "Name of the surveyor(coded)",
    "Do you have a toilet at home?",
    "Current place of defecation",
    "Are you interested in an individual toilet ?",
    "Can individual toilet be connected ?",
    "Can individual toilet be connected",
    "Do you have a metered connection ?",
    "Do you have pipe water connection at home?",
    "What is the source of drinking water ?",
    "How do you dispose your solid waste ?",
    "How do you dispose your solid waste",
    "Do you segregated wet and dry garbage at source?",
    "Would like to engage in a housing programme, under the PMAY ?",
    "Do you have any problems due to leakage/moulds in rains ?",
    "Whether toilet is Completed ?",
    "Construction status",
    "Material given so far",
    "Use of toilet",
    "Construction stage ?",
    "Toilet in Use ?",
]

# A repeated visit and when it may stop. The cup rule the MHM team works to: two follow-ups running
# that say the cup was used and no more are needed; three that say it was not and the cup is taken
# back. Needs an app build that knows follow-up rules (2.6.0 on); older builds ignore it.
MHM_ENROLMENT = (MEMBER, MENSTRUAL_HYGIENE, "")
MHM_FOLLOW_UP = (MEMBER, MENSTRUAL_HYGIENE, "Menstrual hygiene Follow-up")
FOLLOW_UP_RULES = [
    {
        "form": MHM_FOLLOW_UP,
        "label": "Cup follow-up",
        "question": "Did you use cup in the previous menstruation?",
        "positive_answers": ["Yes"],
        "done_after": 2,
        "stop_after": 3,
        "stop_label": "Take cup back",
        "done_label": "Done - using cup",
        "starts_with": MHM_ENROLMENT,
    },
]

# The order and headings the filter menu starts with, as the team asked for it (18 Dec 2026). Used
# when the preset's menu is first filled, and again only when asked with --arrange-menu; after that
# the order is the admin's (Filter menu lines). A filter not named here goes last, with no heading.
MENU_LAYOUT = [
    ("Structure", [
        ("question", "Type of structure occupancy_1"),
        ("question", "Functioning of the structure"),
        ("question", "Type of structure of the house_1"),
    ]),
    ("Toilet construction", [
        ("stage", TRACKING),
        ("stage", DAILY_REPORTING),
        ("form", TRACKING),
        ("form", DAILY_REPORTING),
        ("question", "Whether toilet is Completed ?"),
        ("question", "Construction status"),
        ("question", "Construction stage ?"),
        ("question", "Material given so far"),
        ("question", "Use of toilet"),
        ("question", "Toilet in Use ?"),
    ]),
    ("Work to do", [
        ("built-in", "required"),
        ("follow-up", "Cup follow-up"),
        ("built-in", "duplicates"),
        ("built-in", "anomaly"),
    ]),
    ("Menstrual hygiene and impact", [
        ("form", MHM_ENROLMENT),
        ("form", MHM_FOLLOW_UP),
        ("pair", MHM_PRE),
        ("pair", OHOT_PRE),
    ]),
    ("Toilet at home", [
        ("question", "Do you have a toilet at home?"),
        ("question", "Current place of defecation"),
        ("question", "Are you interested in an individual toilet ?"),
        ("question", "Can individual toilet be connected ?"),
        ("question", "Can individual toilet be connected"),
    ]),
    ("Water, electricity and waste", [
        ("question", "Do you have pipe water connection at home?"),
        ("question", "What is the source of drinking water ?"),
        ("question", "Do you have a metered connection ?"),
        ("question", "How do you dispose your solid waste ?"),
        ("question", "How do you dispose your solid waste"),
        ("question", "Do you segregated wet and dry garbage at source?"),
    ]),
    ("Surveys filled", [
        ("form", (HOUSEHOLD, "", "Water")),
        ("form", (HOUSEHOLD, "", "Waste")),
        ("form", (HOUSEHOLD, "", "Sanitation")),
        ("form", (HOUSEHOLD, "", "Electricity")),
        ("form", (DETAILED, "", "Water INP")),
        ("form", (DETAILED, "", "Waste INP")),
        ("form", (DETAILED, "", "Sanitation INP")),
        ("form", (DETAILED, "", "Electricity INP")),
        ("form", (DETAILED, "", "Housing INP")),
        ("form", (HOUSEHOLD, "", "Monitoring Form")),
        ("form", (DETAILED, "", "Monitoring Form")),
        ("form", (HOUSEHOLD, "", "Property tax")),
        ("form", (HOUSEHOLD, SANITATION, "Family factsheet")),
    ]),
    ("Housing programme and other", [
        ("question", "Would like to engage in a housing programme, under the PMAY ?"),
        ("question", "Do you have any problems due to leakage/moulds in rains ?"),
        ("question", "Name of the surveyor(coded)"),
    ]),
]

# Forms are only expected where the structure is occupied.
OCCUPANCY_QUESTION = "Type of structure occupancy_1"
OCCUPIED_ANSWERS = ["Occupied house"]

FORM_TYPE_OF = {
    (False, False): "IndividualProfile",
    (True, False): "ProgramEnrolment",
    (True, True): "ProgramEncounter",
    (False, True): "Encounter",
}


def describe(key):
    return " / ".join(part for part in key if part)


class Command(BaseCommand):
    help = "Create or top up the curated map filters the Avni app reads. Safe to re-run."

    def add_arguments(self, parser):
        parser.add_argument("--name", default=DEFAULT_NAME)
        parser.add_argument("--global-scope", action="store_true",
                            help="Apply the preset to every city. Without a scope phones keep the older version.")
        parser.add_argument("--city", type=int, action="append", default=[], dest="cities",
                            help="Apply to every slum of this city id. Repeatable.")
        parser.add_argument("--slum", type=int, action="append", default=[], dest="slums",
                            help="Apply to this slum id only. Repeatable.")
        parser.add_argument("--with-answer-filters", action="store_true", dest="answer_filters",
                            help="Also switch on the chosen questions (Map filters). These are not tied to a "
                                 "preset, so every phone gets them at its next sync.")
        parser.add_argument("--menu-only", action="store_true",
                            help="Only create or top up the filter menu of the preset: the team's order on a first "
                                 "fill, otherwise just lines for new filters. Touches nothing else, so it is safe "
                                 "after every deploy (deploy/post_deploy.sh runs it).")
        parser.add_argument("--arrange-menu", action="store_true",
                            help="Put an existing filter menu back in the seeded order and headings. Names and "
                                 "hidden lines are kept. A menu filled for the first time is always arranged.")
        parser.add_argument("--dry-run", action="store_true", help="Say what would change and write nothing.")

    def handle(self, *args, **options):
        self.dry_run = options["dry_run"]
        if options["menu_only"]:
            self.run_menu_only(options)
            return
        if not active_mappings().exists():
            raise CommandError(
                "The AVNI form cache is empty. Refresh it first (manage.py run_job avni_form_cache_refresh).")
        if self.dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN - nothing will be written"))
        try:
            with transaction.atomic():
                counts = self.seed(options)
                if self.dry_run:
                    raise _Rollback()
        except _Rollback:
            pass
        self.stdout.write("")
        for line in counts:
            self.stdout.write(line)

    def seed(self, options):
        preset, created = AvniFilterPreset.objects.get_or_create(
            name=options["name"], version=PRESET_VERSION,
            defaults={"is_active": True, "offer_filled_by": False,
                      "notes": "Curated list seeded by seed_map_filters."})
        self.say("preset {} v{} {}".format(preset.name, preset.version, "created" if created else "already present"))

        items, added = self.seed_forms(preset)
        stages = sum(self.seed_stages(items.get(key), questions) for key, questions in STAGE_QUESTIONS.items())
        pairs = self.seed_pairs(items)
        self.seed_occupancy(preset)
        map_filters = self.seed_map_filters() if options["answer_filters"] else 0
        if not options["answer_filters"]:
            self.say("  ! answer filters left as they are. They are not tied to a preset, so adding them changes "
                     "every phone at its next sync; re-run with --with-answer-filters when ready.", warn=True)
        self.seed_follow_up_rules(items)
        self.seed_scopes(preset, options)
        return [
            self.seed_menu(preset, items, options["arrange_menu"]),
            "{} form(s) added, {} already present".format(added, len(items) - added),
            "{} stage(s) added, {} pair(s) linked, {} answer filter(s) added".format(stages, pairs, map_filters),
            "preset now holds {} forms ({} offered as filters, {} required) and {} stages".format(
                preset.items.count(), preset.items.filter(show_as_filter=True).count(),
                preset.items.filter(is_required=True).count(),
                AvniStageFilter.objects.filter(item__preset=preset).count()),
            "{} answer filter(s) are switched on".format(AvniMapFilter.objects.filter(is_active=True).count()),
        ]

    # -- filter menu ---------------------------------------------------------

    def seed_menu(self, preset, items, arrange_asked):
        """One menu line per filter. The order and headings are only set on a first fill or when
        asked: after that they belong to the admin (Filter menu lines)."""
        arrange = arrange_asked or not preset.menu_items.exists()
        added = filter_menu.sync_menu(preset)
        if arrange:
            filter_menu.arrange_menu(preset, self.menu_layout(items))
            self.say("filter menu arranged under {} headings".format(len(MENU_LAYOUT)))
        return "filter menu: {} line(s) added, {} in all".format(added, preset.menu_items.count())

    def run_menu_only(self, options):
        preset = AvniFilterPreset.objects.filter(name=options["name"], version=PRESET_VERSION).first()
        if preset is None:
            self.stdout.write("{} v{} does not exist yet; nothing to do.".format(options["name"], PRESET_VERSION))
            return
        # The preset's own forms, keyed as FORMS names them, so MENU_LAYOUT can find them.
        items = {(item.mapping.subject_type, item.mapping.program, item.mapping.encounter_type): item
                 for item in preset.items.select_related("mapping", "mapping__form")}
        try:
            with transaction.atomic():
                line = self.seed_menu(preset, items, options["arrange_menu"])
                if self.dry_run:
                    raise _Rollback()
        except _Rollback:
            line = "DRY RUN - " + line
        self.stdout.write(line)

    def menu_layout(self, items):
        """MENU_LAYOUT as [(heading, [menu keys])]; what this preset does not have is left out."""
        questions = dict(AvniMapFilter.objects.values_list("concept_name", "concept_uuid"))
        preset_ids = [item.id for item in items.values()]
        rules = dict(AvniFollowUpRule.objects.filter(item_id__in=preset_ids).values_list("label", "id"))

        def menu_key(kind, name):
            if kind == "built-in":
                return name
            if kind == "question":
                return "concept:{}".format(questions[name]) if name in questions else None
            if kind == "follow-up":
                return "followup:{}".format(rules[name]) if name in rules else None
            item = items.get(name)
            if item is None:
                return None
            return "pair:{}".format(item.id) if kind == "pair" else "{}:{}".format(kind, item.filter_id)

        return [(heading, [key for key in (menu_key(kind, name) for kind, name in entries) if key])
                for heading, entries in MENU_LAYOUT]

    # -- forms ---------------------------------------------------------------

    def mapping(self, key):
        subject_type, program, encounter_type = key
        return active_mappings().filter(
            subject_type=subject_type, program=program, encounter_type=encounter_type,
            form__form_type=FORM_TYPE_OF[(bool(program), bool(encounter_type))],
        ).order_by("id").first()

    def seed_forms(self, preset):
        items, added = {}, 0
        for order, (key, spec) in enumerate(FORMS):
            mapping = self.mapping(key)
            if mapping is None:
                self.say("  ! not in the AVNI form cache, left out: {}".format(describe(key)), warn=True)
                continue
            # Programme work is reported per financial year; "which survey is missing" is asked of all time.
            in_programme = mapping.form.form_type in ("ProgramEnrolment", "ProgramEncounter")
            item, made = AvniFilterPresetItem.objects.get_or_create(
                preset=preset, mapping=mapping,
                defaults={
                    "order": order,
                    "label": spec.get("label", ""),
                    "show_as_filter": spec.get("show", True),
                    "is_required": spec.get("required", False),
                    "default_window": "current_fy" if in_programme else "overall",
                    "anchor_question": self.date_question(mapping, spec.get("anchor")),
                    "rollup": "member" if mapping.subject_type in MEMBER_SUBJECT_TYPES else "household",
                })
            items[key] = item
            added += made
            if made:
                self.say("  + {:<70} {}".format(item.filter_id, self.flags(item)))
        return items, added

    def flags(self, item):
        flags = []
        if item.is_required:
            flags.append("required")
        if not item.show_as_filter:
            flags.append("hidden")
        if item.label:
            flags.append('"{}"'.format(item.label))
        return ", ".join(flags)

    def date_question(self, mapping, concept_name):
        if not concept_name:
            return None
        found = AvniFormQuestion.objects.filter(
            form=mapping.form, concept_name=concept_name, **DATE_QUESTION).order_by("id").first()
        if found is None:
            self.say("  ! no date question '{}' on {}".format(concept_name, mapping.form.name), warn=True)
        return found

    # -- stages --------------------------------------------------------------

    def seed_stages(self, item, questions):
        if item is None:
            return 0
        added = 0
        for stage_order, (label, color) in enumerate(PROGRESS_STAGES):
            for question_order, concept_name in enumerate(questions.get(label, [])):
                added += self.stage(item, label, concept_name, "progress", color, stage_order * 10 + question_order)
        label, concept_name, color = CANCELLED_STAGE
        added += self.stage(item, label, concept_name, "cancelled", color, len(PROGRESS_STAGES) * 10)
        return added

    def stage(self, item, label, concept_name, kind, color, order):
        question = self.date_question(item.mapping, concept_name)
        if question is None:
            return 0
        _, made = AvniStageFilter.objects.get_or_create(
            item=item, question=question, defaults={"label": label, "kind": kind, "color": color, "order": order})
        if made:
            self.say("  + stage {:<22} <- {} ({})".format(label, concept_name, item.display_label))
        return int(made)

    # -- pairs ---------------------------------------------------------------

    def seed_pairs(self, items):
        linked = 0
        for pre_key, post_key in PAIRS:
            pre, post = items.get(pre_key), items.get(post_key)
            if pre is None or post is None or pre.pairs_with_id is not None:
                continue
            pre.pairs_with = post
            pre.save(update_fields=["pairs_with"])
            linked += 1
            self.say("  + paired {} -> {}".format(describe(pre_key), post_key[2]))
        return linked

    # -- occupancy -----------------------------------------------------------

    def seed_occupancy(self, preset):
        if preset.occupancy_question_id and preset.occupied_answers:
            return
        question = AvniFormQuestion.objects.filter(
            concept_name=OCCUPANCY_QUESTION, data_type="Coded", is_active=True).order_by("id").first()
        if question is None:
            self.say("  ! no coded question '{}'; every structure will be expected to be filled".format(
                OCCUPANCY_QUESTION), warn=True)
            return
        preset.occupancy_question = question
        preset.occupied_answers = OCCUPIED_ANSWERS
        preset.save(update_fields=["occupancy_question", "occupied_answers"])
        self.say("  + occupancy rule: {} in {}".format(OCCUPANCY_QUESTION, OCCUPIED_ANSWERS))

    # -- answer filters ------------------------------------------------------

    def seed_map_filters(self):
        added = 0
        for order, concept_name in enumerate(MAP_FILTERS):
            questions = AvniFormQuestion.objects.filter(
                concept_name=concept_name, data_type="Coded", is_active=True, form__is_active=True)
            # The app reads top-level answers only: one nested in a question group never shows.
            question = questions.filter(parent_uuid="").order_by("id").first()
            if question is None:
                reason = "is inside a question group, which the app cannot read" if questions.exists() \
                    else "is not a coded question of any cached form"
                self.say("  ! answer filter left out: '{}' {}".format(concept_name, reason), warn=True)
                continue
            if AvniMapFilter.objects.filter(concept_uuid=question.concept_uuid).exists():
                continue
            AvniMapFilter.objects.create(question=question, order=order * 10)
            added += 1
            self.say("  + answer filter: {} ({})".format(concept_name, question.form.name))
        return added

    # -- follow-up rules -----------------------------------------------------

    def seed_follow_up_rules(self, items):
        for spec in FOLLOW_UP_RULES:
            item = items.get(spec["form"])
            if item is None or item.follow_up_rules.exists():
                continue
            question = AvniFormQuestion.objects.filter(
                form=item.mapping.form, concept_name=spec["question"], data_type="Coded", is_active=True,
            ).order_by("id").first()
            if question is None:
                self.say("  ! follow-up rule left out: no coded question '{}' on {}".format(
                    spec["question"], item.mapping.form.name), warn=True)
                continue
            AvniFollowUpRule.objects.create(
                item=item, label=spec["label"], question=question, positive_answers=spec["positive_answers"],
                done_after=spec["done_after"], stop_after=spec["stop_after"], stop_label=spec["stop_label"],
                done_label=spec["done_label"], starts_with=items.get(spec["starts_with"]))
            self.say("  + follow-up rule: {} ({} in a row finishes, {} in total stops)".format(
                spec["label"], spec["done_after"], spec["stop_after"]))

    # -- scopes --------------------------------------------------------------

    def seed_scopes(self, preset, options):
        if options["global_scope"]:
            _, made = AvniFilterPresetScope.objects.get_or_create(preset=preset, city=None, slum=None)
            self.say("  {} scope: every city".format("+" if made else "="))
        for city_id in options["cities"]:
            if not City.objects.filter(id=city_id).exists():
                raise CommandError("No city {}".format(city_id))
            _, made = AvniFilterPresetScope.objects.get_or_create(preset=preset, city_id=city_id, slum=None)
            self.say("  {} scope: every slum of city {}".format("+" if made else "=", city_id))
        for slum_id in options["slums"]:
            slum = Slum.objects.filter(id=slum_id).first()
            if slum is None:
                raise CommandError("No slum {}".format(slum_id))
            _, made = AvniFilterPresetScope.objects.get_or_create(preset=preset, slum=slum)
            self.say("  {} scope: slum {}".format("+" if made else "=", slum.name))
        if not preset.scopes.exists():
            self.say("  ! no scope yet, so phones keep the older version. "
                     "Add one with --global-scope/--city/--slum or in the admin.", warn=True)

    def say(self, message, warn=False):
        self.stdout.write(self.style.WARNING(message) if warn else message)


class _Rollback(Exception):
    pass
