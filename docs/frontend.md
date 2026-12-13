# Front end: Bootstrap

The pages use **Bootstrap 5.3.9** (CSS and JavaScript), self-hosted in `static/`. Bootstrap 3 is gone.

## Where it is loaded

Only two partials load Bootstrap. Every page gets it through them:

| Partial | Loads | Used by |
| --- | --- | --- |
| `templates/partials/bootstrap_css.html` | `css/glyphicons.css`, `css/sa-bs5-compat.css` (which imports `css/bootstrap-5.3.9.min.css`) | `admin/base.html`, `header.html`, `dashboard_header.html`, `city_wise_map.html`, `slummapdisplay.html`, the three drainage pages |
| `templates/partials/bootstrap_js.html` | `js/bootstrap-5.3.9.bundle.min.js` (includes Popper) | `admin/base.html`, `header.html`, `dashboard_header.html`, `city_wise_map.html` |

jQuery must load before the Bootstrap script. Bootstrap 5 then registers its plugins on jQuery, so `$(el).modal('show')`, `.tab('show')`, `.tooltip()` and events such as `shown.bs.modal` work as before.

`shelter/test_js_libraries.py` fails if a template links a Bootstrap file directly, if a Bootstrap 3 file is published, or if a template, script or Python file uses Bootstrap 3 data attributes.

## Why the pages look the same as on Bootstrap 3

`css/sa-bs5-compat.css` has three layers:

1. Bootstrap 5 is imported into the CSS cascade layer `bootstrap`. Layered rules lose to every unlayered rule, so the app's own stylesheets and the rest of this file always win over Bootstrap 5.
2. The `bs5-reset` layer sets back a few Bootstrap 5 defaults the pages never had, such as list indentation and flex layouts on `.row`, `.navbar` and `.modal-header`.
3. The unlayered part keeps the earlier look of the Bootstrap classes the app uses: 14px text, `btn-default`, `btn-xs`, `btn-block`, panels, `form-group`, `jumbotron`, the navbar and the carousel controls. It also holds a few fixes where Bootstrap 5's JavaScript meets that look.

`html` stays at `font-size: 10px`, as on Bootstrap 3, so the app's own `rem` values are unchanged.

Icons are the Glyphicons the pages already used (`css/glyphicons.css`, fonts in `static/fonts/`).

## Writing markup

- Use Bootstrap 5 attributes: `data-bs-toggle`, `data-bs-target`, `data-bs-dismiss`, `data-bs-parent` (on the collapsing element), `data-bs-ride`, `data-bs-slide`.
- Tabs: put `nav-link` on the `<a>` and mark the first one `active`, not its `<li>`.
- Dropdowns: add `data-bs-display="static"` so the menu always opens downwards, as before. Give the items `class="dropdown-item"`.
- An open collapse has `.show`, not `.in`.
- Use `float-start`/`float-end` and `d-none` (the Bootstrap 3 `pull-left`/`pull-right`/`hide`/`hidden` classes are gone).
- The existing component classes (`btn-default`, `panel` and so on) still work. Bootstrap 5 classes also work, but check that they look right next to the older ones.
