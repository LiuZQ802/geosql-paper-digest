import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from scholar import wechat_codex as codex


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.project = Path("example-project")
        self.binary = self.enterContext(patch.object(codex, "_binary", return_value="codex"))
        self.run = self.enterContext(patch.object(subprocess, "run"))
        self.paper = {"title": "Study", "abstract": "A & B", "url": "https://example.org/study",
                      "notes": "private", "digest": {"method": ["C"], "inspiration": ["private"]}}
        self.article = {"title": "示例", "summary": "摘要", "guide": "研究导读。",
                        "sections": [{"heading": "任务", "text": "操作方法。"}], "notes": "编辑可见"}

    def test_isolated_stdin_and_validated_output(self):
        def check(command, **options):
            self.assertEqual(command[:2], ["codex", "exec"])
            self.assertEqual(command[-1], "-")
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            for flag in ("--ephemeral", "--ignore-user-config", "features.shell_tool=false",
                         "features.apps=false", "mcp_servers={}", 'web_search="disabled"'):
                self.assertIn(flag, command)
            self.assertFalse(options["shell"])
            self.assertTrue(options["check"])
            self.assertGreater(options["timeout"], 0)
            self.assertNotIn("A & B", str(command))
            self.assertNotIn("private", str(options["env"]))
            scratch = Path(options["cwd"])
            schema = Path(command[command.index("--output-schema") + 1])
            self.assertEqual([schema], list(scratch.iterdir()))
            self.assertIn("sections", json.loads(schema.read_text())["required"])
            prompt = options["input"].decode()
            self.assertIn("A & B", prompt)
            self.assertNotIn("private", prompt)
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(self.article).encode())

        self.run.side_effect = check
        with patch.dict(os.environ, {"SITE_PASSWORD": "private", "WECHAT_APP_SECRET": "private",
                                     "LLM_API_KEY": "private", "OPENAI_API_KEY": "private"}):
            draft = codex.generate(self.paper, "brief", self.project)
        self.assertFalse(Path(self.run.call_args.kwargs["cwd"]).exists())
        self.assertEqual(set(draft), {"title", "summary", "body", "notes"})
        self.assertIn(self.paper["url"], draft["body"])
        self.assertIn("## 1 任务", draft["body"])
        self.assertNotIn("编辑可见", draft["body"])
        self.assertIn("未读取论文正文", draft["notes"])

    def test_upload_and_invalid_image(self):
        self.run.return_value.stdout = json.dumps({**self.article, "guide": "![图](fake.png)"}).encode()
        with self.assertRaisesRegex(ValueError, "图片"):
            codex.generate({"paper": self.paper, "fullText": "原始论文"}, "feature", self.project)
        self.assertIn("原始论文", self.run.call_args.kwargs["input"].decode())

    def test_missing_evidence_and_missing_installation(self):
        self.assertTrue(codex.available())
        with self.assertRaisesRegex(ValueError, "缺少论文"):
            codex.generate({}, "brief", self.project)
        self.binary.return_value = None
        self.assertFalse(codex.available())
        with self.assertRaisesRegex(ValueError, "未找到"):
            codex.generate(self.paper, "brief", self.project)
        self.run.assert_not_called()

    def test_failure_and_timeout_redacted(self):
        for failure in (subprocess.CalledProcessError(1, ["private"]), subprocess.TimeoutExpired("private", 1)):
            self.run.side_effect = failure
            with self.assertRaises(ValueError) as caught:
                codex.generate(self.paper, "brief", self.project)
            self.assertNotIn("private", str(caught.exception))
            self.assertFalse(Path(self.run.call_args.kwargs["cwd"]).exists())
