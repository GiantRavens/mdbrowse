"""Dead-browser self-heal: a warm Engine whose browser died (watchdog kill of
sibling engines, crash, OOM) must relaunch once instead of failing every later
fetch with "Target page, context or browser has been closed".

Unit tests mock Playwright; LiveRelaunchTest kills a real warm browser and
needs the venv's Chromium (skipped with MDBROWSE_LIVE=0)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb.capture import Engine, _descendant_browsers, browser_closed

CLOSED = "BrowserContext.new_page: Target page, context or browser has been closed"


class TargetClosedError(Exception):
    """Stand-in carrying Playwright's class name."""


class BrowserClosedSensorTest(unittest.TestCase):
    def test_detects_closed_by_message_and_class(self):
        self.assertTrue(browser_closed(Exception(CLOSED)))
        self.assertTrue(browser_closed(TargetClosedError("x")))

    def test_ignores_other_errors(self):
        self.assertFalse(browser_closed(Exception("net::ERR_NAME_NOT_RESOLVED")))
        self.assertFalse(browser_closed(Exception("Timeout 30000ms exceeded")))


class NewPageRelaunchTest(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = mock.patch.dict(os.environ, {"MDBROWSE_HOME": home.name})
        env.start()
        self.addCleanup(env.stop)
        self.log = os.path.join(home.name, "relaunch.jsonl")

    def _engine(self, connected=True):
        eng = Engine()
        eng._browser = mock.Mock()
        eng._browser.is_connected.return_value = connected
        eng._context = mock.Mock()
        return eng

    def _fresh(self, eng, page):
        def relaunch():
            eng._browser = mock.Mock()
            eng._browser.is_connected.return_value = True
            eng._context = mock.Mock()
            eng._context.new_page.return_value = page
        return relaunch

    def test_closed_context_relaunches_once_and_retries(self):
        eng, page = self._engine(), object()
        eng._context.new_page.side_effect = TargetClosedError(CLOSED)
        with mock.patch.object(eng, "_relaunch", side_effect=self._fresh(eng, page)) as rl:
            self.assertIs(eng._new_page(), page)
        rl.assert_called_once()
        with open(self.log) as f:
            self.assertEqual(json.loads(f.readline())["event"], "relaunch")

    def test_disconnected_browser_relaunches_before_new_page(self):
        eng, page = self._engine(connected=False), object()
        stale = eng._context
        with mock.patch.object(eng, "_relaunch", side_effect=self._fresh(eng, page)) as rl:
            self.assertIs(eng._new_page(), page)
        rl.assert_called_once()
        stale.new_page.assert_not_called()

    def test_still_closed_after_relaunch_fails_loud(self):
        eng = self._engine()
        eng._context.new_page.side_effect = TargetClosedError(CLOSED)

        def relaunch_still_dead():
            eng._context = mock.Mock()
            eng._context.new_page.side_effect = TargetClosedError(CLOSED)
        with mock.patch.object(eng, "_relaunch", side_effect=relaunch_still_dead) as rl:
            with self.assertRaises(TargetClosedError):
                eng._new_page()
        rl.assert_called_once()

    def test_unrelated_error_is_not_retried(self):
        eng = self._engine()
        eng._context.new_page.side_effect = RuntimeError("boom")
        with mock.patch.object(eng, "_relaunch") as rl:
            with self.assertRaises(RuntimeError):
                eng._new_page()
        rl.assert_not_called()


@unittest.skipIf(os.environ.get("MDBROWSE_LIVE") == "0", "live browser test disabled")
class LiveSiblingTest(unittest.TestCase):
    def test_watchdog_list_holds_only_its_own_engine(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            a, b = Engine(private=True, pw=pw), Engine(private=True, pw=pw)
            try:
                a._ensure()
                b._ensure()
                mine = set(_descendant_browsers(os.getpid(), a._token))
                theirs = set(_descendant_browsers(os.getpid(), b._token))
                self.assertTrue(mine and theirs)
                self.assertFalse(mine & theirs)
                for pid in mine:
                    os.kill(pid, 9)
                page = b._new_page()
                page.set_content("<p>still here</p>")
                self.assertIn("still here", page.content())
            finally:
                a.close()
                b.close()


@unittest.skipIf(os.environ.get("MDBROWSE_LIVE") == "0", "live browser test disabled")
class LiveRelaunchTest(unittest.TestCase):
    def test_worker_survives_killed_browser(self):
        from mdb.capture import EngineWorker, _descendant_browsers
        html = "data:text/html,<title>t</title><p>alive</p>"
        w = EngineWorker()
        try:
            w.capture(html, private=True, timeout=60)
            pids = _descendant_browsers(os.getpid())
            self.assertTrue(pids, "expected a warm chromium to kill")
            for p in pids:
                os.kill(p, 9)
            b = w.capture(html, private=True, timeout=60)   # failed before the fix
            self.assertIn("alive", str(b["doc"]))
        finally:
            w.close()


if __name__ == "__main__":
    unittest.main()
