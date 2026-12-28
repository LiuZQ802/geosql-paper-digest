import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scholar import vault
from scholar.wechat_library import articles, image_path, papers


class LibraryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.data = self.project / "data"
        self.daily = self.data / "daily"
        self.uploads = self.data / "uploads"
        self.daily.mkdir(parents=True)
        self.uploads.mkdir()
        self.root = self.project / "output" / "论文A"
        self.root.mkdir(parents=True)
        for mock in (
            patch.multiple(vault, DATA=self.data, META=self.data / "vault.json", _key=None),
            patch.dict(os.environ, {"SITE_PASSWORD": "sample-password"}),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_dedupe_keeps_earliest_key_and_digest_and_merges_ids(self):
        vault.save(self.data / "index.json", {"tracks": [{"id": "gis", "name": "空间数据"}]})
        digest = {"method": ["示例"], "evidence": ["数据"]}
        vault.save(self.daily / "2026-06-30.json", {
            "deep": [{"uid": "arxiv:2611.00001", "title": "First title", "digest": digest, "track": "gis"}],
            "skim": [{"uid": "doi:10.1/abc", "title": "New title", "code_url": "https://example.org"}],
        })
        vault.save(self.daily / "2026-07-01.json", {
            "skim": [{"uid": "other", "arxiv_id": "2611.00001", "doi": "10.1/ABC", "title": "New title"}],
        })
        vault.save(self.uploads / "sample.json", {
            "status": "done", "submitted_at": "2026-07-01T19:00:00Z",
            "paper": {"uid": "upload:new-title", "title": "New Title!"},
            "input": "private-value",
        })
        vault.save(self.uploads / "failed.json", {"status": "error", "paper": {"title": "error"}})
        item, = papers()
        self.assertEqual(item["trackName"], "空间数据")
        self.assertEqual(item["code_url"], "https://example.org")
        self.assertEqual(item["uid"], "arxiv:2611.00001")
        self.assertEqual(item["digest"], digest)
        self.assertEqual(item["date"], "2026-07-02")
        self.assertEqual(item["kind"], "upload")
        self.assertNotIn("input", item)

    def test_historical_digest_keeps_latest_category(self):
        paper = {"title": "A shared title", "score": 8, "digest": {"tldr": "精读"}}
        vault.save(self.daily / "2026-06-29.json", {"deep": [paper]})
        vault.save(self.daily / "2026-06-30.json", {"skim": [{"title": paper["title"], "score": 6}]})
        result, = papers()
        self.assertEqual(result["kind"], "skim")
        self.assertEqual(result["score"], 6)
        self.assertEqual(result["digestDate"], "2026-06-29")
        self.assertEqual(result["digest"]["tldr"], "精读")

    def test_conflicted_ciphertexts_and_broken_files(self):
        path = self.daily / "2026-12-24.json"
        a, b = ({"deep": [{"title": title}]} for title in ("第一篇", "第二篇"))
        vault.save(path, a)
        left = path.read_text(encoding="utf-8")
        vault.save(path, b)
        right = path.read_text(encoding="utf-8")
        path.write_text(f"<<<<<<< HEAD\n{left}\n=======\n{right}\n>>>>>>> rev\n", encoding="utf-8")
        before = path.read_bytes()
        (self.daily / "corrupt.json").write_text("invalid", encoding="utf-8")
        with patch("scholar.wechat_library.log") as log:
            self.assertEqual({p["title"] for p in papers()}, {"第一篇", "第二篇"})
            log.assert_called_once()
        self.assertEqual(path.read_bytes(), before)

    def test_plaintext_and_missing_metadata_are_read_only(self):
        for n, title in enumerate(("文章1", "文章2"), start=1):
            record = {"status": "done", "finished_at": f"2026-04-0{n}",
                      "paper": {"uid": "upload:-", "title": title}}
            (self.uploads / f"{n}.json").write_text(json.dumps(record), encoding="utf-8")
        first, second = papers()
        self.assertEqual(first["title"], "文章2")
        self.assertNotEqual(first["uid"], second["uid"])
        path = self.daily / "2026-04-01.json"
        path.write_text('{"v":1,"ct":"..."}', encoding="utf-8")
        with self.assertRaises(ValueError):
            papers()
        self.assertFalse(vault.META.exists())

    def test_article_headers_and_legacy_metadata(self):
        article = self.root / "article.md"
        body = "![封面](cover.png)\n\n**内容导读**\n\n正文\n\n**论文链接**\n\nhttps://example.org\n"
        article.write_text("**标题**\n\n新标题\n\n**摘要**\n\n新摘要\n\n" + body, encoding="utf-8-sig")
        (self.root / "meta.md").write_text("**建议公众号发布标题**\n\n旧标题\n\n**建议分享摘要**\n\n旧摘要\n\n备注",
                                            encoding="utf-8")
        (self.root / "cover.png").touch()
        (self.root / "figures").mkdir()
        figure = self.root / "figures" / "fig1.jpeg"
        figure.touch()
        (self.root / "figures" / "internal.txt").touch()
        (self.root / "figures" / "other.svg").touch()
        item, = articles(self.project)
        self.assertEqual((item["title"], item["summary"], item["body"]), ("新标题", "新摘要", body))
        self.assertEqual(item["assets"], ["cover.png", "figures/fig1.jpeg"])
        self.assertEqual(item["cover"], "cover.png")
        self.assertEqual(item["notes"], "备注")
        self.assertEqual(item["sourceUrl"], "https://example.org")
        self.assertEqual(image_path(self.project, "论文A", "figures/fig1.jpeg"), figure)
        article.write_text(body, encoding="utf-8")
        legacy, = articles(self.project)
        self.assertEqual((legacy["title"], legacy["summary"], legacy["body"]), ("旧标题", "旧摘要", body))
        article.write_text("**摘要**\n\n\n\n" + body, encoding="utf-8")
        self.assertEqual(articles(self.project)[0]["body"], body)

    def test_no_traversal_or_linked_files(self):
        (self.root / "article.md").touch()
        (self.root / "figures").mkdir()
        outside = self.project / "secret.png"
        outside.touch()
        for name in ("../../secret.png", "article.md",
                     "figures/../../../secret.png", r"figures\..\cover.png",
                     "figures/pic.png:alternate.png", "file:///secret.png", str(outside)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                image_path(self.project, "论文A", name)
        with self.assertRaises(ValueError):
            image_path(self.project, "../论文A", "cover.png")
        self.assertEqual(articles(self.project)[0]["assets"], [])

    def test_no_linked_directory_or_file(self):
        (self.root / "article.md").touch()
        figures = self.root / "figures"
        figures.mkdir()
        image = figures / "secret.png"
        image.touch()
        # Windows 非管理员环境通常禁止建立链接，直接模拟操作系统的三种 lstat 返回值。
        original = Path.lstat
        for link, info in (
            (figures, SimpleNamespace(st_mode=stat.S_IFLNK)),
            (figures, SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)),
            (image, SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2)),
        ):
            with self.subTest(info=info), patch.object(Path, "lstat", lambda p: info if p == link else original(p)):
                with self.assertRaises(ValueError):
                    image_path(self.project, "论文A", "figures/secret.png")
                self.assertEqual(articles(self.project)[0]["assets"], [])
