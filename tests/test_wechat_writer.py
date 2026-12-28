import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from scholar import wechat_writer as writer


class WriterTests(unittest.TestCase):
    def setUp(self):
        self.project = Path("example")
        self.paper = {
            "title": "Example", "abstract": "An abstract", "url": "https://example.org/paper",
            "code_url": "https://example.org/project", "notes": "private",
            "digest": {"method": ["A"], "evidence": ["B"], "inspiration": ["private"]},
        }
        self.config = {
            "llm": {
                "digest_model": ["local", "disabled"], "fulltext_max_chars": 20,
                "endpoints": {
                    "disabled": {"base_url_env": "DISABLED_URL", "api_key_env": "DISABLED_KEY"}
                },
            }
        }
        self.style = "# 规范\n## 对照例子\nprivate\n## 标点与表达\n测试行文要求"
        self.env = {"LLM_BASE_URL": "https://example.invalid/v1", "LLM_API_KEY": "test"}
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch.object(Path, "read_text", autospec=True, side_effect=self.read))
        self.chat = self.enterContext(patch.object(writer.LLM, "chat_json"))
        self.chat.return_value = {
            "title": "标题示例", "summary": "分享摘要", "guide": "导读中的**重点**。",
            "sections": [{"heading": "方法", "text": "方法解释。"}],
            "closing": "结论。", "citation": "Example (2026).", "notes": "待查。",
        }

    def read(self, path, **kwargs):
        if path == writer.ROOT / "config.yaml":
            return json.dumps(self.config)
        if path == self.project / "skills/wechat-paper-digest/references/writing-style.md":
            return self.style
        raise AssertionError(f"Unexpected file read: {path}")

    def test_availability_is_local_only(self):
        self.assertTrue(writer.available())
        self.config["llm"]["wechat_model"] = "disabled"
        self.assertFalse(writer.available())
        self.config["llm"]["wechat_model"] = "another"
        del os.environ["LLM_API_KEY"]
        self.assertFalse(writer.available())
        self.chat.assert_not_called()

    def test_team_dedicated_endpoint_only(self):
        self.config["llm"]["digest_model"] = ["team", "disabled"]
        self.config["llm"]["endpoints"]["team"] = {"base_url_env": "TEAM_URL", "api_key_env": "TEAM_KEY"}
        with patch.dict(os.environ, {"TEAM_URL": "https://team.invalid/v1", "TEAM_KEY": "key"}, clear=True):
            self.assertTrue(writer.available())
            writer.generate(self.paper, "brief", self.project)
        self.assertEqual(self.chat.call_args.args[0], ["team"])

    def test_personal_api_requires_all_values_no_team_defaults(self):
        with patch.object(writer.requests.Session, "request") as request:
            for base in ("", "http://api.invalid/v1", "https://user:pass@host/v1",
                         "https://host/v1?key=private", "https://host:invalid/v1"):
                with patch.dict(os.environ, WECHAT_BASE_URL=base, WECHAT_MODEL="mine", WECHAT_API_KEY="key"):
                    self.assertFalse(writer.personal_available())
                    with self.assertRaises(ValueError):
                        writer.generate_personal(self.paper, "brief", self.project)
            with patch.dict(os.environ, WECHAT_BASE_URL="https://api.invalid/v1", WECHAT_MODEL="mine"):
                self.assertFalse(writer.personal_available())
            with patch.dict(os.environ, WECHAT_BASE_URL="https://api.invalid/v1", WECHAT_API_KEY="key"):
                self.assertFalse(writer.personal_available())
            request.assert_not_called()
        self.chat.assert_not_called()

    def test_personal_api_isolated_explicit_model_and_endpoint(self):
        with (patch.dict(os.environ, WECHAT_BASE_URL="http://localhost:8123/v1/",
                         WECHAT_API_KEY="mine-only", WECHAT_MODEL="mine"),
              patch.object(writer.requests.Session, "post") as post):
            self.assertTrue(writer.personal_available())
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"choices": [{"message": {
                "content": json.dumps(self.chat.return_value)}}]}
            draft = writer.generate_personal(self.paper, "brief", self.project)
            self.assertIn("导读中的**重点**", draft["body"])
            post.assert_called_once()
            self.assertEqual(post.call_args.args, ("http://localhost:8123/v1/chat/completions",))
            args = post.call_args.kwargs
            self.assertEqual(args["headers"], {"Authorization": "Bearer mine-only"})
            self.assertEqual(args["json"]["model"], "mine")
            self.assertNotIn("private", str(args["json"]))
            self.assertFalse(args["allow_redirects"])
            post.return_value.status_code = 307
            with self.assertRaisesRegex(ValueError, "个人 API"):
                writer.generate_personal(self.paper, "brief", self.project)
            self.assertEqual(post.call_count, 2)
        self.chat.assert_not_called()

    def test_feature_limits_and_discloses_evidence(self):
        draft = writer.generate(self.paper, "feature", self.project)
        models, prompt, data = self.chat.call_args.args
        self.assertEqual(models, ["local"])
        self.assertNotIn("private", prompt + data)
        self.assertIn("测试行文要求", prompt)
        self.assertIn("wechat-paper-digest", prompt)
        self.assertIn("五到六节", prompt)
        self.assertIn("团队 API · local", draft["notes"])
        self.assertEqual(writer.team_models(), ["local"])
        self.assertEqual(json.loads(data)["日报解读"]["method"], ["A"])
        self.assertEqual(set(draft), {"title", "summary", "body", "notes"})
        self.assertIn("未读取论文正文", draft["notes"])
        self.assertIn("待查", draft["notes"])
        body = draft["body"]
        self.assertNotIn("待查", body)
        self.assertNotIn("标题示例", body)
        self.assertNotIn("分享摘要", body)
        self.assertTrue(body.startswith("**内容导读**\n\n导读中的**重点**。"))
        self.assertLess(body.index(self.paper["code_url"]), body.index(self.paper["url"]))
        self.assertLess(body.index(self.paper["url"]), body.index("## 1 方法"))
        self.assertIn("**本文引用信息**", body)

    def test_uploaded_full_text_overrides_digest_and_keeps_character_limit(self):
        self.config["llm"]["wechat_model"] = "editor"
        upload = {"paper": self.paper, "fullText": "原" * 20 + "不发送", "notes": "private"}
        draft = writer.generate(upload, "brief", self.project)
        models, prompt, data = self.chat.call_args.args
        self.assertEqual(models, ["editor"])
        self.assertIn("短讯", prompt)
        self.assertNotIn("日报解读", data)
        self.assertEqual(json.loads(data)["fullText"], "原" * 20)
        self.assertIn("前20字符", draft["notes"])

    def test_missing_evidence_or_unknown_template_never_calls_llm(self):
        for template in ("feature", "unknown"):
            with self.assertRaises(ValueError):
                writer.generate({"title": "仅标题"}, template, self.project)
        self.chat.assert_not_called()

    def test_flags_unmatched_percentages_only_in_notes(self):
        self.paper["abstract"] = "Reference score 24.1 %."
        self.chat.return_value["guide"] = "得分从24.1%升至31.6%。"
        draft = writer.generate(self.paper, "feature", self.project)
        self.assertIn("31.6%", draft["notes"])
        self.assertNotIn("24.1%", draft["notes"])
        self.assertNotIn("请特别核查", draft["body"])

    def test_reject_images_unverified_urls_and_malformed_responses(self):
        valid = self.chat.return_value
        for invalid in ({"guide": "![图](picture.png)"}, {"guide": "<img src=x>"}, {"guide": ""},
                        {"summary": "字" * 121}, {"sections": {}}, {"citation": "https://fake.test"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.chat.return_value = {**valid, **invalid}
                writer.generate(self.paper, "feature", self.project)

    def test_does_not_leak_upstream_response(self):
        self.chat.side_effect = RuntimeError("private upstream message")
        with self.assertRaises(ValueError) as caught:
            writer.generate(self.paper, "brief", self.project)
        self.assertNotIn("private", str(caught.exception))
