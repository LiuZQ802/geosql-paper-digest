import unittest
from unittest.mock import Mock

from scholar import main, studio_publish, wechat_layout


class DailyDraft(unittest.TestCase):
    def digest(self, routes, post):
        llm = Mock()
        llm.chat_json.return_value = {
            "post": post, "tldr": "读论文。", "problem": "问题。", "method": ["做法。"],
            "evidence": ["结果。"], "value": "贡献。", "limitations": ["限制。"],
            "verdict_reason": "原因。", "inspiration": ["私人建议。"],
        }
        paper = {"uid": "study", "kind": "deep", "_fulltext": ("Body", "pdf"),
                 "title": "Paper", "authors": [], "abstract": "Study"}
        cfg = {"profile": {"description": "Test"}, "llm": {"digest_model": routes}}
        paper["digest"] = main.digest(llm, paper, cfg)
        llm.chat_json.assert_called_once()
        self.assertIn('"post"', llm.chat_json.call_args.args[1])
        return studio_publish.catalog([paper])["papers"][0]

    def test_draft_from_same_request(self):
        paper = self.digest(["Qwen4-35B-A3B", "Qwen4-35B-A3B-2"],
                            {"title": "标题", "lead": "导读。", "closing": "结论。", "note": "private"})
        self.assertEqual(paper["digest"]["post"]["model"], "Qwen4-35B-A3B")
        self.assertNotIn("note", paper["digest"]["post"])
        self.assertNotIn("inspiration", paper["digest"])
        article = wechat_layout.template("feature", [paper])
        self.assertEqual(article["title"], "标题")
        self.assertEqual(article["summary"], "导读。")
        self.assertIn("结论。", article["body"])

    def test_missing_fields_or_other_model(self):
        for routes, post in [
            ("Qwen4-35B-A3B", {"title": "标题"}),
            (["Qwen4-35B-A3B", "other"], {"title": "标题", "lead": "导读。", "closing": "结论。"})]:
            paper = self.digest(routes, post)
            self.assertNotIn("post", paper["digest"])
            self.assertEqual(wechat_layout.template("brief", [paper])["title"], "Paper")
