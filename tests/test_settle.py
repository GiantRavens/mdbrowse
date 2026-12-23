import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb import capture


class SettleNeverWaitsForeverTest(unittest.TestCase):
    """Playwright reads timeout=0 as "no timeout". A spent settle budget must
    turn every wait into an immediate give-up, never an unbounded wait."""

    def _page(self):
        page = mock.Mock()
        # Thin page with scripts: takes the SPA-shell article wait.
        page.evaluate.side_effect = lambda js, *a: (
            True if "scripts.length" in js else
            0 if "innerText" in js or "textContent" in js else False)
        return page

    def _timeouts(self, page):
        return [c.kwargs["timeout"] for c in page.method_calls
                if "timeout" in c.kwargs]

    def test_spent_budget_never_passes_timeout_zero(self):
        page = self._page()
        capture._settle(page, 0)
        ts = self._timeouts(page)
        self.assertTrue(ts, "expected at least one Playwright wait")
        self.assertNotIn(0, ts)
        self.assertTrue(all(t >= 1 for t in ts), ts)

    def test_spent_budget_with_wait_selector(self):
        page = self._page()
        capture._settle(page, 0, wait_selector="#main")
        self.assertNotIn(0, self._timeouts(page))


if __name__ == "__main__":
    unittest.main()
