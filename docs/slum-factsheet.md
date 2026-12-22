# Slum (RIM) factsheet: preview and PDF

Staff open it from **Reports > Slum Factsheet**; the public opens it from a slum on the city map.

## One factsheet, drawn once

`templates/reports/rim_factsheet/factsheet.html` is the only template that draws it. The preview shows that document;
the PDF service (WeasyPrint, in the ShelterServices repository) is sent the same one.

- A page is one `.sheet` of 14 x 15 cm with everything at a fixed place (`partials/sheet_styles.html`).
- `services/rim_sheets.py` breaks the text into lines itself, measured with the Roboto files in `static/admin/fonts`,
  and the lines are printed as they are. The PDF carries the font inside it, so nothing depends on the fonts installed
  on the PDF server. The sizes in the two files belong together: change both.
- Answers that do not fit the grey block continue on a page of their own, "TOILET (CONTINUED)". Before, a long
  observation ran under the footer and its end was missing from the PDF.

The comparison of two surveys has its own templates (`compare*.html`) and shares only the header and footer bars.

## The viewer (`static/reports/rim/viewer.js`)

Used by both pages. The document sits in a frame, so the page's styles and the factsheet's cannot mix, and zoom scales
the whole frame: text, tables and pictures together.

- The factsheet opens fitted to the pane. The buttons, Ctrl + wheel or a trackpad pinch zoom the factsheet alone.
- The browser's own zoom also enlarges it: the viewer does not refit the page when `devicePixelRatio` changes.
- It is laid out at twice its size and scaled back. Browsers do not draw text below about 6px, which is why 6pt text
  stopped shrinking when the browser was zoomed out.
- On the reports page an orange dot marks a section with something missing, and the line under the sections says what.

## When the PDF is made again

The PDF service returns a stored file unless told to make it again. `rim_factsheet_pdf_generation` keeps a fingerprint
of the factsheet each stored PDF was made from (cache `rim_pdf`, on disk) and asks for a new one when the data or the
design has changed. "Generate RIM Report" always makes a new one.

## Tests

    python manage.py test reports.tests.test_rim_sheets reports.tests.test_rim_reports --settings=shelter.test_settings --noinput
