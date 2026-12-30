"""deploy/gunicorn_conf.py: shelter.sh loads it, and it can read a worker's memory."""

import importlib.util
import os
import re

from django.conf import settings
from django.test import SimpleTestCase

DEPLOY = os.path.join(settings.BASE_DIR, "deploy")


def load_conf():
    spec = importlib.util.spec_from_file_location("gunicorn_conf", os.path.join(DEPLOY, "gunicorn_conf.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GunicornConfTests(SimpleTestCase):
    def test_shelter_sh_starts_gunicorn_with_the_settings_file(self):
        with open(os.path.join(DEPLOY, "shelter.sh")) as script:
            self.assertIn("gunicorn -c /srv/Shelter/deploy/gunicorn_conf.py ", script.read())

    def test_recycled_workers_get_time_to_finish_emailed_exports(self):
        # A worker being replaced is stopped after --timeout seconds, with any export still running in it.
        with open(os.path.join(DEPLOY, "shelter.sh")) as script:
            text = script.read()
        self.assertIn("--max-requests 1000 --max-requests-jitter 100", text)
        self.assertGreaterEqual(int(re.search(r"--timeout (\d+)", text).group(1)), 1800)

    def test_worker_memory_is_read_and_the_limit_is_above_normal_work(self):
        conf = load_conf()
        self.assertGreater(conf.worker_mb(), 10)
        self.assertGreaterEqual(conf.MAX_WORKER_MB, 1000)
        self.assertTrue(callable(conf.post_worker_init))
