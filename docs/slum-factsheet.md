# Slum (RIM) factsheet: preview and PDF

Staff open it from **Reports > Slum Factsheet**; the public opens it from a slum on the city map.

## One factsheet, drawn once

`templates/reports/rim_factsheet/factsheet.html` is the only template that draws it. The preview shows that document;
the PDF service (WeasyPrint, in the ShelterServices repository) is sent the same one.

- A page is one `.sheet` of 14 x 15 cm with everything at a fixed place (`partials/sheet_styles.html`).
- `services/rim_sheets.py` breaks the text into lines itself, measured with the Roboto files in `static/admin/fonts`,
  and the lines are printed as they are. The PDF carries the font inside it, so nothing depends on the fonts installed
  on the PDF server. The sizes in the two files belong together: change both.
- Text sizes are per section (Drainage 8pt, Waste, Road and Gutter 7pt, the rest 6pt). When a section is too full, its
  text gets smaller by half a point at a time, down to 6pt.
- Every section is one page. Text that still does not fit the grey block is not printed, and the printed text then ends in
  "…". On the reports page such a section is highlighted in orange and the part that does not print is shown above the
  page, so staff can shorten the observation. The public map shows the page without the highlight.

The comparison of two surveys has its own templates (`compare*.html`) and shares only the header and footer bars.

## The viewer (`static/reports/rim/viewer.js`)

Used by both pages. The document sits in a frame, so the page's styles and the factsheet's cannot mix, and zoom scales
the whole frame: text, tables and pictures together.

- The factsheet opens fitted to the pane. The buttons, Ctrl + wheel or a trackpad pinch zoom the factsheet alone.
- Full screen turns into a Close button while the viewer fills the screen (Esc closes it too).
- The browser's own zoom also enlarges it: the viewer does not refit the page when `devicePixelRatio` changes.
- The preview is drawn from the data alone and opens at once, with grey moving boxes where pictures go. `preview-rim-images/<slum>/` then answers with each AVNI picture signed (or empty when it is missing or not an image) and the viewer fills the boxes in; a missing map reads MAP NOT AVAILABLE and a missing photo gives its room to the map. The PDF is still made from the fully checked data, and on the reports page it is asked for once the pictures are sorted out, so both share one fetch from AVNI. The maps are checked all at once, not one after another.
- The Factsheet / Changes tabs show only when the slum has a Changes tab.
- It is laid out at twice its size and scaled back. Browsers do not draw text below about 6px, which is why 6pt text
  stopped shrinking when the browser was zoomed out.
- On the reports page an orange dot marks a section with something missing, and the line under the sections says what.

## When the PDF is made again

The PDF service returns a stored file unless told to make it again. `rim_factsheet_pdf_generation` keeps a fingerprint
of the factsheet each stored PDF was made from (cache `rim_pdf`, on disk) and asks for a new one when the data or the
design has changed. "Generate RIM Report" always makes a new one.

## Tests

    python manage.py test reports.tests.test_rim_sheets reports.tests.test_rim_reports --settings=shelter.test_settings --noinput
