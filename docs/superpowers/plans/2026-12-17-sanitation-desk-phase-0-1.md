# Sanitation desk, phases 0 and 1: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A logged, verified way to correct Material Delivery Register challans in AVNI from the Shelter web app: households, phase, materials, number and date, one or several challans at a time.

**Architecture:** A new Django app `sanitation_desk` at `/sanitation-desk/`. Pure services plan and check a change; one pipeline (`safe_write`) writes it to AVNI, reads it back, and records it in append-only tables. Lists come from the synced survey copy and live AVNI; the record being edited is always fetched live.

**Tech stack:** Django 3.0.7, Python 3.6, PostgreSQL 9.3, jQuery, the `ph-`/`ac-` styles, `avni.client.AvniClient`, `avni_console.services.payload`.

**Spec:** `docs/superpowers/specs/2026-12-17-sanitation-desk-design.md`. Phases 2 (tracking desk) and 3 (grid) get their own plans.

## Global constraints

- Python 3.6: no dataclasses, no walrus, `.format()` strings as the codebase does.
- PostgreSQL 9.3: `jsonfield.JSONField`; never `bulk_create(ignore_conflicts=True)`; named `UniqueConstraint`s.
- Migrations and `content.md` are git-ignored; migrations are generated on the server.
- Every template extends `admin/base_site.html`, uses `nonce="{{ csp_nonce }}"` on inline scripts, no inline handlers; every stored value reaches the page through `esc()` or `.text()`.
- Writes to AVNI happen only when `settings.SANITATION_DESK_WRITES_ENABLED` is true (default `False`).
- No form rule blocks a change. Rules give warnings; each must be acknowledged; all are logged. A mandatory answer can be changed, never removed.
- A change needs a reason category and at least 10 characters of reason.
- No test reaches the real AVNI: tests use `avni.tests.support.FakeApi` through `use_client`.
- Run tests with `python manage.py test sanitation_desk --settings=shelter.test_settings --noinput` (conda env `pyenv36`).
- AVNI names used verbatim: subject type `Material Delivery Register`, household type `Household`, program `Sanitation program`, encounter type `Toilet Material & Construction Tracking`, form uuid `281011fc-0b1b-4f25-8959-ce3a29f6a2fc`.
- Concepts: `Delivery date`, `Delivery date (locked)`, `Material phase`, `Phase 1 items given`, `Phase 2 items given`, `Households served`, `Challan photo`, `Comments`; the challan number is the subject's `First name` (inside `observations` on GET, top-level `First name` on PATCH).

## Review focus

1. Two saves of the same preview (double click, back button): the second must write nothing.
2. The record changed in AVNI between preview and save: nothing is written, the user sees what changed.
3. AVNI accepts the write but the read-back differs: the record is marked `unverified`, never `verified`.
4. A household uuid typed or pasted that is voided, not a `Household`, or from another AVNI location: refused.
5. A date stored as `2026-12-15T18:30:00.000Z` and one written as `2026-12-16` are the same day everywhere.

Each has a test in the task that owns the code (tasks 2, 5, 6).

---

### Task 1: App, models, access

**Files:** create `sanitation_desk/{__init__,apps,models,admin,permissions}.py`, `sanitation_desk/tests/{__init__,test_models,test_permissions}.py`; modify `shelter/settings.py` (INSTALLED_APPS, defaults), `shelter/urls.py`.

**Produces:**
- Models `ChangeSet`, `RecordChange`, `FieldChange`, `HouseholdNote`, `FormRuleSnapshot`, `CallMinute` with the fields of spec section 6 (plus `ChangeSet.dry_run`, `ChangeSet.rule_notice`, `RecordChange.plan` holding the planned changes).
- `permissions.can_open(user)`, `can_save(user)`, `slum_allowed(user, slum)`, decorators `desk_required`, `save_required`.
- Settings: `SANITATION_DESK_WRITES_ENABLED=False`, `SANITATION_DESK_INLINE_RECORDS=10`, `SANITATION_DESK_MAX_RECORDS=200`, `SANITATION_DESK_CALLS_PER_MINUTE=100`.

