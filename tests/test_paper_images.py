import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import fitz

from scholar.studio import Workspace
from scholar.paper_images import download, Pictures


class PictureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.home = self.project / 'drafts'
        self.space = Workspace(self.project, self.home)
        self.store = self.space.pictures
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 260, 110), False)
        pix.set_rect(pix.irect, (20, 33, 100))
        self.png = pix.tobytes("png")
        self.paper = {"uid": "a", "url": "https://doi.org/10.4242/Example",
                      "title": "Sample", "abstract_zh": "测试摘要", "pdf_url": "https://arxiv.org/pdf/2401.00001",
                      "figures": [{"url": "https://arxiv.org/html/2401.00001/x.png", "caption": "Fig. 2: Original",
                                   "note": "原文方法示意图"}]}
        self.space.papers = {"a": self.paper, "b": {"uid": "b", "title": "Another"}}
        self.store.catalog(self.space.papers.values(), [])
        self.key = self.paper["pictures"][0]["key"]

    @patch('scholar.paper_images.requests.get')
    def test_no_arbitrary_requests_or_redirects(self, get):
        with self.assertRaises(ValueError):
            self.store.load("https://arxiv.org/html/file.png")
        for u in ["https://arxiv.org.other.test/test", "http://arxiv.org/test",
                  "https://arxiv.org@localhost/test", "https://127.0.0.1/test"]:
            with self.assertRaises(ValueError):
                download(u, False)
        get.assert_not_called()
        response = get.return_value.__enter__.return_value
        response.is_redirect = True
        response.headers = {"Location": "https://other.test/test"}
        with self.assertRaises(ValueError):
            download("https://arxiv.org/html/2401.00001/x.png", False)
        self.assertEqual(get.call_count, 1)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    @patch("scholar.paper_images.download")
    def test_preview_persists_and_import_is_bound_to_source(self, fetch):
        fetch.return_value = self.png
        picture = self.space.action("picture", {"key": self.key})
        self.assertEqual(picture['label'], '原文配图')
        new = Pictures(self.home, self.project)
        new.catalog(self.space.papers.values(), [])
        self.assertEqual(new.load(self.key)[0], self.png)
        fetch.assert_called_once()
        with self.assertRaises(ValueError):
            self.space.action("create", {"template": "brief", "papers": ["b"], "picture": self.key})
        result = self.space.action("create", {"template": "brief", "papers": ["a"], "picture": self.key})
        d = result["draft"]
        self.assertIn("**图1** 原文方法示意图", d["body"])
        self.assertIn("Fig. 2: Original", d["notes"])
        self.assertIn("<img", result["html"])
        again = self.space.action("add-picture", {**d, "key": self.key})
        self.assertEqual(again["draft"]["assets"], d["assets"])
        with zipfile.ZipFile(io.BytesIO(self.space.action("export", again["draft"]))) as z:
            self.assertEqual(z.read(d["assets"][0]), self.png)
            self.assertNotIn(b"/pictures/", z.read("preview.html"))
        with patch("scholar.studio.writer.generate", return_value={"body": "导读\n\n## 1 方法"}) as model:
            suggestion = self.space.action("generate", {**again["draft"], "confirm": True})
            self.assertIn(d["assets"][0], suggestion["body"])
            model.assert_called_once()

    def test_exact_doi_match_uses_local_figure(self):
        folder = self.project / 'output' / 'example'
        (folder / 'figures').mkdir(parents=True)
        (folder / 'article.md').write_text("article")
        (folder / 'figures' / 'fig1.png').write_bytes(self.png)
        article = {"folder": 'example', "sourceUrl": "https://doi.org/10.4242/EXAMPLE",
                   "body": "![封面](cover.png)\n\n![图1 项目](figures/fig1.png)", "cover": "cover.png",
                   "assets": ["cover.png", "figures/fig1.png"]}
        self.store.catalog([self.paper], [article])
        first = self.paper["pictures"][0]
        self.assertEqual(first["kind"], "local")
        self.assertEqual(self.store.load(first["key"]), (self.png, "文库配图"))

    @patch('scholar.paper_images.download')
    def test_invalid_response_and_pdf_fallback(self, fetch):
        fetch.return_value = b'<!DOCTYPE html>'
        with self.assertRaises(ValueError):
            self.store.load(self.key)
        self.assertFalse((self.store.folder / self.key).exists())
        with fitz.open() as source:
            source.new_page().insert_text((80, 100), "An example document")
            fetch.return_value = source.tobytes()
        key = self.paper["pictures"][-1]["key"]
        data, label = self.store.load(key)
        self.assertEqual(label, "论文首页")
        self.assertTrue(data.startswith(b"\x89PNG"))
