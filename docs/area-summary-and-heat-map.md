# Area summary and heat map on the public map

The public city map (`/city::<name>`) shows two things above slum level:

- **Area summary**: the right panel, at city, admin ward and electoral ward level, says what stands out in the area, the
  surface temperature of its land and slums, where to act first, key numbers and layer totals by topic.
- **Heat map**: a classified satellite image (land surface temperature) drawn over the city, with every slum marked in
  its temperature class.

Inside a slum, both step aside and the slum's own panel is shown as before.

## Switching it on for a city

Django admin → **Area summary settings** → add the city and tick the levels to show (city, admin ward, electoral ward).
Tick **Survey in progress** while the city is still being surveyed: the summary's status line then says so.
Untick a level or delete the row to switch it off. Nothing else changes when a city is off.

Wards can be redrawn, renamed, split or merged at any time: slums are grouped by their current ward each time the
summary is opened. Only each slum's own figures are kept for up to a day (refreshed in the background when older).

To refresh at once, after new survey data or a KML upload:

- Django admin → **Area summary settings** → tick the city → action **Refresh summary figures now** → Go. The figures
  are rebuilt in the background; reload the map after the number of seconds the message gives.
- Or on the server: `python manage.py run_job area_summary --trigger manual --params '{"city_ids": [19]}'` (all
  switched-on cities without `--params`). It is recorded as a job run like the other jobs.

## Adding a heat map

Django admin → **Heat map layers** → add:

1. **City, title, month** the satellite image was taken, unit (°C) and a credit line.
2. **Heat map image**: the map exported with flat class colours inside the city and white outside, without a satellite
   background or legend.
3. **Points image**: the same export with a dot on each control point. It can be drawn on any year's map, as long as it
   comes from the same export frame (same size and position).
4. **Points sheet** (.xlsx): a header row with `Lat` and `Long` columns and one row per dot. Degrees-minutes-seconds
   (`16°43'23.56"N`) and decimals both work.

Saving pins the image: the dots are matched to the points, the image is warped onto the map and reduced to its class
colours, and **Result** shows the overlay and how far the worst point is off (0.6 m for the Ichalkaranji images). The
classes are read from the image the first time, coolest first; type each class's range (the coolest has no lower bound,
the hottest no upper bound), then tick **Published**.

A layer is shown only once every class has its range. When another year of the same city already has ranges and the
same colours, the new layer takes them colour for colour (the admin says so; check and change them if the new legend
differs), and its credit line should say so, e.g. "Temperature ranges as in the May 2026 legend, matched by colour".
Each year is its own layer. The panel's Surface temperature section switches between years, shows one land-by-class bar
per year and each slum's class in every year; insights use the newest year that has ranges.

## The panel

One line under the area's figures gives the date of the latest survey answer the figures use (and "Survey in progress"
when ticked), and says the figures may change as data is added. An admin or electoral ward without slums shows, in red, that no
slum is recorded and no data has been collected there; only its land temperature is shown.

The city view fits the whole city on the screen. At a ward, the heat map fades everything outside that ward and outlines
it.

Every part below the area's header is a dropdown, closed until opened. Opening or closing one is remembered while moving between wards. The heat
map's controls (Heat map and Slum names on/off buttons, year, opacity, the legend that filters slums by range)
sit in the Surface temperature section; with Slum names off, a slum's name shows when its pin is hovered; where the panel is not shown, a small control on the map takes their place.

## Where the numbers come from

Every figure is a total of what the slum panel shows to a visitor who is not signed in, so a ward always equals the sum
of its slums. Login-only layers are left out, and household numbers are only counted, never shown.

- Toilet figures use the sanitation answers before SBM, so they also work where the SBM section is hidden.
- A percentage only counts slums where at least half the occupied houses answered that question; counts include every
  slum.
- A ward or slum **stands out** when its share is at least 1.5 times the area's and at least 50 households (500 m of
  road or drain, 2 ha of land) are affected. At most three are listed, one per place and per measure.
- When fewer than four wards below an area have slums, the area compares its slums instead.
- A slum's **temperature class** is the class covering most of its land; a slum smaller than one image cell takes the
  class at its centre.

Code: `component/area_summary.py`, `component/heat_map.py`, `static/js/area_summary.js`, `static/js/heat_map.js`,
`static/css/area_summary.css`. Tests: `component/tests/test_area_summary.py`.
