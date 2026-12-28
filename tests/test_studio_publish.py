import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scholar import studio_publish as studio, vault


TEAM = "test-only-Team-Access-58!"
PERSONAL = "test-only-Private-Access-29!"
ARXIV = "https://arxiv.org/html/2506.12345v1/figure_2.png"
SPRINGER = "https://media.springernature.com/lw685/art%3A10.1038%2Fs123/MediaObjects/Fig1_HTML.png"


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "studio" / "catalog.json"
        data = self.root / "data"
        for mock in (
            patch.dict(os.environ, {"SITE_PASSWORD": PERSONAL, "STUDIO_ACCESS_KEY": TEAM}),
            patch.multiple(vault, DATA=data, META=data / "vault.json", _key=None),
            patch("requests.sessions.Session.request", side_effect=AssertionError("no network")),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_encrypted_cli_round_trip_excludes_uploads_and_uses_own_key(self):
        duplicate = {"title": "Merged private item", "doi": "10.1234/upload"}
        vault.save(vault.DATA / "daily" / "2026-09-02.json", {
            "deep": [{"uid": "arxiv:2506.12345", "title": "公开论文", "figures": [{"url": ARXIV}]},
                     duplicate], "skim": []})
        for i, paper in enumerate([duplicate, {"title": "Only uploaded"}]):
            vault.save(vault.DATA / "uploads" / f"{i}.json", {
                "status": "done", "submitted_at": "2026-09-03", "paper": paper})
        before = {p: p.read_bytes() for p in vault.DATA.rglob("*.json")}
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(buf):
            studio.main(["--out", str(self.out)])
        envelope = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(set(envelope), {"v", "kdf", "iterations", "salt", "iv", "ct"})
        self.assertEqual(envelope["kdf"], "PBKDF2-SHA256")
        self.assertEqual(envelope["iterations"], vault.ITERATIONS)
        self.assertEqual(envelope["v"], 1)
        self.assertEqual(len(vault._unb64(envelope["iv"])), 12)
        salt = vault._unb64(envelope["salt"])
        self.assertEqual(len(salt), 16)
        public = vault._decrypt(vault._derive(TEAM, salt, envelope["iterations"]), envelope)
        paper, = public["papers"]
        self.assertEqual(paper["title"], "公开论文")
        self.assertEqual(paper["pictures"][0]["url"], ARXIV)
        for term in (TEAM, PERSONAL, ARXIV, "公开论文"):
            self.assertNotIn(term, buf.getvalue() + self.out.read_text(encoding="utf-8"))
        self.assertEqual(studio.publish(self.out), 1)
        second = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertNotEqual(second["salt"], envelope["salt"])
        self.assertNotEqual(second["iv"], envelope["iv"])
        self.assertEqual(before, {p: p.read_bytes() for p in vault.DATA.rglob("*.json")})

    def test_whitelist_including_nested_fields(self):
        record = {
            "uid": "doi:10.1234/abc", "kind": "deep", "title_zh": "论文",
            "abstract": "Summary", "score": 7.2, "authors": ["X", {"notes": "PRIVATE"}],
            "sources": ["arXiv"], "one_liner": "PRIVATE", "verdict": "PRIVATE",
            "quality_reason": "PRIVATE", "scores": {"reason": "PRIVATE"},
            "url": "https://doi.org/10.1234/abc?key=PRIVATE",
            "code_url": "file:///D:/PRIVATE", "pdf_url": "https://PRIVATE@arxiv.org/pdf/test",
            "fullText": "PRIVATE", "notes": "PRIVATE", "folder": "PRIVATE",
            "pictures": [{"kind": "local", "url": "PRIVATE"}],
            "digest": {"tldr": "概览", "problem": "问题", "method": ["分析", {"nested": "PRIVATE"}],
                       "evidence": ["有效证据"], "value": "研究价值", "tags": ["研究"],
                       "limitations": ["有局限", "对你们的PRIVATE"], "inspiration": ["PRIVATE"],
                       "verdict_reason": "PRIVATE", "verdict": "PRIVATE", "notes": "PRIVATE"},
            "figures": [{"url": ARXIV, "caption": "Fig. 2", "note": "你们的PRIVATE", "path": "PRIVATE"}],
        }
        result = studio.catalog([record, {**record, "kind": "upload"},
                                 {**record, "uid": "upload:xyz"}, {**record, "sources": ["上传 PDF"]}])
        self.assertNotIn("PRIVATE", json.dumps(result))
        paper, = result["papers"]
        self.assertEqual(paper["authors"], ["X"])
        self.assertEqual(paper["score"], 7.2)
        self.assertEqual(paper["digest"]["limitations"], ["有局限"])
        self.assertEqual(paper["digest"]["method"], ["分析"])
        self.assertEqual(paper["digest"]["tags"], ["研究"])
        self.assertEqual(paper["url"], "https://doi.org/10.1234/abc")
        self.assertEqual(result["articles"], [])
        self.assertEqual(result["drafts"], [])
        self.assertFalse(result["settings"]["wechat"])

    def test_pictures_are_stable_and_restricted(self):
        candidates = [{"url": ARXIV, "caption": "Fig. 2", "note": "方法概览"}]
        candidates += [{"url": value} for value in (
            "http://arxiv.org/html/1/2.png", "https://arxiv.org/html/1/2.html", "file:///tmp/picture.png",
            "https://arxiv.org/abs/1/2.jpg", "https://arxiv.org.evil.test/html/1/2.jpg",
            "https://arxiv.org@evil.test/html/1/2.jpg", "https://evil.test@arxiv.org/html/1/2.jpg",
            "https://arxiv.org/html/%2e%2e/other.png", "https://arxiv.org/html/1/elements/car.png",
            "https://media.springernature.com/user.png?auth=abc", "/img/local/cover.png",
        )]
        a = {"uid": "a", "kind": "deep", "figures": candidates}
        b = {"uid": "b", "kind": "deep", "figures": candidates}
        precomputed = {"a": [{"kind": "image", "url": SPRINGER, "key": "untrusted"},
                             {"kind": "local", "url": ARXIV}, {"url": SPRINGER}]}
        x, y = studio.catalog([a, b], pictures=precomputed)["papers"]
        springer, arxiv = x["pictures"]
        self.assertEqual(set(springer), {"key", "caption", "note", "url", "kind", "label"})
        self.assertEqual(springer["url"], SPRINGER)
        self.assertNotEqual(springer["key"], "untrusted")
        self.assertEqual(arxiv["note"], "方法概览")
        self.assertNotEqual(arxiv["key"], y["pictures"][0]["key"])
        self.assertEqual(arxiv["key"], studio.catalog([a])["papers"][0]["pictures"][0]["key"])

    def test_only_complete_qwen_post_is_allowlisted(self):
        post = {"model": "Qwen4-35B-A3B", "title": "题" * 64, "lead": "摘" * 120,
                "closing": "结" * 350}

        def digest(extra):
            paper = {"uid": "paper", "kind": "deep", "digest": {"post": {**post, **extra}}}
            return studio.catalog([paper])["papers"][0].get("digest", {})

        self.assertEqual(digest({"notes": "PRIVATE"}), {"post": post})
        for extra in ({"model": "other"}, {"title": []}, {"lead": "  "}, {"closing": None},
                      {"lead": "你们的个人研究"}, {"title": "题" * 65}, {"lead": "摘" * 121},
                      {"closing": "结" * 351}):
            self.assertNotIn("post", digest(extra))

    def test_invalid_keys_do_not_touch_previous_output_or_echo_keys(self):
        self.out.parent.mkdir()
        self.out.write_bytes(b"previous")
        for bad in ("", "short", "1234567890123456 ", "a" * 32, PERSONAL):
            with self.subTest(length=len(bad)), patch.dict(os.environ, STUDIO_ACCESS_KEY=bad):
                buf = io.StringIO()
                with redirect_stderr(buf), self.assertRaises(SystemExit):
                    studio.main(["--out", str(self.out)])
                if bad:
                    self.assertNotIn(bad, buf.getvalue())
                self.assertNotIn(PERSONAL, buf.getvalue())
                self.assertEqual(self.out.read_bytes(), b"previous")
        with self.assertRaises(ValueError):
            studio.publish(vault.DATA / "index.json")
        with self.assertRaises(ValueError):
            studio.publish(self.out)
        self.assertEqual(self.out.read_bytes(), b"previous")


if __name__ == "__main__":
    unittest.main()
