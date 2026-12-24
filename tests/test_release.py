"""scripts/release.sh against throwaway repositories, with gh and curl faked."""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))

FORMULA = '''class Mdbrowse < Formula
  url "https://example.invalid/v0.9.0.tar.gz"
  sha256 "old"

  resource "dep" do
    url "https://example.invalid/dep.tar.gz"
    sha256 "dep-sha"
  end
end
'''


@unittest.skipUnless(shutil.which("shasum") and shutil.which("perl"),
                     "needs shasum and perl")
class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        fake = self.path("fake")
        self.write("fake/gh", '#!/bin/sh\n[ "$2" = view ] && exit 1\n'
                   f'echo "$@" >>{self.tmp}/gh.log\n')
        self.write("fake/curl", '#!/bin/sh\nwhile [ $# -gt 1 ]; do '
                   '[ "$1" = -o ] && echo tarball >"$2"; shift; done\n')
        for name in ("gh", "curl"):
            os.chmod(os.path.join(fake, name), 0o755)
        self.env = {
            "PATH": fake + ":/usr/bin:/bin", "HOME": self.tmp,
            "GIT_CONFIG_GLOBAL": self.path("gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1", "RELEASE_TAP_DIR": self.path("tap"),
            "RELEASE_GATE": "true",
        }
        self.write("gitconfig", "[user]\nname = M\nemail = m@example.invalid\n"
                   "[init]\ndefaultBranch = main\n")
        for name in ("repo", "tap"):
            self.git(self.tmp, "init", "-q", "--bare", f"{name}.git")
            self.git(self.tmp, "clone", "-q", f"{name}.git", name)
        os.makedirs(self.path("repo/scripts"))
        shutil.copy(os.path.join(ROOT, "scripts/release.sh"),
                    self.path("repo/scripts/release.sh"))
        self.write("repo/pyproject.toml", 'version = "1.0.0"\n')
        self.write("repo/src/mdb/__init__.py", '__version__ = "1.0.0"\n')
        self.write("repo/CHANGELOG.md",
                   "## Unreleased\n\n## 2026-01-01 — 1.0.0: first\n\nNotes.\n")
        self.write("tap/Formula/mdbrowse.rb", FORMULA)
        for name in ("repo", "tap"):
            self.git(self.path(name), "add", ".")
            self.git(self.path(name), "commit", "-qm", "start")
            self.git(self.path(name), "push", "-q", "origin", "main")

    def path(self, rel):
        return os.path.join(self.tmp, rel)

    def write(self, rel, text):
        os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
        with open(self.path(rel), "w") as f:
            f.write(text)

    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def release(self, *args, **env):
        return subprocess.run(
            ["bash", self.path("repo/scripts/release.sh"), *args],
            env={**self.env, **env}, capture_output=True, text=True, timeout=60)

    def remote_tags(self):
        return self.git(self.path("repo"), "ls-remote", "--tags", "origin")

    def formula(self):
        with open(self.path("tap/Formula/mdbrowse.rb")) as f:
            return f.read()

    def test_failed_gate_publishes_nothing(self):
        r = self.release(RELEASE_GATE="false")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.remote_tags(), "")
        self.assertFalse(os.path.exists(self.path("gh.log")))
        self.assertEqual(self.formula(), FORMULA)

    def test_release_bumps_only_the_formula_own_url_and_is_repeatable(self):
        for _ in range(2):
            r = self.release()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("refs/tags/v1.0.0", self.remote_tags())
        text = self.formula()
        self.assertIn("refs/tags/v1.0.0.tar.gz", text)
        self.assertNotIn('"old"', text)
        self.assertIn('    url "https://example.invalid/dep.tar.gz"', text)
        self.assertIn('    sha256 "dep-sha"', text)
        log = self.git(self.path("tap.git"), "log", "--format=%s", "main")
        self.assertEqual(log.split("\n")[:2], ["mdbrowse 1.0.0", "start"])

    def test_dry_run_changes_nothing(self):
        r = self.release("--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.remote_tags(), "")
        self.assertEqual(self.formula(), FORMULA)

    def test_uncommitted_tap_edit_stops_the_release(self):
        self.write("tap/Formula/mdbrowse.rb", FORMULA + "# edit\n")
        r = self.release()
        self.assertEqual(r.returncode, 1)
        self.assertIn("--include-tap-edits", r.stderr)
        self.assertEqual(self.remote_tags(), "")

    def test_ai_trailer_stops_the_release(self):
        self.git(self.path("repo"), "commit", "-q", "--allow-empty", "-m",
                 "x\n\nCo-Authored-By: a <a@example.invalid>")
        r = self.release()
        self.assertEqual(r.returncode, 1)
        self.assertIn("attribution", r.stderr)
        self.assertEqual(self.remote_tags(), "")


if __name__ == "__main__":
    unittest.main()
