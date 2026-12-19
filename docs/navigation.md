# Side menu

The menu on the left of every staff page comes from `navigation/items.py` and is drawn by `{% side_menu %}` in
`templates/admin/base_site.html`.

## What is in code

Each item's link, and who may see it (staff, superuser, a group such as Account or GIS, a permission such as
`mastersheet.can_view_mastersheet`). A superuser counts as being in every group. A new menu item is added to `ITEMS`,
then the deploy step **menu-seed** adds its row in Admin.

## What can be changed in Admin

**Admin → Navigation → Menu items** (superusers):

| Field | What it does |
|---|---|
| Name | The words shown; blank keeps the name in code |
| Badge | None, New, Trial, Old, Both live, or Other with its own words (up to 12 characters) |
| Placement | In the menu, in the Archived fold at the bottom, or hidden for everyone |
| Section | Top (no heading), Admin, Analytics, Accounts, Reports or Tools |
| Position | Lower comes first within the section and in Archived |
| Icon | One of the icons the menu already has |

Who may see an item does not change here: a shown item is still shown only to those the code allows. A section
heading shows only when the user sees one of its items; the Archived fold only when the user sees one archived item.

Starting values are the menu as it was, with the badge **Trial** on the new Invoices overview, New invoice and Data
verification.

## Tests

`navigation/tests/test_menu.py` draws the old hand-written menu (`navigation/tests/reference_menu.html`) and the new
one for many kinds of user and checks they are the same, apart from the Trial badges.
