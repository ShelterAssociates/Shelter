"""Settings for `manage.py test`.

The historic migration chain cannot build a database from scratch (a missing
fixture and an invalid geometry default), so tests create tables straight from
the models. admin_view_permission registers models in a way that needs the real
admin tables, so it is left out.

    python manage.py test --settings=shelter.test_settings --noinput
"""

from shelter.settings import *  # noqa: F401,F403

INSTALLED_APPS = [app for app in INSTALLED_APPS if app != "admin_view_permission"]


class DisableMigrations(dict):
    def __contains__(self, item):
        return True

    def __getitem__(self, item):
        return None


MIGRATION_MODULES = DisableMigrations()
DEBUG = False
SITE_ENVIRONMENT = "prod"
# Explicit hosts, as on a real server (utils/checks.py refuses '*' when DEBUG is off).
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
# The developer's local_settings.py may point at prod's BIRT; tests do not use it.
BIRT_REPORT_URL = ""
# The same for a QGIS plugin trial on the developer's computer.
QGIS_TRIAL = False
BIRT_REPORT_CMD = ""
GOOGLE_API_KEY = "test-google-maps-key"
# Failed-login counters off by default; shelter/test_login_throttle.py switches them on.
CACHES = dict(CACHES, auth_throttle={"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
              design_preview={"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
              home_insights={"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
              invoices={"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
              mastersheet={"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "mastersheet-tests"},
              rim_pdf={"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "rim-pdf-tests"},
              qgis={"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "qgis-tests"})
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
ROUTINE_EMAILS_DEFAULT = True
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
# No test reaches the real AVNI: a call that no fake answers is refused at once.
AVNI_URL = "http://127.0.0.1:9/"
AVNI_USERNAME = AVNI_PASSWORD = "test"
AVNI_VOID_REMOVES_ALL_FROM = None
