import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz

from scholar import studio_bundle as bundle, studio_publish, vault


TEAM = "test-only-Team-Access-58!"
ARXIV = "https://arxiv.org/html/2506.12345v1/figure_2.png"
PDF = "https://arxiv.org/pdf/2506.12345"


class BundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.out = root / "web" / "studio"
        assets = root / "studio"
        assets.mkdir()
        for name in bundle.FILES:
            (assets / name).write_text('<meta content="__SESSION__">' if name == "index.html" else name,
                                       encoding="utf-8")
        (assets / ".env.local").write_text("PRIVATE")
        (assets / "unexpected.js").write_text("PRIVATE")
        data = root / "web" / "data"
        self.paper = {"kind": "deep", "uid": "a", "title": "论文", "figures": [{"url": ARXIV}],
                      "pdf_url": PDF, "notes": "PRIVATE"}
        self.papers = [self.paper]
        for mock in (
            patch.dict(os.environ, {"SITE_PASSWORD": "test-source", "STUDIO_ACCESS_KEY": TEAM}),
            patch.object(bundle, "STATIC", assets),
            patch.multiple(vault, DATA=data, META=data / "vault.json", _key=None),
            patch.object(studio_publish.wechat_library, "papers", return_value=self.papers),
            patch("requests.sessions.Session.request", side_effect=AssertionError("no network")),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 160, 100), False)
        pix.set_rect(pix.irect, (21, 40, 75))
        self.png = pix.tobytes("png")

    def load_papers(self):
        envelope = json.loads((self.out / "catalog.json").read_text(encoding="utf-8"))
        key = vault._derive(TEAM, vault._unb64(envelope["salt"]), envelope["iterations"])
        data = vault._decrypt(key, envelope)
        self.assertNotIn("PRIVATE", json.dumps(data))
        return data["papers"]

    @patch("scholar.paper_images.download")
    def test_offline_bundle_contains_only_public_assets_and_ciphertext(self, fetch):
        self.paper["figures"][0]["src"] = "data:image/png;base64,PRIVATE"
        bundle.main(["--offline", "--out", str(self.out)])
        self.assertEqual({p.name for p in self.out.iterdir()}, {*bundle.FILES, "catalog.json"})
        self.assertEqual((self.out / "index.html").read_text(), '<meta content="pages">')
        self.assertNotIn(ARXIV, (self.out / "catalog.json").read_text())
        item, = self.load_papers()
        self.assertEqual(item["pictures"][0]["url"], ARXIV)
        self.assertNotIn("src", item["pictures"][0])
        fetch.assert_not_called()

    @patch("scholar.paper_images.download")
    def test_embed_first_working_image_and_retain_public_links(self, fetch):
        self.paper["figures"].insert(0, {"url": "https://arxiv.org/html/1/bad.jpg"})
        fetch.side_effect = lambda url, pdf: self.png if url == ARXIV else b"<html>Error</html>"
        bundle.build(self.out)
        item, = self.load_papers()
        first, second = item["pictures"]
        self.assertEqual(first["url"], ARXIV)
        self.assertEqual(second["url"], "https://arxiv.org/html/1/bad.jpg")
        self.assertNotIn("src", second)
        self.assertTrue(first["src"].startswith("data:image/png;base64,"))
        raw = base64.b64decode(first["src"].split(",")[1], validate=True)
        self.assertTrue(raw.startswith(b"\x89PNG"))
        self.assertEqual(fetch.call_count, 2)

    @patch("scholar.paper_images.download")
    def test_additional_paper_figures_use_remaining_budget(self, fetch):
        self.paper["figures"].append({"url": "https://arxiv.org/html/1/results.png"})
        fetch.return_value = self.png
        bundle.build(self.out)
        paper, = self.load_papers()
        self.assertEqual(sum("src" in p for p in paper["pictures"]), 2)
        self.assertEqual(fetch.call_count, 2)

    @patch("scholar.paper_images.download")
    def test_public_pdf_fallback_without_local_or_untrusted_sources(self, fetch):
        self.papers.extend([
            {"kind": "deep", "uid": "b", "figures": [{"url": "https://untrusted.example/x.png"}],
             "pdf_url": "file:///private.pdf"},
            {**self.paper, "uid": "c", "kind": "upload"},
        ])
        with fitz.open() as doc:
            doc.new_page().insert_text((40, 60), "Test journal")
            pdf_data = doc.tobytes()
        fetch.side_effect = lambda url, pdf: pdf_data if pdf else b"invalid"
        bundle.build(self.out)
        paper, other = self.load_papers()
        self.assertEqual(other["pictures"], [])
        preview, original = paper["pictures"]
        self.assertEqual(original["url"], ARXIV)
        self.assertEqual(preview["label"], "论文首页")
        self.assertTrue(preview["src"].startswith("data:image/"))
        self.assertNotIn("%PDF", preview["src"])
        self.assertEqual(preview["url"], "")
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [ARXIV, PDF])

    @patch("scholar.paper_images.download")
    def test_recent_limit_window_and_budget(self, fetch):
        self.papers[:] = [{**self.paper, "uid": str(i), "date": f"2026-01-{i:02d}"} for i in range(1, 32)]
        fetch.return_value = self.png
        bundle.build(self.out)
        papers = self.load_papers()
        self.assertEqual(fetch.call_count, 30)
        self.assertNotIn("src", papers[0]["pictures"][0])
        self.assertEqual(sum("src" in p["pictures"][0] for p in papers), 30)
        self.assertLessEqual(sum(len(p["pictures"][0].get("src", "")) for p in papers), bundle.IMAGE_BUDGET)
        fetch.reset_mock()
        with patch.object(bundle, "START_WINDOW_SECONDS", 0):
            bundle.build(self.out)
        fetch.assert_not_called()
        self.assertTrue(all("src" not in p["pictures"][0] for p in self.load_papers()))

    def test_existing_catalog_preserved_when_source_or_access_key_missing(self):
        self.out.mkdir(parents=True)
        previous = self.out / "catalog.json"
        previous.write_bytes(b"previous")
        with patch.dict(os.environ, STUDIO_ACCESS_KEY=""), self.assertRaises(ValueError):
            bundle.build(self.out)
        (self.out / "unexpected.txt").write_bytes(b"keep")
        with self.assertRaises(ValueError):
            bundle.build(self.out)
        self.assertEqual(previous.read_bytes(), b"previous")
        self.assertEqual((self.out / "unexpected.txt").read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
