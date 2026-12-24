"""Behaviour that differs off macOS: cookies, provenance, copy and open."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb import cookies, host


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