- [ ] Tests: the log models refuse `save()` on an existing row except for the status fields the pipeline moves, and refuse `delete()`; admin has no add/change/delete permission; `can_save` is false for a console-only user.
- [ ] Implement; run; commit.

### Task 2: Days, call budget, live reads

**Files:** create `sanitation_desk/services/{__init__,days,budget,live,register}.py`, tests `test_days.py`, `test_live.py`.

**Produces:**
- `days.to_day(value) -> date|None` (India day of an AVNI instant, a bare `YYYY-MM-DD`, a `date`); `days.same_day(a, b)`; `days.show(value) -> "DD-MM-YYYY"`.
- `budget.spend(n=1) -> bool` (atomic per-minute counter in `CallMinute`); `budget.Api(inner)` wrapping an `AvniClient`, counting every call and raising `budget.Busy` at the cap.
- `register`: the names in Global constraints as constants; `register.form() -> AvniForm`; `register.materials(phase) -> [answer]`; `register.items_concept(phase) -> str|None`; `register.PHASES`.
- `live.challan(uuid, api)`, `live.challans_at(location_uuids, api) -> [record]`, `live.household(uuid, api)`, `live.latest_tracking(household_record, api) -> record|None` (newest non-voided, non-cancelled tracking encounter of the `Sanitation program` enrolments), `live.modified(record) -> str`.

- [ ] Tests: review-focus 5 for `to_day`/`same_day`; `live.latest_tracking` skips voided and cancelled; `budget.Api` raises `Busy` at the cap and counts across two wrappers.
- [ ] Implement; run; commit.

### Task 3: Rule history

**Files:** create `sanitation_desk/services/rule_history.py`, test `test_rule_history.py`; modify `avni/jobs/form_cache_refresh.py` (one extra step `form_rule_history`).

