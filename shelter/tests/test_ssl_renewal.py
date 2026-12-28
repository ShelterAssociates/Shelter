"""deploy/auto_ssl_renew.sh with stand-ins for the certificate, the renewal, nginx and manage.py."""

import os
import shutil
import subprocess
import tempfile

from django.test import SimpleTestCase

SCRIPT = os.path.abspath("deploy/auto_ssl_renew.sh")


class RenewalTests(SimpleTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.certificate(60)
        self.program("bin/sudo", 'while [ "$1" = "-u" ]; do shift 2; done; exec "$@"')
        self.program("bin/service", 'echo "service $*" >> {0}/calls; touch {0}/nginx-up'.format(self.folder))
        self.program("bin/pgrep", "[ -e {}/nginx-up ]".format(self.folder))
        self.program("app/ENV3/bin/python", 'echo "manage $*" >> {}/calls'.format(self.folder))
        self.renewal("true")
        self.write("nginx-up", "")

    def path(self, name):
        return os.path.join(self.folder, name)

    def write(self, name, text):
        os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
        with open(self.path(name), "w") as handle:
            handle.write(text)

    def program(self, name, line):
        self.write(name, "#!/bin/bash\n{}\n".format(line))
        os.chmod(self.path(name), 0o755)

    def renewal(self, line):
        self.program("update.bash", "echo renewal >> {}/calls\n{}".format(self.folder, line))

    def certificate(self, days, name="cert.pem"):
        subprocess.check_call(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=test", "-days", str(days),
                               "-keyout", self.path("key.pem"), "-out", self.path(name)], stderr=subprocess.DEVNULL)

    def run_script(self, *args):
        names = {"CERT_PATH": "cert.pem", "UPDATE_SCRIPT": "update.bash", "PROJECT_DIR": "app", "LOG_FILE": "ssl.log"}
        env = dict(os.environ, PATH=self.path("bin") + ":" + os.environ["PATH"], **{key: self.path(name) for key, name in names.items()})
        code = subprocess.call(["bash", SCRIPT] + list(args), env=env, stdout=subprocess.DEVNULL)
        calls = open(self.path("calls")).read() if os.path.exists(self.path("calls")) else ""
        return code, calls

    def test_a_certificate_with_time_left_is_left_alone(self):
        self.assertEqual(self.run_script(), (0, ""))
        self.assertIn("days left", open(self.path("ssl.log")).read())

    def test_near_its_end_it_is_renewed_and_recorded(self):
        self.certificate(15)
        self.certificate(90, "new.pem")
        self.renewal("cp {0}/new.pem {0}/cert.pem".format(self.folder))
        code, calls = self.run_script()
        self.assertEqual(code, 0)
        self.assertIn("renewal", calls)
        self.assertIn("report_external_job ssl_renewal --exit-code 0", calls)

    def test_a_renewal_that_changes_nothing_is_reported_as_failed(self):
        self.certificate(10)
        code, calls = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("report_external_job ssl_renewal --exit-code 1", calls)

    def test_nginx_is_started_again_when_the_renewal_leaves_it_stopped(self):
        self.certificate(10)
        self.renewal("rm {}/nginx-up; exit 1".format(self.folder))
        code, calls = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("service nginx start", calls)

    def test_a_missing_certificate_is_reported(self):
        os.remove(self.path("cert.pem"))
        code, calls = self.run_script()
        self.assertEqual(code, 1)
        self.assertNotIn("renewal\n", calls)
        self.assertIn("--exit-code 1", calls)

    def test_check_only_changes_nothing(self):
        self.certificate(5)
        self.assertEqual(self.run_script("--check"), (0, ""))


class NightlyScriptTests(SimpleTestCase):
    def test_the_check_runs_before_the_sync_and_cannot_stop_it(self):
        text = open("deploy/AVNI_DAILY_SYNC.sh").read()
        line = next(line for line in text.splitlines() if "deploy/auto_ssl_renew.sh" in line and not line.startswith("#"))
        self.assertIn("||", line)
        self.assertLess(text.index(line), text.index("run_job avni_daily_sync"))

    def test_the_scripts_it_needs_are_in_git(self):
        listed = subprocess.check_output(["git", "ls-files", "--cached", "--others", "--exclude-standard", "deploy"]).decode("utf-8")
        for name in ("deploy/auto_ssl_renew.sh", "deploy/update_cert.bash"):
            self.assertIn(name, listed)
            self.assertTrue(os.access(name, os.X_OK), name)
