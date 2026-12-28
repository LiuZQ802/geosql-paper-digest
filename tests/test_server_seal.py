"""Exercise both sides of the publisher/server handoff using only temporary test keys."""
import base64
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization

from scholar import server_seal as seal, studio, studio_bundle, studio_publish, vault
from scholar.team_feed import TeamFeed


class SealTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "private"
        self.priv = self.home / seal.PRIVATE_FILE
        self.pub = self.root / "server.pub"
        self.out = self.root / "feeds" / "geobrief-v1.json"
        data = self.root / "data"
        papers = [{"uid": "example", "title": "Example study", "date": "2026-05-05", "kind": "deep"}]
        for mock in (patch.dict(os.environ, STUDIO_SERVER_KEY="legacy-test", STUDIO_ACCESS_KEY="prior-test"),
                     patch.multiple(vault, DATA=data, META=data / "vault.json", _key=None),
                     patch.object(studio_publish.wechat_library, "papers", return_value=papers),
                     patch("requests.sessions.Session.request", side_effect=AssertionError("no network"))):
            mock.start()
            self.addCleanup(mock.stop)

    def test_provision_prints_only_public_pem_and_never_replaces_private(self):
        result = io.StringIO()
        with redirect_stdout(result):
            seal.main(["provision", "--home", str(self.home)])
        public = result.getvalue().encode("ascii")
        self.assertTrue(public.startswith(b"-----BEGIN PUBLIC KEY-----"))
        self.assertTrue(public.endswith(b"-----END PUBLIC KEY-----\n"))
        self.assertNotIn(b"PRIVATE", public)
        self.assertEqual(serialization.load_pem_public_key(public).key_size, 3072)
        original = self.priv.stat().st_mtime_ns
        self.assertTrue(public == seal.provision(self.home))
        self.assertEqual(self.priv.stat().st_mtime_ns, original)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.priv.stat().st_mode), 0o600)
        self.priv.write_bytes(b"unrecognized")
        with self.assertRaises(ValueError):
            seal.provision(self.home)
        self.assertEqual(self.priv.read_bytes(), b"unrecognized")

    def test_cli_round_trip_uses_new_password_for_each_feed(self):
        self.pub.write_bytes(seal.provision(self.home))
        result = io.StringIO()
        with patch.object(studio_bundle, "embed_previews") as preview, redirect_stdout(result):
            seal.main(["publish", "--public-key", str(self.pub), "--out", str(self.out), "--offline"])
            preview.assert_not_called()
            first = self.out.read_bytes()
            self.assertEqual(seal.publish(self.pub, self.out), 1)
            preview.assert_called_once()
        second = self.out.read_bytes()
        self.assertTrue(first != second)
        self.assertEqual(len(base64.b64decode(json.loads(first)["wrapped"], validate=True)), 384)
        self.assertNotIn(b"Example study", first)
        self.assertNotIn(b"PRIVATE KEY", first)
        self.assertEqual(os.environ["STUDIO_ACCESS_KEY"], "prior-test")
        password = seal.unwrap(self.home, first)
        self.assertFalse(password == seal.unwrap(self.home, second))
        self.assertFalse(password in result.getvalue() or password.encode() in first)
        (self.home / "feed.json").write_bytes(second)
        with patch.object(studio, "download_catalog") as download:
            papers, _, notice = TeamFeed(self.home).get()
            download.assert_not_called()
        self.assertFalse(notice)
        self.assertEqual(papers["example"]["title"], "Example study")

    def test_wrong_key_or_missing_wrap_cannot_replace_cached_feed(self):
        self.pub.write_bytes(seal.provision(self.home))
        seal.publish(self.pub, self.out, offline=True)
        valid = self.out.read_bytes()
        other = self.root / "another-server"
        seal.provision(other)
        with self.assertRaises(ValueError):
            seal.unwrap(other, valid)
        stripped = json.loads(valid)
        stripped.pop("wrapped")
        with patch.dict(os.environ, STUDIO_SERVER_KEY=seal.unwrap(self.home, valid)):
            with patch.object(studio, "download_catalog", return_value=json.dumps(stripped).encode()):
                feed = TeamFeed(self.home)
                self.assertFalse(feed.get()[0])
                self.assertFalse((self.home / "feed.json").exists())
            with patch.object(studio, "download_catalog", return_value=valid):
                self.assertIn("example", feed.get(refresh=True)[0])

    def test_failed_build_restores_environment_and_original_output(self):
        self.pub.write_bytes(seal.provision(self.home))
        self.out.parent.mkdir()
        self.out.write_bytes(b"previous")
        os.environ.pop("STUDIO_ACCESS_KEY")
        error = io.StringIO()
        with patch.object(studio_publish, "publish", side_effect=ValueError("internal-test-message")):
            with redirect_stderr(error), self.assertRaises(SystemExit):
                seal.main(["publish", "--public-key", str(self.pub), "--out", str(self.out), "--offline"])
        self.assertNotIn("internal-test-message", error.getvalue())
        self.assertNotIn("STUDIO_ACCESS_KEY", os.environ)
        self.assertEqual(self.out.read_bytes(), b"previous")