**Produces:** `rule_history.TRACKED_FORMS`; `rule_history.snapshot(now=None) -> {"new": n, "seen": n}` (reads `AvniForm.definition`, one `FormRuleSnapshot` row per distinct rule text, `last_seen` moved on unchanged ones); `rule_history.current(form_uuid) -> [snapshot]`; `rule_history.notice(form_uuid) -> str` ("" unless a ported rule's text differs from `PORTED[form_uuid]` hashes).

- [ ] Tests: unchanged rule → no new row; changed text → new row, old row keeps its `last_seen`; `notice` names the changed question and the date.
- [ ] Implement; run; commit.

### Task 4: Delivery register warnings

**Files:** create `sanitation_desk/services/register_rules.py`, test `test_register_rules.py`.

**Produces:** `register_rules.household_reason(tracking, phase, materials, delivery_day) -> str|None` (W1–W6, the form's wording; `tracking` is a record or `None`); `register_rules.already_served(challans, own_uuid, phase, materials) -> {household_uuid: reason}` (W7); `register_rules.same_number(challans, own_uuid, number) -> str|None` (W8).

- [ ] Tests: one per reason, taken from the cases the form rule was simulated with on 2026-12-17 (no tracking, cancelled, phase not ticked, Phase 2 without Phase 1, material missing, date missing, 31 days away, 30 days away passes, other challan same material, other challan different material passes, door challan blocks per phase).
- [ ] Implement; run; commit.

### Task 5: Challan plan and hard checks

**Files:** create `sanitation_desk/services/challan_plan.py`, test `test_challan_plan.py`.

**Produces:** `challan_plan.build(fetched, wanted, context) -> Plan` where `wanted = {"number", "date", "phase", "materials", "add": [uuid], "remove": [uuid]}` (absent key = no change) and `context` gives `households` ({uuid: live record}), `tracking` ({uuid: record|None}), `challans` (live list of the slum). `Plan` has `changes` ({concept: value}), `top_level`, `fields` (list of `{concept, old, new, action, automatic}` with household numbers resolved), `errors` (hard), `warnings` (list of `{code, text, blocks_phone}`), `is_empty`.

- [ ] Tests: add and remove households; phase change without materials → error H11; removing the last household → H8; unknown / voided / wrong-type / other-location household → H3, H4 (review-focus 4); date change adds `Delivery date (locked)` as automatic and warning W9; warnings only for added households unless phase, materials or date change; no-op input → `is_empty`.
- [ ] Implement; run; commit.

### Task 6: Safe write

**Files:** create `sanitation_desk/services/safe_write.py`, tests `test_safe_write.py`.

**Produces:** `safe_write.preview(user, slum, source, items) -> {"token", "records"}` storing a `pending` `ChangeSet` draft keyed by token; `safe_write.confirm(user, token, acknowledged, category, reason, note="") -> ChangeSet`; `safe_write.recheck(record_change) -> status`; `safe_write.busy(record_uuid) -> user|None`.

- [ ] Tests: happy path writes PATCH with `Subject type`, `First name` top-level, households list, and marks `verified`; review-focus 1, 2, 3; missing acknowledgement or short reason → refused, nothing written; writes disabled → no PATCH, `dry_run=True`; AVNI 400 → `failed` with the message; crash after write (read-back raises) → `written`, `recheck` moves it to `verified`; busy record refused; a note is created per touched household when `note` is given.
- [ ] Implement; run; commit.

### Task 7: Slum read side

**Files:** create `sanitation_desk/services/slum_view.py`, test `test_slum_view.py`.

**Produces:** `slum_view.locations(slum) -> [uuid]`; `slum_view.challan_rows(slum, api) -> [row]` (live, flags: same number, no materials, households with a warning from the copy); `slum_view.households(slum) -> {uuid: {number, tracking summary, synced_on}}` from `survey.Record`/`Answer`; `slum_view.candidates(slum, challan, api) -> {"fits": [...], "attention": [...]}`; `slum_view.missing_challans(slum, challan_rows) -> [...]`; `slum_view.resolve_numbers(slum, text) -> {"found", "missing", "ambiguous"}`.

- [ ] Tests: candidates split by the copy's tracking answers; pasted numbers match with leading zeros and alphanumerics, report missing and ambiguous; a slum with two aliases lists challans of both.
- [ ] Implement; run; commit.

### Task 8: Views and URLs

**Files:** create `sanitation_desk/{views,urls}.py`, test `test_views.py`.

**Produces (names for `{% url %}`):** `home`, `slum`, `challans_json`, `challan_json`, `candidates_json`, `resolve_json`, `preview`, `confirm`, `changes`, `change_detail`, `recheck`, `notes_json`, `note_add`, `note_done`, `rules`.

- [ ] Tests: anonymous → login; console-only user can read, gets 403 on `preview`/`confirm`; a user without the slum's city gets 403; POST without CSRF is refused; `confirm` returns the per-record result JSON.
- [ ] Implement; run; commit.

### Task 9: Pages

**Files:** create `sanitation_desk/templates/sanitation_desk/{home,slum,changes,change_detail,rules}.html`, `partials/styles.html`, `sanitation_desk/static/sanitation_desk/{desk.js,desk.css}`.

Behaviour as spec sections 9.1–9.3, 9.6–9.9 and 10: URL-held state (slum, tab, search, filters, page, open challan), `history.pushState` for the editor, `sessionStorage` drafts, `beforeunload` guard, live re-check before review, warnings ticked one by one, Save states the record count, dry-run banner.

- [ ] View tests assert each page renders for a permitted user and carries the nonce; the VAPT guard tests pass.
- [ ] Check the pages by hand in a browser with writes off.
- [ ] Update `content.md`; add `docs/sanitation-desk.md` (how to use, how to switch writes on); commit.
