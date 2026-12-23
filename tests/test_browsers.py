import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb import browsers, capture
from mdb.capture import Engine

MISSING = "BrowserType.launch: Executable doesn't exist at /nope/chrome"


class ResolveTest(unittest.TestCase):
    def test_captive_default_is_in_mdb_data_dir(self):
        st = browsers.resolve({"MDBROWSE_HOME": "/h"})
        self.assertEqual(st, {"path": "/h/browsers", "source": "captive", "executable": None})

    def test_existing_playwright_path_is_honoured(self):
        st = browsers.resolve({"MDBROWSE_HOME": "/h", "PLAYWRIGHT_BROWSERS_PATH": "/shared"})
        self.assertEqual((st["path"], st["source"]), ("/shared", "PLAYWRIGHT_BROWSERS_PATH"))

    def test_mdb_browsers_path_beats_playwright_path(self):
        st = browsers.resolve({"MDB_BROWSERS_PATH": "/mine", "PLAYWRIGHT_BROWSERS_PATH": "/shared"})
        self.assertEqual((st["path"], st["source"]), ("/mine", "MDB_BROWSERS_PATH"))

    def test_chromium_executable_override(self):
        st = browsers.resolve({"MDBROWSE_HOME": "/h", "MDB_CHROMIUM": "/Apps/Chrome"})
        self.assertEqual(st["executable"], "/Apps/Chrome")


class ConfigureTest(unittest.TestCase):
    def setUp(self):
        browsers._reset_for_tests()
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(browsers._reset_for_tests)
        for k in (browsers.ENV_CHROMIUM, browsers.ENV_BROWSERS, browsers.ENV_PLAYWRIGHT):
            os.environ.pop(k, None)

    def test_configure_exports_path_for_driver_and_installer(self):
        with tempfile.TemporaryDirectory() as home:
            os.environ["MDBROWSE_HOME"] = home
            st = browsers.configure()
            self.assertEqual(os.environ["PLAYWRIGHT_BROWSERS_PATH"], os.path.join(home, "browsers"))
            # Idempotent: a second call must not reclassify our own export as a user override.
            self.assertEqual(browsers.configure(), st)
            self.assertEqual(st["source"], "captive")

    def test_user_chosen_browser_passed_to_launch_and_never_healed(self):
        os.environ["MDB_CHROMIUM"] = "/nope/chrome"
        eng = Engine()
        eng._pw = mock.Mock()
        eng._pw.chromium.launch.side_effect = [Exception(MISSING)]
        with mock.patch.object(capture, "heal_browsers") as heal:
            with self.assertRaises(RuntimeError) as cm:
                eng._launch(headless=True)
            heal.assert_not_called()
        self.assertEqual(eng._pw.chromium.launch.call_args.kwargs["executable_path"], "/nope/chrome")
        self.assertIn("MDB_CHROMIUM", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
