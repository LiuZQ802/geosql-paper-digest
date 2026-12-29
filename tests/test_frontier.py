import tempfile
import unittest
from pathlib import Path

from scholar.frontier import Frontier, detail, parse


class FrontierTest(unittest.TestCase):
    def test_journal_deadline_change(self):
        def journal(end):
            return f"""<div><div><div><h4>Special Issue on “Spatial data”</h4></div></div>
                <a href="/cfp.pdf">Call for Papers</a>
                Submission Date Start: 01 Jan 2098 Submission Date End: {end} Dec 2098</div>"""

        with tempfile.TemporaryDirectory() as tmp:
            feed = Frontier(Path(tmp))
            feed.refresh({"jstars": journal(11)}.__getitem__)
            old = feed.listing()["items"][0]
            feed.refresh({"jstars": journal(19)}.__getitem__)
            row = Frontier(Path(tmp)).listing()["items"][0]
            self.assertEqual(old["id"], row["id"])
            self.assertNotEqual(old["version"], row["version"])
            self.assertIn("2098-12-11", row["change"])
            self.assertIn("https://www.grss-ieee.org/cfp.pdf", row["article"]["references"])
            with self.assertRaises(ValueError):
                parse("jstars", journal(11).replace("/cfp.pdf", "https://example.org/file.pdf"))

    def test_announcement_date_is_separate(self):
        row, = parse("cagis", '<a href="/123.html">关于召开学术年会的通知 2026-12-10</a>')
        self.assertEqual(row["label"], "发布")
        with self.assertRaises(ValueError):
            detail(row, "<title>其他会议</title>")
        detail(row, "<title>关于召开学术年会的通知</title><p>定于2027年1月8-9日在江苏省南京市召开</p>")
        self.assertEqual(row["label"], "开幕")
        self.assertEqual(row["date"], "2027-01-08")
        self.assertIn("2026-12-10", row["lead"])
