import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from scholar.frontier import Frontier, parse
from scholar.frontier_http import PublicHTTP, retry_seconds


class EventsTest(unittest.TestCase):
    def test_rounds_beijing_and_source_gate(self):
        event = dict(year=2099, id="test99", link="https://example.org/2099", timezone="AoE",
                     date="July 2099", place="China", timeline=[
                         {"abstract_deadline": "2099-01-01 23:59:59", "deadline": "2099-01-08 23:59:59"},
                         {"deadline": "2099-05-03 23:59:59"}, {"deadline": "TBD"}])
        sample = [dict(title="TEST", description="Test event", rank={"ccf": "A"}, confs=[event])]
        with tempfile.TemporaryDirectory() as home:
            feed = Frontier(Path(home))
            feed.refresh({"ccfddl": json.dumps(sample)}.__getitem__)
            rows = feed.listing()["items"]
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["dueAt"], "2099-01-02T19:59:59+08:00")
            self.assertEqual(rows[0]["links"][0], event["link"])
            self.assertNotIn("article", rows[0])
            self.assertNotIn("publishedAt", rows[0])
            self.assertIn("第 2 轮", rows[-1]["title"])
        event["link"] = "javascript:void(0)"
        with self.assertRaises(ValueError):
            parse("ccfddl", json.dumps(sample))

    def test_meeting_and_awards(self):
        rows = parse("rstsm", "RSTSM 2027 2027年2月26-28日 早鸟&本轮截稿 2026年12月31日 提交至 EI Compendex")
        self.assertEqual([row["date"] for row in rows], ["2027-02-26", "2026-12-31"])
        self.assertTrue(rows[0]["ei"])
        self.assertIn("未核实", rows[1]["note"])
        row, = parse("iocgm", "IOCGM 2027 发表时间: 2026-12-01 摘要投稿截止日期：2027年1月4日")
        self.assertEqual((row["publishedAt"], row["date"]), ("2026-12-01", "2027-01-04"))
        for title, stage in [("测绘科学奖获奖名单公示", "公示或初评"), ("测绘工程获奖名单", "结果公布")]:
            row, = parse("cagis", f'<a href="/123.html">{title} 2026-12-01</a>')
            self.assertEqual((row["kind"], row["stage"]), ("奖项动态", stage))

    @patch("scholar.frontier_http.time.sleep")
    @patch("scholar.frontier_http.requests.get")
    def test_host_cooldown_survives_restart(self, get, sleep):
        def response(status, **headers):
            r = MagicMock(status_code=status, headers=headers)
            r.__enter__.return_value = r
            r.iter_content.return_value = [b"calendar"]
            return r
        get.side_effect = [response(200, ETag="v1"), response(304),
                           response(429, **{"Retry-After": "7200"})]
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home)
            client = PublicHTTP(folder)
            url = "https://example.org/data"
            self.assertEqual(client.get(url), b"calendar")
            self.assertEqual(client.get(url), b"calendar")
            self.assertEqual(get.call_args.kwargs["headers"]["If-None-Match"], "v1")
            sleep.assert_called()
            with self.assertRaisesRegex(ValueError, "429"):
                client.get(url)
            with self.assertRaisesRegex(ValueError, "冷却"):
                PublicHTTP(folder).get(url + "2")
            self.assertEqual(get.call_count, 3)
            self.assertEqual(retry_seconds("7200"), 7200)
            self.assertGreater(retry_seconds("Thu, 01 Jan 2099 00:00:00 GMT"), 0)
