"""Offline account-server feed checks. No live feed, login or external image request."""
import base64
import hashlib
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import fitz
import requests

from scholar import studio, studio_publish, team_feed, vault
from scholar.paper_images import Pictures
from scholar.team_feed import TeamFeed


SERVER_KEY = "test-only-server-password-57"
FIGURE = "https://arxiv.org/html/2607.10000/figure.png"
PDF = "https://arxiv.org/pdf/2607.10000"


def payload(day="2026-07-01"):
    return studio_publish.catalog([{"uid": "a", "kind": "deep", "date": day, "title": "Paper",
                                    "figures": [{"url": FIGURE}], "pdf_url": PDF}])


def encrypt(data):
    salt = os.urandom(16)
    key = vault._derive(SERVER_KEY, salt, vault.ITERATIONS)
    return json.dumps({"kdf": "PBKDF2-SHA256", "iterations": vault.ITERATIONS,
                       "salt": vault._b64(salt), **vault._encrypt(key, data)}).encode()


class FeedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.file = self.home / "feed.json"
        self.download = Mock(side_effect=requests.ConnectionError(SERVER_KEY))
        for mock in (
            patch.dict(os.environ, STUDIO_SERVER_KEY=SERVER_KEY, STUDIO_ACCESS_KEY="unrelated"),
            patch("requests.sessions.Session.request", side_effect=AssertionError("no network")),
            patch.object(studio, "download_catalog", self.download),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 80), False)
        pix.set_rect(pix.irect, (10, 40, 210))
        self.png = pix.tobytes("png")
        self.src = "data:image/png;base64," + base64.b64encode(self.png).decode("ascii")

    def test_shared_loader_single_flight_ttl_and_manual_cooldown(self):
        paper = {"uid": "local", "title": "Title", "figures": [{"url": FIGURE}]}
        loader = Mock(return_value=[paper])
        feed = TeamFeed(self.home, catalog_loader=loader)
        with patch.object(team_feed.time, "monotonic", return_value=10) as clock:
            with ThreadPoolExecutor(max_workers=8) as pool:
                all_results = list(pool.map(lambda _: feed.get(), range(15)))
            self.assertEqual(loader.call_count, 1)
            papers, pictures, notice = all_results[0]
            self.assertEqual(notice, "")
            self.assertNotIn("pictures", paper)
            self.assertIsInstance(pictures, Pictures)
            self.assertTrue(all(p is papers and images is pictures for p, images, _ in all_results))
            clock.return_value += 299
            feed.get()
            self.assertEqual(loader.call_count, 1)
            clock.return_value += 1
            feed.get()
            self.assertEqual(loader.call_count, 2)
            feed.get(refresh=True)
            feed.get(refresh=True)
            self.assertEqual(loader.call_count, 3)
            clock.return_value += team_feed.COOLDOWN
            feed.get(refresh=True)
            self.assertEqual(loader.call_count, 4)
        self.download.assert_not_called()
        self.assertFalse(self.file.exists())

    def test_preseed_is_immediate_and_validated_preview_works_offline(self):
        data = payload()
        image = data["papers"][0]["pictures"][0]
        image["src"] = self.src
        self.file.write_bytes(encrypt(data))
        feed = TeamFeed(self.home)
        papers, pictures, notice = feed.get()
        self.download.assert_not_called()
        self.assertEqual(notice, "")
        self.assertNotIn("data:image", str(papers))
        self.assertEqual(pictures.load(image["key"]), (self.png, "原文配图"))
        self.assertIn("缓存", feed.get(refresh=True)[2])
        self.assertEqual(self.download.call_args.args, (team_feed.FEED_URL,))
        self.assertNotIn(SERVER_KEY, str(feed.get()))

    def test_pdf_embedded_as_image_keeps_internal_pdf_source(self):
        data = payload()
        key = hashlib.sha256(f"a\npdf\n\n{PDF}\n".encode()).hexdigest()
        data["papers"][0]["pictures"].insert(0, {
            "key": key, "kind": "image", "url": "", "label": "原文图 · 第 2 页", "src": self.src})
        self.file.write_bytes(encrypt(data))
        papers, pictures, _ = TeamFeed(self.home).get()
        thumb = papers["a"]["pictures"][0]
        self.assertEqual(thumb["key"], key)
        self.assertEqual(thumb["kind"], "image")
        self.assertEqual(pictures.sources[key][1]["kind"], "pdf")
        self.assertEqual(pictures.load(key), (self.png, "原文图 · 第 2 页"))

    def test_untrusted_thumbnail_metadata_cannot_write_arbitrary_sources(self):
        data = payload()
        pic = data["papers"][0]["pictures"][0]
        for wrong in ({"key": "f" * 64, "src": self.src}, {"key": "../bad", "src": self.src},
                      {"url": "https://invalid.example/figure.png", "src": self.src},
                      {"src": self.src.replace("/png", "/jpeg")}, {"src": "data:image/png;base64,error"}):
            record = {"papers": [{**data["papers"][0], "pictures": [{**pic, **wrong}]}]}
            self.file.write_bytes(encrypt(record))
            papers, pictures, _ = TeamFeed(self.home).get()
            self.assertIn("a", papers)
            self.assertFalse(list(pictures.folder.glob("*")))
            self.assertFalse((self.home / "bad").exists())

    def test_expired_feed_serves_verified_cache_during_single_download(self):
        feed = TeamFeed(self.home, background=True)
        self.file.write_bytes(encrypt(payload()))
        feed.get()
        feed._expires = 0
        ready, finish = threading.Event(), threading.Event()
        fresh = encrypt(payload("2026-07-02"))

        def download(url):
            ready.set()
            finish.wait(5)
            return fresh

        self.download.side_effect = download
        try:
            self.assertEqual(feed.get()[0]["a"]["date"], "2026-07-01")
            self.assertTrue(ready.wait(2))
            worker = feed._worker
            self.assertEqual(feed.get()[0]["a"]["date"], "2026-07-01")
            self.download.assert_called_once()
        finally:
            finish.set()
        worker.join(5)
        self.assertEqual(feed.get()[0]["a"]["date"], "2026-07-02")

    def test_only_verified_and_nonregressing_ciphertext_is_saved(self):
        original = encrypt(payload())
        stale = encrypt(payload("2026-06-25"))
        fresh = encrypt(payload("2026-07-02"))
        self.download.side_effect = [original, stale, b"{}", fresh]
        feed = TeamFeed(self.home)
        with patch.object(team_feed.time, "monotonic", return_value=0) as clock:
            self.assertEqual(feed.get()[2], "")
            self.assertEqual(self.file.read_bytes(), original)
            for _ in range(2):
                clock.return_value += 301
                papers, _, notice = feed.get()
                self.assertTrue(notice)
                self.assertEqual(self.file.read_bytes(), original)
                self.assertEqual(papers["a"]["date"], "2026-07-01")
            clock.return_value += 301
            self.assertEqual(feed.get()[0]["a"]["date"], "2026-07-02")
            self.assertEqual(self.file.read_bytes(), fresh)

    def test_newer_cache_installed_during_download_wins(self):
        stale = encrypt(payload())
        latest = encrypt(payload("2026-08-01"))

        def late_result(url):
            self.file.write_bytes(latest)
            return stale

        self.download.side_effect = late_result
        papers, _, notice = TeamFeed(self.home).get()
        self.assertIn("较旧", notice)
        self.assertEqual(papers["a"]["date"], "2026-08-01")
        self.assertEqual(self.file.read_bytes(), latest)

    def test_unavailable_or_rotated_key_does_not_return_secrets_or_stale_records(self):
        feed = TeamFeed(self.home)
        papers, images, notice = feed.get()
        self.assertFalse(papers)
        self.assertIsInstance(images, Pictures)
        self.assertTrue(notice)
        self.assertNotIn(SERVER_KEY, notice)
        self.file.write_bytes(encrypt(payload()))
        self.assertTrue(feed.get(refresh=True)[0])
        with patch.dict(os.environ, STUDIO_SERVER_KEY="different"):
            self.assertFalse(feed.get()[0])
        with patch.dict(os.environ, STUDIO_SERVER_KEY=""):
            self.assertFalse(feed.get()[0])
