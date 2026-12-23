import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb import capture
from mdb.capture import Engine, browser_missing, heal_browsers
from mdb import browsers


class _CleanBrowserEnv(unittest.TestCase):
    """Each test resolves mdb's browser dir from scratch, env restored after."""
    def setUp(self):
        browsers._reset_for_tests()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(browsers._reset_for_tests)
        for k in (browsers.ENV_CHROMIUM, browsers.ENV_BROWSERS, browsers.ENV_PLAYWRIGHT):
            os.environ.pop(k, None)


MISSING = ("BrowserType.launch: Executable doesn't exist at /Users/x/Library/Caches/"
           "ms-playwright/chromium-1228/chrome-mac-arm64/Google Chrome for Testing.app\n"
           "Looks like Playwright was just installed or updated.")


class BrowserMissingTest(_CleanBrowserEnv):
    def test_detects_playwright_missing_build(self):
        self.assertTrue(browser_missing(Exception(MISSING)))

    def test_ignores_unrelated_launch_errors(self):
        self.assertFalse(browser_missing(Exception("Target page, context or browser has been closed")))
        self.assertFalse(browser_missing(Exception("Chromium distribution 'chrome' is not found")))


class HealBrowsersTest(_CleanBrowserEnv):
    def test_runs_playwright_install_for_this_interpreter_and_logs(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"MDBROWSE_HOME": home}), \
             mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            ok = heal_browsers(reason="unit")
            self.assertTrue(ok)
            cmd = run.call_args[0][0]
            self.assertEqual(cmd, [sys.executable, "-m", "playwright", "install", "--no-shell", "chromium"])
            with open(os.path.join(home, "heal.jsonl")) as f:
                rec = json.loads(f.readline())
            self.assertEqual(rec["event"], "heal.browsers")
            self.assertTrue(rec["ok"])
            self.assertEqual(rec["reason"], "unit")

    def test_failed_install_returns_false(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"MDBROWSE_HOME": home}), \
             mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(returncode=1, stdout="", stderr="boom")
            self.assertFalse(heal_browsers(reason="unit"))


class EngineLaunchHealTest(_CleanBrowserEnv):
    def _engine_with_pw(self, launch_side_effects):
        eng = Engine()
        eng._pw = mock.Mock()
        eng._pw.chromium.launch.side_effect = launch_side_effects
        return eng

    def test_missing_browser_heals_once_and_retries(self):
        sentinel = object()
        eng = self._engine_with_pw([Exception(MISSING), sentinel])
        with mock.patch.object(capture, "heal_browsers", return_value=True) as heal:
            got = eng._launch(headless=True)
        self.assertIs(got, sentinel)
        heal.assert_called_once()
        self.assertEqual(eng._pw.chromium.launch.call_count, 2)

    def test_second_failure_in_same_process_is_not_healed_again(self):
        eng = self._engine_with_pw([Exception(MISSING), Exception(MISSING)])
        with mock.patch.object(capture, "heal_browsers", return_value=True) as heal:
            with self.assertRaises(Exception):
                eng._launch(headless=True)
            with self.assertRaises(Exception):
                eng._launch(headless=True)
        heal.assert_called_once()

    def test_unrelated_error_is_reraised_without_heal(self):
        eng = self._engine_with_pw([RuntimeError("something else")])
        with mock.patch.object(capture, "heal_browsers") as heal:
            with self.assertRaises(RuntimeError):
                eng._launch(headless=True)
        heal.assert_not_called()

    def test_failed_heal_reraises_original(self):
        eng = self._engine_with_pw([Exception(MISSING)])
        with mock.patch.object(capture, "heal_browsers", return_value=False):
            with self.assertRaises(Exception) as cm:
                eng._launch(headless=True)
        self.assertIn("Executable doesn't exist", str(cm.exception))
        # The advice must name THIS interpreter, not a bare `playwright install`
        # (which runs whichever playwright is first on PATH — wrong revision).
        self.assertIn(f"{sys.executable} -m playwright install --no-shell chromium", str(cm.exception))
        self.assertIn("PLAYWRIGHT_BROWSERS_PATH=", str(cm.exception))
        self.assertIsInstance(cm.exception.__cause__, Exception)


if __name__ == "__main__":
    unittest.main()
