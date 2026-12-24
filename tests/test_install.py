"""scripts/install.sh and the ./mdb launcher: the paths that need no network."""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))


class InstallTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.src = os.path.join(self.tmp, "src")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.src, "scripts"))
        os.makedirs(self.home)
        for rel in ("mdb", "pyproject.toml", "scripts/install.sh"):
            shutil.copy(os.path.join(ROOT, rel), os.path.join(self.src, rel))
        self.env = {"HOME": self.home, "PATH": "/usr/bin:/bin"}

    def run_sh(self, script, *args, **env):
        return subprocess.run(["/bin/sh", script, *args], env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)

    def install(self, *args):
        return self.run_sh(os.path.join(self.src, "scripts", "install.sh"), *args)

    @unittest.skipIf(os.path.exists("/usr/bin/uv"), "uv is on the bare PATH")
    def test_plan_changes_nothing(self):
        r = self.install("--plan")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("uv            MISSING", r.stdout)
        self.assertEqual(os.listdir(self.home), [])
        self.assertFalse(os.path.exists(os.path.join(self.src, ".venv")))

    @unittest.skipIf(os.path.exists("/usr/bin/uv"), "uv is on the bare PATH")
    def test_missing_uv_is_a_recorded_failure_with_a_remedy(self):
        r = self.install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("--install-uv", r.stderr)
        records = [os.path.join(d, f) for d, _, fs in os.walk(self.home)
                   for f in fs if f == "install.jsonl"]
        self.assertEqual(len(records), 1)
        with open(records[0]) as f:
            self.assertIn('"phase":"uv","event":"failure"', f.read())

    def test_launcher_follows_symlinks_to_the_checkout(self):
        links = os.path.join(self.tmp, "bin")
        os.makedirs(links)
        os.symlink("../src/mdb", os.path.join(links, "real"))
        os.symlink(os.path.join(links, "real"), os.path.join(links, "mdb"))
        r = self.run_sh(os.path.join(links, "mdb"), MDBROWSE_NO_BOOTSTRAP="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{self.src}/.venv", r.stderr)


if __name__ == "__main__":
    unittest.main()
