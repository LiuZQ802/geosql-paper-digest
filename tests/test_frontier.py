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

    def test_journal_open_only(self):
        page = """<a href="/special-issues/proposal">Submit a Proposal</a>
          <a href="/journal/ijgi/special_issues/abc">Open for Submission Mapping cities
          Guest Editors: Smith 13 articles | Viewed by 9,999 Deadline: 31 March 2099</a>
          <a href="/journal/ijgi/special_issues/xyz">Closed Urban GIS</a>"""
        result, = parse("IJGI", page)
        self.assertEqual(result["date"], "2099-03-31")
        self.assertEqual(result["title"], "IJGI｜Mapping cities")
        page = """Open special issues<p>Special issue on “Ocean” <a href="/o.pdf">Call</a></p>
          Closed special issues<p>Special issue on “Radar” <a href="/r.pdf">Call</a></p>"""
        result, = parse("GRSM", page)
        self.assertEqual(result["title"], "GRSM｜Ocean")

    def test_meeting_stages(self):
        from scholar.frontier_sources import cutoff_rows
        body = "会议日期 2099年3月6日，摘要提交截止：2099年1月2日，摘要提交截止：2099年1月9日，报名截止2028-12-21"
        self.assertEqual(cutoff_rows(body), {"摘要提交": {"2099-01-02", "2099-01-09"}, "报名": {"2028-12-21"}})
        self.assertEqual(parse("cpgis", "Early-Bird Registration Deadline: March 15, 2099")[0]["date"], "2099-03-15")
        self.assertEqual(parse("igugis", "Paper Proposal Deadline: January 29th 2099")[0]["date"], "2099-01-29")

    def test_backoff_and_review_gate(self):
        from scholar.frontier import now
        with tempfile.TemporaryDirectory() as tmp:
            feed = Frontier(Path(tmp))
            page = f'<li>{now()[:10]} <a href="./award.html">院士增选有效候选人名单的公告</a></li>'
            feed.refresh({"cas3": page}.__getitem__)
            row, = feed.listing()["items"]
            self.assertIn("阶段", row["blocked"])
            self.assertNotIn("article", row)
            self.assertLess(feed.data["cas3"]["next"], feed.data["IJGIS"]["next"])
            calls = []
            feed.refresh(calls.append, automatic=True)
            self.assertFalse(calls)

    def test_search_cannot_generate(self):
        raw = """<rss><channel><title>Index</title><item><title>Example</title>
          <link>https://news.google.com/rss/articles/abc</link>
          <pubDate>Wed, 09 Dec 2026 08:30:00 -0500</pubDate>
          <source url="https://whu.edu.cn">News</source></item></channel></rss>"""
        row, = parse("talentIndex", raw)
        self.assertIn("未核实", row["review"])
        self.assertFalse(parse("talentIndex", raw.replace("whu.edu.cn", "whu.edu.cn.example.com")))

    def test_publication_does_not_follow_event_or_last_check(self):
        from scholar.frontier import record_publication
        row, = parse("cagis", '<a href="/123.html">关于召开学术年会的通知 2021-12-10</a>')
        detail(row, """<title>关于召开学术年会的通知</title>
          <meta property="article:published_time" content="2021-12-09T17:02:00Z">
          <meta property="article:modified_time" content="2022-01-01">
          <p>定于2022年1月8-9日在江苏省南京市召开</p>""")
        self.assertEqual(row["date"], "2022-01-08")
        self.assertEqual(row["publishedAt"], "2021-12-10T01:02:00+08:00")
        record_publication(row, "2020-03-01", "https://example.org/first")
        record_publication(row, "2022-03-01", "https://example.org/later")
        self.assertEqual(row["publishedAt"], "2020-03-01")
        self.assertEqual(row["publicationUrl"], "https://example.org/first")

    def test_publication_survives_absence(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = Frontier(Path(tmp))
            for uid, date in [(123, "2020-02-01"), (456, "2020-03-01"), (123, "2020-05-01")]:
                page = f'<a href="/{uid}.html">学术年会 {date}</a>'
                feed.refresh({"cagis":page}.__getitem__)
            row, = Frontier(Path(tmp)).listing()["items"]
            self.assertEqual(row["publishedAt"], "2020-02-01")
            self.assertEqual(row["date"], "2020-05-01")

    def test_journal_feed_proves_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = Frontier(Path(tmp))
            journal = """<div><div><div><h4>Special Issue on “Spatial data”</h4></div></div>
                <a href="/cfp.pdf">Call for Papers</a>
                Submission Date Start: 01 Jan 2098 Submission Date End: 11 Dec 2098</div>"""
            feed.refresh({"jstars":journal}.__getitem__)
            row, = feed.listing()["items"]
            self.assertNotIn("publishedAt", row)
            rss = """<rss><channel><item><title>Special Issue on “Spatial data”</title>
              <pubDate>Mon, 18 Dec 2023 19:10:05 +0000</pubDate>
              <link>https://www.grss-ieee.org/jstars-special-issues/spatial/</link>
              </item></channel></rss>"""
            feed.refresh({"jstars":journal,"grssnews":rss}.__getitem__)
            enriched, = feed.listing()["items"]
            self.assertEqual(enriched["publishedAt"], "2023-12-19T03:10:05+08:00")
            self.assertEqual(enriched["version"], row["version"])
            self.assertIn("jstars-special-issues/spatial/", enriched["article"]["references"])
