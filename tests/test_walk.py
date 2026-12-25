"""A redirect or reload can leave the walker facing a document with no
<html> or <body> (bbc.co.uk, pin 110). The capture waits for the new one,
and says why when none arrives.

The live tests need the venv's Chromium (skipped with MDBROWSE_LIVE=0)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb import capture
from mdb.capture import Engine

PAGE = "data:text/html,<title>t</title><p>old</p>"
# Drop the whole document, then bring back a new paragraph shortly after.
SWAP_JS = ("(() => { const d = document.documentElement; d.remove();"
           " setTimeout(() => { d.querySelector('p').textContent = 'arrived';"
           " document.appendChild(d); }, 700); })()")
NO_BODY = ("data:text/html,<title>t</title><script>"
           "setTimeout(() => document.body.remove(), 0)</script>")


@unittest.skipIf(os.environ.get("MDBROWSE_LIVE") == "0", "live browser test disabled")
class LiveWalkTest(unittest.TestCase):
    def setUp(self):
        self.engine = Engine(private=True, timeout=30)
        self.addCleanup(self.engine.close)

    def test_waits_for_a_document_swapped_after_settle(self):
        settle, calls = capture._settle, []

        def settle_then_swap(page, *args):
            settle(page, *args)
            if not calls:
                page.evaluate(SWAP_JS)
            calls.append(1)
        with mock.patch.object(capture, "_settle", settle_then_swap):
            self.assertIn("arrived", str(self.engine.capture(PAGE)["doc"]))

    def test_no_body_is_a_classified_failure(self):
        with self.assertRaisesRegex(RuntimeError, "no readable document"):
            self.engine.capture(NO_BODY)


if __name__ == "__main__":
    unittest.main()
