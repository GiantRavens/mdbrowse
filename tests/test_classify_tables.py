import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb.classify import classify, data_table_ids


def _row(cells, tbl, header=False, link=None):
    md = " ".join(c for c in cells if c)
    return {"kind": "row", "md": md, "cells": cells, "tbl": tbl, "header": header,
            "landmark": "main", "images": [],
            "links": [{"text": link, "href": "https://x.test/" + link}] if link else []}


def _registry(n=40):
    """IANA-style registry: header row, then rows whose reference link is
    most of the row's text (link-led by the feed heuristic)."""
    rows = [_row(["Value", "Description", "Reference"], 1, header=True)]
    for i in range(n):
        ref = f"RFC 9110, Section 15.{i}.1"
        rows.append(_row([str(100 + i), "OK", f"[{ref}](https://x.test/{i})"], 1, link=ref))
    return rows


def _bundle(blocks):
    return {"doc": {"url": "https://x.test/", "title": "t", "blocks": blocks,
                    "textLen": sum(len(b["md"]) for b in blocks)}}


class DataTableRowsAreNotFeedItemsTest(unittest.TestCase):
    def test_registry_table_is_recognised(self):
        self.assertEqual(data_table_ids(_registry()), {1})

    def test_link_heavy_registry_is_not_a_feed(self):
        self.assertNotEqual(classify(_bundle(_registry())).shape, "feed")

    def test_irregular_layout_rows_still_count(self):
        # HN-style layout table: no header, irregular cell counts.
        rows = []
        for i in range(30):
            t = f"Story headline number {i} here"
            rows.append(_row(["", f"[{t}](https://x.test/{i})"], 7, link=t))
            rows.append(_row(["12 points by someone 3 hours ago"], 7))
        self.assertEqual(data_table_ids(rows), set())


if __name__ == "__main__":
    unittest.main()
