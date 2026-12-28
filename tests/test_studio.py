"""Exercise the local editing and export workflow without any live service."""
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup

from scholar import studio


PNG = b"\x89PNG\r\n\x1a\nsample"
PAPER = {
    "uid": "paper-1", "date": "2026-05-07", "title": "Sample paper", "title_zh": "空间分析",
    "authors": ["A. Author"], "url": "https://example.org/paper", "code_url": "https://example.org/code",
    "digest": {
        "tldr": "导读短句", "problem": "研究问题描述", "method": ["步骤一", "步骤二"],
        "evidence": ["证据一", "证据二"], "value": "研究价值描述", "limitations": ["适用范围描述"],
        "inspiration": ["仅供个人参考"], "verdict_reason": "私有评分理由",
    },
}
SKIM = {
    "uid": "paper-2", "title": "Another topic", "url": "https://example.org/second",
    "abstract_zh": "研究动机" * 50,
}


class StudioTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "公众号"
        self.home = Path(tmp.name) / "home"
        for mock in (
            patch.dict(os.environ, {"STUDIO_ACCESS_KEY": "", "SITE_PASSWORD": ""}),
            patch.object(studio.library, "papers", return_value=[PAPER, SKIM]),
            patch.object(studio.writer, "available", return_value=True),
            patch.object(studio.wechat, "configured", return_value=True),
            patch("requests.sessions.Session.request", side_effect=AssertionError("no network")),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.space = studio.Workspace(self.project, self.home)
        self.space.action("list", {})

    def create(self, kind="brief", ids=("paper-1",)):
        return self.space.action("create", {"template": kind, "papers": list(ids)})

    def test_public_templates_and_source_order(self):
        feature = self.create("feature")
        self.assertIn("步骤一\n\n步骤二", feature["draft"]["body"])
        self.assertIn("证据二", feature["html"])
        self.assertTrue(feature["warnings"])  # Unfinished conclusion
        brief = self.create()
        self.assertFalse(brief["warnings"])
        self.assertIn("证据一", brief["copy"])
        self.assertNotIn("证据二", brief["copy"])
        skim = self.create("brief", ("paper-2",))["draft"]
        self.assertLessEqual(len(skim["summary"]), 120)
        self.assertIn(SKIM["abstract_zh"], skim["body"])
        roundup = self.create("roundup", ("paper-2", "paper-1", "paper-2"))
        self.assertEqual(roundup["draft"]["papers"], ["paper-2", "paper-1"])
        self.assertLess(roundup["html"].index("Another topic"), roundup["html"].index("空间分析"))
        for result in (feature, brief, roundup):
            for content in (result["draft"]["body"], result["html"], result["copy"]):
                self.assertNotIn("仅供个人参考", content)
                self.assertNotIn("私有评分理由", content)
                self.assertNotIn(result["draft"]["notes"], content)
                self.assertIn(PAPER["url"], content)
        with self.assertRaises(ValueError):
            self.create("feature", ("paper-2", "paper-1"))

    def test_saved_state_survives_restart_and_conflicting_edits(self):
        draft = self.create()["draft"]
        current = self.space.action("save", {**draft, "title": "我的修订稿", "assets": ["extra.png"],
                                             "submitted": "no", "papers": []})["draft"]
        self.assertEqual(current["rev"], draft["rev"] + 1)
        self.assertEqual(current["assets"], [])
        self.assertEqual(current["papers"], draft["papers"])
        self.assertFalse(current.get("submitted"))
        for action in ("save", "archive", "image", "export"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.space.action(action, draft, PNG)
        for bad in ({"color": "red"}, {"cover": "unknown.png"}, {"title": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.space.action("save", {**current, **bad})
        other = studio.Workspace(self.project, self.home)
        self.assertEqual(other.action("read", {"id": draft["id"]})["draft"], current)
        self.assertTrue(other.action("archive", current)["archived"])
        self.assertTrue(other.action("list", {})["drafts"][0]["archived"])
        with self.assertRaises(ValueError):
            other.read("../other")

    def test_images_preview_and_portable_export(self):
        draft = self.create("blank", ())["draft"]
        with self.assertRaises(ValueError):
            self.space.action("image", draft, b"invalid")
        first = self.space.action("image", draft, PNG)
        second = self.space.action("image", first["draft"], PNG + b"cover")
        name, cover = first["added"], second["added"]
        edited = self.space.action("save", {
            **second["draft"], "title": "正文外的标题 <&>", "summary": "正文外的摘要",
            "cover": cover, "notes": "内部备注", "color": "#2E5339",
            "body": "## 1 实验\n\n**研究结果**与*说明*\n\n<script>alert(1)</script>\n\n"
                    "[原文](https://example.org/?a=1&b=2)\n\n"
                    f'![图1 "引号" & 实验]({name})\n\n**图1**说明\n\n![同图]({name})',
        })
        self.assertFalse(edited["warnings"])
        saved = edited["draft"]
        page = BeautifulSoup(edited["html"], "html.parser")
        self.assertEqual(page.img["src"], f'/img/{saved["id"]}/{name}')
        self.assertEqual(page.img["alt"], '图1 "引号" & 实验')
        self.assertEqual(page.a["href"], "https://example.org/?a=1&b=2")
        self.assertIn("#2E5339", page.strong["style"])
        self.assertEqual(page.em.text, "说明")
        self.assertIsNone(page.script)
        self.assertIn("<script>alert(1)</script>", page.text)
        self.assertNotIn("<img", edited["copy"])
        self.assertIn(name, edited["copy"])
        self.assertNotIn("正文外", edited["copy"])
        data = self.space.action("export", saved)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertCountEqual(archive.namelist(), ["article.md", "meta.md", "preview.html", name, cover])
            self.assertEqual(archive.read(name), PNG)
            self.assertEqual(archive.read(cover), PNG + b"cover")
            md = archive.read("article.md").decode()
            meta = archive.read("meta.md").decode()
            html = archive.read("preview.html").decode()
        self.assertIn(saved["body"], md)
        self.assertIn(saved["summary"], meta)
        self.assertIn(saved["title"], md)
        self.assertIn(saved["notes"], meta)
        for content in (md, html, edited["copy"], edited["html"]):
            self.assertNotIn(saved["notes"], content)
        preview = BeautifulSoup(html, "html.parser")
        self.assertEqual(preview.title.text, saved["title"])
        self.assertEqual(preview.main.img["src"], name)
        self.assertNotIn("/img/", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("复制正文", preview.text)

    def test_export_refuses_unavailable_images(self):
        draft = self.create()["draft"]
        for path in ("../secret.png", "https://example.org/image.jpg"):
            result = self.space.action("save", {**draft, "body": f"![示例]({path})"})
            draft = result["draft"]
            self.assertTrue(result["warnings"])
            self.assertNotIn("<img", result["html"])
            with self.assertRaises(ValueError):
                self.space.action("export", draft)

    def test_library_edit_does_not_change_originals(self):
        old = self.project / "output" / "earlier"
        old.mkdir(parents=True)
        body = "![封面](cover.png)\n\n**论文链接**\n\nhttps://example.org/paper\n"
        (old / "article.md").write_text(body, encoding="utf-8")
        (old / "cover.png").write_bytes(PNG)
        (old / "meta.md").write_text("**建议标题**\n\n旧标题\n\n**建议分享摘要**\n\n旧摘要", encoding="utf-8")
        self.assertEqual(self.space.action("list", {})["articles"][0]["images"], 1)
        draft = self.space.action("create", {"template": "library", "folder": "earlier"})["draft"]
        self.assertEqual(draft["sourceUrl"], PAPER["url"])
        self.assertEqual(draft["summary"], "旧摘要")
        self.assertEqual(self.space.asset(draft, draft["cover"]), PNG)
        with self.assertRaises(ValueError):
            self.space.asset(draft, "article.md")
        saved = self.space.action("save", {**draft, "title": "新标题", "body": body + "更多内容"})["draft"]
        with zipfile.ZipFile(io.BytesIO(self.space.action("export", saved))) as archive:
            self.assertEqual(archive.read("cover.png"), PNG)
            self.assertNotIn("旧标题", archive.read("meta.md").decode())
        self.assertEqual((old / "article.md").read_text(encoding="utf-8"), body)
        self.assertIn("旧标题", (old / "meta.md").read_text(encoding="utf-8"))

    @patch.object(studio.writer, "generate", return_value={"body": "导读"})
    def test_old_article_uses_evidence_only_for_requested_model_call(self, generate):
        old = self.project / "output" / "earlier"
        old.mkdir(parents=True)
        body = "**研究方法与结果**\n\n## 1 分析\n\n**这里是完整的一句话。**\n\n## 2 讨论\n\n正文"
        (old / "article.md").write_text(body, encoding="utf-8")
        (old / "text.txt").write_text("对应论文全文", encoding="utf-8")
        self.space.action("list", {})
        result = self.space.action("create", {"template": "library", "folder": "earlier"})
        self.assertNotIn("对应论文全文", str(result))
        self.assertFalse(any("空章节" in msg for msg in result["warnings"]))
        generate.assert_not_called()
        self.space.action("generate", {**result["draft"], "confirm": True})
        self.assertEqual(generate.call_args.args[0]["fullText"], "对应论文全文")

    @patch.object(studio.writer, "generate")
    def test_generation_requires_confirmation_and_leaves_saved_draft_intact(self, generate):
        draft = self.create()["draft"]
        with self.assertRaises(ValueError):
            self.space.action("generate", draft)
        multi = self.create("roundup", ("paper-1", "paper-2"))["draft"]
        with self.assertRaises(ValueError):
            self.space.action("generate", {**multi, "confirm": True})
        generate.assert_not_called()
        generate.return_value = {"title": "建议标题", "summary": "摘要", "notes": "内部审核", "body": "建议正文"}
        proposal = self.space.action("generate", {**draft, "confirm": True})
        generate.assert_called_once_with(PAPER, "brief", self.project)
        self.assertEqual(proposal["body"], "建议正文")
        self.assertEqual(self.space.read(draft["id"]), draft)

    def test_engine_selection_is_explicit_and_never_falls_back(self):
        draft = self.create()["draft"]
        with (patch.object(studio.writer, "generate") as team,
              patch.object(studio.writer, "generate_personal") as personal,
              patch.object(studio.codex, "generate") as codex):
            for name, target in (("team", team), ("api", personal), ("codex", codex)):
                target.return_value = {"body": name}
                result = self.space.action("generate", {**draft, "engine": name, "confirm": True})
                self.assertEqual(result["body"], name)
            for name in ("api", "codex"):
                with self.assertRaises(ValueError):
                    self.space.action("generate", {**draft, "engine": name})
            with self.assertRaises(ValueError):
                self.space.action("generate", {**draft, "engine": "unknown", "confirm": True})
            for target in (team, personal, codex):
                target.assert_called_once_with(PAPER, "brief", self.project)
            personal.side_effect = ValueError("API 不可用")
            with self.assertRaisesRegex(ValueError, "API 不可用"):
                self.space.action("generate", {**draft, "engine": "api", "confirm": True})
            team.assert_called_once()
            codex.assert_called_once()

    def test_settings_indicate_only_configured_engines(self):
        for options in ((False, False, False), (True, False, False), (False, True, True)):
            with (patch.object(studio.codex, "available", return_value=options[0]),
                  patch.object(studio.writer, "personal_available", return_value=options[1]),
                  patch.object(studio.writer, "available", return_value=options[2])):
                settings = self.space.action("list", {})["settings"]
                self.assertEqual(tuple(settings[k] for k in ("codex", "personalApi", "team")), options)
                self.assertIs(settings["ai"], any(options))

    def team_data(self, password):
        vault = studio.vault
        salt = os.urandom(16)
        key = vault._derive(password, salt, vault.ITERATIONS)
        paper = {**PAPER, "kind": "deep", "url": "https://arxiv.org/abs/2610.12345",
                 "figures": [{"url": "https://arxiv.org/html/2610.12345/fig1.png"}]}
        data = studio.studio_publish.catalog([paper])
        data.update(drafts=[{"id": "remote-draft"}], settings={"wechat": False})
        return json.dumps({"salt": vault._b64(salt), "iterations": vault.ITERATIONS,
                           "kdf": "PBKDF2-SHA256", **vault._encrypt(key, data)}).encode()

    @patch.dict(os.environ, STUDIO_ACCESS_KEY="test-team-access-only-712")
    @patch.object(studio.requests.Session, "get")
    def test_team_cache_round_trip_and_local_work(self, get):
        key = os.environ["STUDIO_ACCESS_KEY"]
        encrypted = self.team_data(key)
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.iter_content.return_value = [encrypted[:300], encrypted[300:]]
        draft = self.create()["draft"]
        with patch.object(studio.library, "papers", side_effect=AssertionError("no personal vault")):
            data = self.space.action("list", {})
            self.space.action("list", {})
        get.assert_called_once()
        self.assertEqual(get.call_args.args, (studio.CATALOG_URL,))
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertNotIn(key, str(get.call_args) + str(data))
        self.assertEqual(data["settings"]["catalogSource"], "pages")
        self.assertEqual(data["settings"]["catalogNotice"], "")
        self.assertTrue(data["settings"]["wechat"])
        self.assertEqual([d["id"] for d in data["drafts"]], [draft["id"]])
        self.assertEqual((self.home / "catalog.enc.json").read_bytes(), encrypted)
        self.assertIn(data["papers"][0]["pictures"][0]["key"], self.space.pictures.sources)
        self.assertEqual(data["papers"][0]["url"], "https://arxiv.org/abs/2610.12345")
        self.assertNotIn("仅供个人参考", str(data["papers"]))
        uploaded = self.space.action("image", draft, PNG)
        self.assertEqual(self.space.asset(uploaded["draft"], uploaded["added"]), PNG)
        get.side_effect = studio.requests.ConnectionError(key)
        offline = studio.Workspace(self.project, self.home).action("list", {})
        self.assertEqual(data["papers"], offline["papers"])
        self.assertIn("缓存", offline["settings"]["catalogNotice"])
        self.assertNotIn(key, str(offline))
        with patch.dict(os.environ, STUDIO_ACCESS_KEY="other-test-team-key-045"):
            invalid = self.space.action("list", {})
            self.assertFalse(invalid["papers"])
            self.assertIn("STUDIO_ACCESS_KEY", invalid["settings"]["catalogNotice"])
        with patch.dict(os.environ, SITE_PASSWORD="personal"):
            self.assertEqual(self.space.action("list", {})["settings"]["catalogSource"], "local")

    @patch.dict(os.environ, STUDIO_ACCESS_KEY="test-team-access-only-712")
    @patch.object(studio, "download_catalog")
    def test_failed_sync_does_not_hide_local_drafts_or_overwrite_cache(self, download):
        draft = self.create()["draft"]
        download.side_effect = studio.requests.ConnectionError("do not echo this")
        failed = self.space.action("list", {})
        self.assertIn("无法下载", failed["settings"]["catalogNotice"])
        self.assertNotIn("do not echo this", str(failed))
        self.assertEqual(failed["drafts"][0]["id"], draft["id"])
        self.assertFalse(failed["papers"])
        download.side_effect = None
        download.return_value = self.team_data(os.environ["STUDIO_ACCESS_KEY"])
        good = self.space.action("list", {})
        self.assertTrue(good["papers"])
        previous = download.return_value
        download.return_value = b'{"kdf":"invalid"}'
        corrupted = self.space.action("list", {"refresh": True})
        self.assertIn("无效", corrupted["settings"]["catalogNotice"])
        self.assertEqual((self.home / "catalog.enc.json").read_bytes(), previous)

    @patch.object(studio.writer, "generate", return_value={"body": "导读"})
    @patch.object(studio.subprocess, "run")
    def test_local_pdf_text_is_used_only_when_requested(self, run, generate):
        def fake_extract(argv, **kwargs):
            dest = Path(kwargs["cwd"])
            (dest / "text.txt").write_text("测试论文全文", encoding="utf-8")
            (dest / "figures_raw").mkdir()
            (dest / "figures_raw" / "figure.png").write_bytes(PNG)
            return SimpleNamespace(returncode=0)

        run.side_effect = fake_extract
        self.space.scripts.mkdir(parents=True)
        (self.space.scripts / "extract_pdf_assets.py").touch()
        draft = self.create("blank", ())["draft"]
        with self.assertRaises(ValueError):
            self.space.action("pdf", draft, b"invalid")
        result = self.space.action("pdf", draft, b"%PDF-test")
        self.assertTrue(result["draft"]["hasText"])
        self.assertEqual(len(result["draft"]["assets"]), 1)
        self.assertNotIn("测试论文全文", str(result))
        generate.assert_not_called()
        self.space.action("generate", {**result["draft"], "confirm": True})
        self.assertEqual(generate.call_args.args[0]["fullText"], "测试论文全文")

    @patch.object(studio.wechat, "submit", return_value="test-media-id")
    def test_submit_checks_confirmation_warnings_and_duplicate(self, send):
        draft = self.create()["draft"]
        with self.assertRaises(ValueError):
            self.space.action("submit", draft)
        invalid = self.create("blank", ())["draft"]
        with self.assertRaises(ValueError):
            self.space.action("submit", {**invalid, "confirm": True})
        send.assert_not_called()
        image = self.space.action("image", draft, PNG)
        name = image["added"]
        ready = self.space.action("save", {**image["draft"], "cover": name,
                                          "body": f"![封面]({name})\n\n" + draft["body"]})["draft"]
        submitted = self.space.action("submit", {**ready, "confirm": True})["draft"]
        self.assertEqual(self.space.read(ready["id"])["submitted"], "test-media-id")
        _, html, load_image = send.call_args.args
        self.assertEqual(load_image(name), PNG)
        self.assertEqual(BeautifulSoup(html, "html.parser").img["src"], name)
        self.assertNotIn("仅供个人参考", html)
        self.assertNotIn(ready["notes"], html)
        with self.assertRaises(ValueError):
            self.space.action("submit", {**submitted, "confirm": True})
        send.assert_called_once()
