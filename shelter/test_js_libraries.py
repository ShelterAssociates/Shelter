"""No JavaScript/CSS library with known vulnerabilities is published under /static/ or linked from a page."""

import re
import subprocess

from django.apps import apps
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase

# (name, banner pattern, lowest safe version)
LIBRARIES = [
    ("jQuery UI", re.compile(r"jQuery UI - v([0-9.]+)|\.ui\.version=\"([0-9.]+)\"|ui\.version = \"([0-9.]+)\""), "1.13.2"),
    ("jQuery", re.compile(r"jQuery (?:JavaScript Library )?v([0-9.]+)"), "3.5.0"),
    ("datepicker", re.compile(r"Datepicker for Bootstrap v([0-9.]+)"), "0"),
    ("Bootstrap", re.compile(r"Bootstrap\s+v([0-9.]+)"), "5.3.9"),
    ("JSZip", re.compile(r"JSZip v([0-9.]+)"), "3.8.0"),
    ("SheetJS", re.compile(r"SheetJS[\s\S]*?\.version=\"([0-9.]+)\""), "0.20.2"),
]

# Old copies still to be replaced, by published path.
PENDING = {
}

STATIC_TAG = re.compile(r"""\{%\s*static\s+['"]([^'"]+\.(?:js|css))['"]\s*%\}""")
COMMENTS = re.compile(r"<!--.*?-->|\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}", re.DOTALL)
CDN = re.compile(r"""(?:src|href)=["'](https?://[^"']+\.(?:js|css))["']""")


def version(text):
    return tuple(int(part) for part in text.split("."))


def published_files():
    for finder in finders.get_finders():
        for path, storage in finder.list(apps.get_app_config("staticfiles").ignore_patterns + ["*.map"]):
            if path.endswith((".js", ".css")):
                yield path, storage


def identify(storage, path):
    with storage.open(path) as handle:
        data = handle.read().decode("utf-8", "replace")
    for name, pattern, lowest in LIBRARIES:
        text = data if name in ("jQuery UI", "SheetJS") else data[:3000]
        match = pattern.search(text)
        if match:
            return name, next(group for group in match.groups() if group), lowest
    return None


def templates():
    files = subprocess.check_output(["git", "ls-files", "*.html"], universal_newlines=True).split()
    return {path: COMMENTS.sub("", open(path, encoding="utf-8").read()) for path in files}


class PublishedLibraryTests(SimpleTestCase):
    def test_no_old_library_is_published(self):
        old = {}
        for path, storage in published_files():
            hit = identify(storage, path)
            if hit and version(hit[1]) < version(hit[2]):
                old[path] = "%s %s" % hit[:2]
        self.assertEqual(sorted(set(old) - set(PENDING)), [], old)

    def test_pending_list_has_no_stale_entries(self):
        published = {path for path, _ in published_files()}
        self.assertEqual(sorted(set(PENDING) - published), [])

    def test_bootstrap_is_version_5(self):
        for path in ("js/bootstrap-5.3.9.bundle.min.js", "css/bootstrap-5.3.9.min.css"):
            self.assertRegex(open(finders.find(path), encoding="utf-8").read(3000), r"Bootstrap\s+v5\.3\.9")

    def test_no_bootstrap_3_file_is_published(self):
        self.assertEqual([path for path, _ in published_files() if re.search(r"bootstrap-3|bootstrap-datepicker\.js$", path)], [])


class PageLinkTests(SimpleTestCase):
    def test_every_static_script_and_stylesheet_exists(self):
        missing = [(path, ref) for path, text in templates().items()
                   for ref in STATIC_TAG.findall(text) if not finders.find(ref)]
        self.assertEqual(missing, [])

    def test_cdn_links_have_a_fixed_version(self):
        loose = [(path, url) for path, text in templates().items() for url in CDN.findall(text)
                 if "latest" in url or not re.search(r"[@/-]v?[0-9]+\.[0-9]+", url)]
        self.assertEqual(loose, [])

    def test_pages_use_the_current_files(self):
        old_names = re.compile(r"js/bootstrap\.min\.js|css/bootstrap\.min\.css|bootstrap-3\.|js/jszip\.min\.js|admin/js/jquery(\.min)?\.js")
        self.assertEqual([path for path, text in templates().items()
                          if "rest_framework" not in path and old_names.search(text)], [])

    def test_bootstrap_is_loaded_only_by_the_partials(self):
        direct = re.compile(r"bootstrap-5\.[0-9][^\"']*\.(?:js|css)|sa-bs5-compat\.css")
        self.assertEqual(sorted(path for path, text in templates().items()
                                if direct.search(text) and not path.startswith("templates/partials/")), [])


# Bootstrap 3 markup that Bootstrap 5 ignores (a button that silently does nothing).
BS3_MARKUP = re.compile(r"\bdata-(?:toggle|target|dismiss|parent|ride|slide|slide-to|spy)\s*=|"
                        r"\b(?:pull-left|pull-right)\b|class=\"(?:[^\"]* )?(?:hide|hidden)(?: [^\"]*)?\"|Class\(['\"](?:hide|hidden)['\"]\)")


def source_files():
    files = subprocess.check_output(["git", "ls-files", "*.html", "*.js", "*.py"], universal_newlines=True).split()
    skip = re.compile(r"\.min\.js$|^static/admin/|rest_framework|/migrations/|test_js_libraries\.py$|"
                      r"static/js/(?:jquery|leaflet|bootstrap|maplabel|xlsx|jszip|dataTables|buttons|pivot)")
    for path in files:
        if not skip.search(path):
            try:
                yield path, open(path, encoding="utf-8").read()
            except (OSError, UnicodeDecodeError):
                continue


class Bootstrap5MarkupTests(SimpleTestCase):
    def test_no_bootstrap_3_data_attributes(self):
        found = [(path, match.group(0)) for path, text in source_files() for match in BS3_MARKUP.finditer(COMMENTS.sub("", text))]
        self.assertEqual(found, [])
