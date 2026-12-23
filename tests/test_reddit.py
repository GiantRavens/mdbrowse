import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb import reddit
from mdb.classify import classify
from mdb.emit import emit_body
from mdb.reader import FORM, _form_url, parse_body


LISTING = {"kind": "Listing", "data": {"children": [
    {"kind": "t3", "data": {"title": f"post {i}", "permalink": f"/r/programming/comments/{i}/p/",
                            "url": f"https://example.com/{i}", "domain": "example.com",
                            "score": 10, "num_comments": 2, "subreddit": "programming",
                            "author": "someone", "is_self": False}}
    for i in range(3)]}}


class JsonUrlTest(unittest.TestCase):
    def test_listing_drops_query(self):
        self.assertEqual(reddit._json_url("https://old.reddit.com/r/programming/?utm_x=1"),
                         "https://www.reddit.com/r/programming/.json")

    def test_search_skips_json_without_a_fetch(self):
        with mock.patch("httpx.get") as get:
            self.assertIsNone(reddit.json_bundle(
                "https://www.reddit.com/r/programming/search?restrict_sr=on&q=x"))
            self.assertIsNone(reddit.json_bundle("https://www.reddit.com/search/?q=x"))
            get.assert_not_called()


class SearchFormTest(unittest.TestCase):
    def test_subreddit_searches_within_itself(self):
        f = reddit._search_form("https://www.reddit.com/r/programming")
        self.assertEqual((f["action"], f["param"], f["label"]),
                         ("https://www.reddit.com/r/programming/search?restrict_sr=on",
                          "q", "Search r/programming"))

    def test_front_page_searches_site_wide(self):
        f = reddit._search_form("https://www.reddit.com")
        self.assertEqual((f["action"], f["label"]),
                         ("https://www.reddit.com/search", "Search reddit"))


class ListingBundleTest(unittest.TestCase):
    def _bundle(self, url):
        resp = mock.Mock(status_code=200, headers={"content-type": "application/json"})
        resp.json.return_value = LISTING
        with mock.patch("mdb.cookies.for_httpx", return_value={"reddit_session": "x"}), \
             mock.patch("httpx.get", return_value=resp):
            return reddit.json_bundle(url)

    def test_reader_gets_a_search_box_that_submits_back_to_reddit(self):
        b = self._bundle("https://www.reddit.com/r/programming")
        _ll, foc = parse_body(emit_body(b, classify(b)), b)
        forms = [f for f in foc if f.kind == FORM]
        self.assertEqual(len(forms), 1)
        forms[0].value = "freebsd"
        self.assertEqual(_form_url(forms[0]),
                         "https://www.reddit.com/r/programming/search?restrict_sr=on&q=freebsd")
        # The search box is an affordance, not content: it must not change how
        # the listing classifies (live reddit listings classify as feeds).
        without = dict(b, doc=dict(b["doc"], blocks=[x for x in b["doc"]["blocks"]
                                                      if x["kind"] != "form"]))
        self.assertEqual(classify(b).shape, classify(without).shape)


if __name__ == "__main__":
    unittest.main()
