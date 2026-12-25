"""Behaviour that differs off macOS: cookies, provenance, copy and open."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb import cookies, host, safari, speech, x


class CaptureModeTest(unittest.TestCase):
    def test_no_cookie_source_is_not_called_authenticated(self):
        with mock.patch.object(cookies, "load", return_value=[]):
            self.assertEqual(cookies.capture_mode(False), "anonymous")

    def test_cookies_loaded_is_authenticated(self):
        with mock.patch.object(cookies, "load", return_value=[{"name": "s"}]):
            self.assertEqual(cookies.capture_mode(False), "authenticated")

    def test_private_never_reads_cookies(self):
        with mock.patch.object(cookies, "load") as load:
            self.assertEqual(cookies.capture_mode(True), "private")
        load.assert_not_called()


class CookiesFileTest(unittest.TestCase):
    LINES = ("# Netscape HTTP Cookie File\n"
             ".example.com\tTRUE\t/\tTRUE\t4102444800\tsid\tabc\n"
             "#HttpOnly_.example.com\tTRUE\t/\tFALSE\t0\thid\tx\n"
             ".example.com\tTRUE\t/\tFALSE\t1\told\tgone\n"
             "not a cookie\n")

    def _load(self, path):
        with mock.patch.dict(os.environ, {"MDB_COOKIES_FILE": path}), \
                mock.patch.object(cookies, "_cache", None), \
                mock.patch.object(cookies, "_parse") as safari_jar:
            got = cookies.load()
        safari_jar.assert_not_called()
        return got

    def test_named_file_is_read_and_expired_dropped(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write(self.LINES)
            f.flush()
            got = self._load(f.name)
        self.assertEqual([c["name"] for c in got], ["sid", "hid"])
        self.assertTrue(got[0]["secure"])
        self.assertTrue(got[1]["httponly"])

    def test_missing_file_gives_no_cookies(self):
        self.assertEqual(self._load("/nonexistent/cookies.txt"), [])


class OffMacTest(unittest.TestCase):
    def test_start_page_and_speech_explain_themselves(self):
        with mock.patch.object(safari.sys, "platform", "linux"):
            self.assertIn("does not have", safari.page_markdown("start"))
            self.assertFalse(speech.available())
            self.assertIsNone(speech.speak("hello"))


class XModeTest(unittest.TestCase):
    def test_cookieless_fetch_is_not_called_authenticated(self):
        d = {"text": "t", "user": {"screen_name": "a"}}
        self.assertEqual(x._bundle("u", d)["meta"]["mode"], "anonymous")
        self.assertEqual(x._bundle("u", d, True)["meta"]["mode"], "private")


class HostTest(unittest.TestCase):
    def test_clipboard_tool_per_platform(self):
        self.assertEqual(host.clipboard_command({}, "darwin"), ["pbcopy"])
        with mock.patch("shutil.which", return_value="/usr/bin/x"):
            self.assertEqual(host.clipboard_command({}, "linux")[0], "xclip")
            self.assertEqual(
                host.clipboard_command({"WAYLAND_DISPLAY": "w"}, "linux"),
                ["wl-copy"])
        with mock.patch("shutil.which", return_value=None):
            self.assertIsNone(host.clipboard_command({}, "linux"))

    def test_headless_linux_opens_nothing(self):
        with mock.patch.object(host.sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(host.subprocess, "Popen") as popen:
            self.assertEqual(host.open_url("https://example.com"), "")
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
