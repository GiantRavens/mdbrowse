import os
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from unittest import mock

from mdb import capture
from mdb.capture import Engine, Unreachable, _tls_preflight, chrome_error


def _server(behaviour):
    """A localhost listener: 'silent' accepts and never speaks (the
    wallstreetjournal.com signature); 'garbage' answers with non-TLS bytes."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    held = []

    def run():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        held.append(conn)
        if behaviour == "garbage":
            conn.recv(1024)
            conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        time.sleep(3)
        conn.close()

    threading.Thread(target=run, daemon=True).start()
    return srv, srv.getsockname()[1]


class TlsPreflightTest(unittest.TestCase):
    def test_accepts_then_silent_reports_silence(self):
        srv, port = _server("silent")
        self.addCleanup(srv.close)
        t = time.monotonic()
        self.assertFalse(_tls_preflight("127.0.0.1", port, timeout=0.5))
        self.assertLess(time.monotonic() - t, 2)

    def test_any_answer_even_a_bad_one_is_alive(self):
        srv, port = _server("garbage")
        self.addCleanup(srv.close)
        self.assertTrue(_tls_preflight("127.0.0.1", port, timeout=2))

    def test_nothing_listening_is_dead(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        self.assertFalse(_tls_preflight("127.0.0.1", port, timeout=0.5))


class ChromeErrorTest(unittest.TestCase):
    def test_error_page_becomes_a_classified_failure(self):
        doc = {"url": "chrome-error://chromewebdata/", "blocks": [
            {"kind": "heading", "md": "This site can’t be reached"},
            {"kind": "p", "md": "The connection was reset."},
            {"kind": "p", "md": "ERR_CONNECTION_RESET"}]}
        msg = chrome_error(doc, "https://wallstreetjournal.com/")
        self.assertIn("'wallstreetjournal.com' could not be loaded", msg)
        self.assertIn("ERR_CONNECTION_RESET", msg)
        self.assertIn("The connection was reset.", msg)

    def test_real_pages_pass_through(self):
        self.assertIsNone(chrome_error({"url": "https://example.com/", "blocks": []},
                                       "https://example.com/"))


class TlsSilentIsAHintTest(unittest.TestCase):
    """Silence to OUR probe is not death: bbc's Fastly edge stalled Python
    and curl from a VPN exit while Chrome still (sometimes) got through.
    The host stays reachable; the browser navigates under a commit cap."""

    def _engine(self):
        eng = Engine()
        patches = [mock.patch.object(capture, "_dns_preflight", return_value="ok"),
                   mock.patch.object(capture, "_tcp_preflight", return_value=True),
                   mock.patch.object(capture, "_tls_preflight",
                                     side_effect=lambda h, p: h != "www.bbc.co.uk")]
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)
        return eng

    def test_silent_host_is_not_refused(self):
        eng = self._engine()
        self.assertEqual(eng._resolve_target("https://www.bbc.co.uk/"),
                         "https://www.bbc.co.uk/")
        self.assertIn("www.bbc.co.uk", eng._tls_silent)

    def test_silent_apex_prefers_a_clean_www_sibling(self):
        eng = self._engine()
        capture._tls_preflight.side_effect = lambda h, p: h != "wallstreetjournal.com"
        self.assertEqual(eng._resolve_target("https://wallstreetjournal.com/"),
                         "https://www.wallstreetjournal.com/")

    def test_silent_host_navigates_under_the_commit_cap(self):
        eng = self._engine()
        eng._tls_silent.add("www.bbc.co.uk")
        page = mock.Mock()
        eng._goto(page, "https://www.bbc.co.uk/", 30000)
        page.goto.assert_called_once_with("https://www.bbc.co.uk/", wait_until="commit",
                                          timeout=int(capture._TLS_SILENT_COMMIT_S * 1000))
        self.assertEqual(page.wait_for_load_state.call_args[0][0], "domcontentloaded")

    def test_failed_commit_is_classified_and_final(self):
        eng = self._engine()
        eng._tls_silent.add("wallstreetjournal.com")
        page = mock.Mock()
        page.goto.side_effect = Exception("Page.goto: net::ERR_CONNECTION_CLOSED at x")
        with self.assertRaises(Unreachable) as cm:
            eng._goto(page, "https://wallstreetjournal.com/", 30000)
        msg = str(cm.exception)
        self.assertIn("dead-but-resolving host", msg)    # checkin's expect_error
        self.assertIn("ERR_CONNECTION_CLOSED", msg)
        self.assertIn("VPN", msg)

    def test_healthy_host_uses_the_plain_goto(self):
        eng = self._engine()
        page = mock.Mock()
        eng._goto(page, "https://example.com/", 30000)
        page.goto.assert_called_once_with("https://example.com/",
                                          wait_until="domcontentloaded", timeout=30000)


if __name__ == "__main__":
    unittest.main()
