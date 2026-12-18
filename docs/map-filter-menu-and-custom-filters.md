# Map filters: setting the order and writing your own

The Avni app's slum map has a list called **Colour houses by**. Two things about it are now set
in the Shelter admin instead of being fixed inside the app:

1. **The filter menu**: the order of every filter, its name, the heading it sits under, and
   whether it shows at all.
2. **Custom map filters**: filters you define yourself by writing conditions.

Both need app version 2.6.1 or later. Older app versions ignore them and keep their own list.
Changes reach a phone at its next sync. Nothing here changes who can see what: a worker is only
ever shown filters built from forms their Avni login may view.

## 1. The filter menu

Admin → AVNI integration → **Filter menu lines**. Pick the preset in the right-hand filter
(e.g. *Shelter default v2*). Every filter the preset offers is one line:

| Column | What it does |
|---|---|
| Filter | What the line is (*Form: Water*, *Stage: Toilet (new form)*, *Question: Do you have a toilet at home?*, *Custom: Stuck toilets*, *Duplicates*, *Required forms* ...). Set by the server. |
| Order | Lowest first. The seed spaces them 10 apart so a line can be moved between two others. |
| Label | A name of your own. Blank keeps the filter's own name. |
| Heading | Lines with the same heading are grouped under it in the app. Blank stands alone. |
| Show | Untick to hide the filter. |
| Filter exists | A red cross means the filter behind the line is gone or switched off; the line can be deleted. |

Edit the columns in the list and press **Save** at the bottom.

- A preset has no menu until it is filled; until then the app uses its own order. For
  *Shelter default v2* run `python manage.py seed_map_filters`: it fills the menu in the order and
  under the headings the team chose (`MENU_LAYOUT` in the command). For any other preset use the
  action **Fill the filter menu** on **Map filter presets**, or
  `python manage.py sync_filter_menu --name "<preset>"`, which use the app's own order.
- On a deploy, pick the seed **map-filter-menu** in the deploy menu (it is marked NEW the first
  time). It runs `seed_map_filters --menu-only`, which creates the menu in the team's order if there
  is none and otherwise only adds lines for new filters; it changes nothing else.
- Running `seed_map_filters` again never changes the order you set. To go back to the team's order
  and headings, run `python manage.py seed_map_filters --arrange-menu`; your names and hidden lines
  stay, and a line the team's order does not name (a custom filter, say) keeps its heading and goes last.
- Once a menu exists, a new filter (a question added under Map filters, a new custom filter, a new
  form on the preset) gets its line automatically, at the end.
- A filter with no line still shows, after the listed ones. To hide a filter, untick **Show**;
  deleting its line does not hide it.
- A heading appears where its first line is; its other lines are gathered under it in their order.
- *Survey status* always stays first: it is the map with no filter chosen.

## 2. Custom map filters

Admin → AVNI integration → **Custom map filters** → Add.

A custom filter has a name and one or more **legend rows**. Each row is one colour on the map and
has a **When** box holding its conditions:

- One condition per line. A house must meet **every** line of the row.
- Rows are tried from the lowest order. A house is counted under the **first** row it meets.
- A row with **When** left blank meets every house: put it last to catch whatever is left.
- A house that meets no row is left uncoloured.
- To say *this or that*, make two rows with the same label and colour.

Example, "Toilet work stuck":

| Order | Label | When |
|---|---|---|
| 1 | Complete | `stage of "Toilet (old form)" has reached "Toilet complete"` |
| 2 | Stuck over 30 days | `form "Toilet (old form)" is filled`<br>`"Date of agreement" is more than 30 days ago` |
| 3 | In progress | `form "Toilet (old form)" is filled` |

### The conditions

Names go in double quotes. A line starting with `#` is a note. `and` at the start of a line is allowed.

| To check | Write |
|---|---|
| An answer | `"Do you have a toilet at home?" is "No"` |
| One of several answers | `"Type of structure occupancy_1" is one of "Locked house", "Shop"` |
| Not that answer | `"Whether toilet is Completed ?" is not "Yes"` (also true when the question was never answered) |
| Answered or not | `"Do you have a toilet at home?" is answered` / `is not answered` |
| A number | `"Number of household members" is more than 5` (also `is at least`, `is less than`, `is at most`, `is 5`) |
| A date | `"Date of agreement" is before 2026-04-01` / `is after 2026-04-01` / `is in the last 30 days` / `is more than 30 days ago` |
| A form filled or not | `form "Water" is filled` / `is not filled` |
| When a form was filled | `form "Water" filled in the last 30 days` (also `filled before`, `filled after`, `filled more than 30 days ago`) |
| A stage | `stage of "Toilet (new form)" is "Phase 1 material"` / `has reached "Toilet complete"` / `has not reached "Toilet complete"` |
| A follow-up | `follow-up "Cup follow-up" is "Take cup back"` / `is one of "Follow-up due", "Follow-up overdue"` |

How names are matched:

- **Questions** by the question or concept name on the AVNI form (see *AVNI form questions*).
  Capital letters and spacing do not matter.
- **Answers** must be answers of that question; a wrong one is refused with the list of right ones.
- **Forms** by the label the preset gives them (*Toilet (old form)*), or the AVNI encounter type,
  programme or form name. Two preset forms with one name (*Monitoring Form*) are told apart by the
  id shown in the error message.
- **Stages** and **follow-ups** by their label on the preset.
- A form's date is its *date question* on the preset when it has one (the agreement date for the
  toilet forms), otherwise the date of the visit.

A mistake is shown on the row when you save, and nothing is saved until it reads. The list of
custom filters has a **State** column: *Sent to phones*, or *NOT sent* with the reason (for example
a stage that was renamed afterwards). A filter that does not read is left out whole.

### Houses that do not have the form

`is not`, `is not answered`, `is not filled` and `has not reached` are also true for a house that
never had the form or the question at all. `stage of "Toilet (old form)" has not reached "Toilet
complete"` on its own colours every house outside the toilet programme too. Add
`form "Toilet (old form)" is filled` on the same row to keep it to houses in the programme.

### Limits

- Household answers only. A question asked of each member (the cup questions) cannot be used
  directly; use the follow-up condition, or a member form's `is filled`.
- The question's form must be on the preset (or be the registration form), because the phone only
  reads the visits of the preset's forms. Add the form with *offer as a filter* off if it should
  not appear in the list itself.
- Questions inside a question group cannot be read yet.
- A photo, location, linked subject or similar question can only be checked with `is answered` or
  `is not answered`.
- A house's answer is the one the map already uses: the registration answer first, otherwise the
  newest visit that answered it.
- A custom filter that nothing in the slum matches is left out of the list, like every other filter.

### Access

A worker sees a custom filter only when their Avni login may view **every** form it names and a
form carrying **every** question it asks. Otherwise the whole filter is left out for that worker.

## Where it lives

- Models: `AvniFilterMenuItem`, `AvniRuleFilter`, `AvniRuleFilterRow` (`avni/models.py`).
- `avni/filter_menu.py`: the menu keys, filling a menu, copying a preset with its menu.
- `avni/filter_rules.py`: reading the conditions; `avni/signals.py`: new filters get a menu line.
- Sent in the `custom_filters` block of `get_structures_for_avni` as `menu` and `rule_filters`.
- App: `src/gis/filterMenu.js`, `src/gis/ruleFilters.js`.
