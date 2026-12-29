"""Offline integration tests for the account-based studio. No listening socket required."""
import tempfile
import threading
import time
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import fitz

from scholar import studio

ORIGIN = "http://127.0.0.1:8777"
HEADERS = {"Origin": ORIGIN, "X-Studio": "accounts"}
INITIAL = "Test-only-first!42"
CHANGED = "Test-only-changed!73"
RESET = "Test-only-reset!58"
USER_KEYS = {"id", "username", "role", "active", "createdAt", "lastLogin", "mustChange"}
PAPER = {
    "uid": "paper-1", "kind": "deep", "date": "2026-05-07", "title": "Sample paper",
    "title_zh": "空间分析", "url": "https://arxiv.org/abs/2605.12345",
    "figures": [{"url": "https://arxiv.org/html/2605.12345/x.png", "caption": "图 1 研究方法"}],
    "digest": {"tldr": "导读", "evidence": ["实验结果"], "inspiration": "个人研究方向"},
}
BRIEF = {"template": "brief", "papers": [PAPER["uid"]]}


def load_catalog():
    # TeamFeed's injected loader receives already projected local records, like team_papers().
    records = studio.studio_publish.catalog([PAPER])["papers"]
    for paper in records:
        paper["figures"] = paper.pop("pictures")
    return records


@unittest.skipUnless(find_spec("flask"), "Flask is only required for the team server")
class TeamServerTest(unittest.TestCase):
    def setUp(self):
        from scholar.team_server import create_app

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        net = patch("requests.sessions.Session.request", side_effect=AssertionError("no network"))
        request = net.start()
        self.addCleanup(net.stop)
        self.addCleanup(request.assert_not_called)
        for obj, attr in ((studio.writer, "available"), (studio.writer, "personal_available"),
                          (studio.codex, "available"), (studio.wechat, "configured")):
            mock = patch.object(obj, attr, return_value=True)
            mock.start()
            self.addCleanup(mock.stop)
        self.app = create_app(self.home, origin=ORIGIN, catalog_loader=load_catalog)
        self.app.testing = True
        self.app.extensions["accounts"].bootstrap("admin", INITIAL)
        self.admin = self.app.test_client()

    @staticmethod
    def post(client, action, data=None, headers=HEADERS):
        return client.post("/api/" + action, base_url=ORIGIN, headers=headers, json=data or {})

    def ok(self, client, action, **data):
        response = self.post(client, action, data)
        self.assertIn(response.status_code, (200, 201), action)
        self.assertTrue(response.is_json, action)
        self.assertNotIn("error", response.json)
        return response.json

    def denied(self, client, action, **data):
        response = self.post(client, action, data)
        self.assertIn(response.status_code, (400, 401, 403, 404, 409), action)
        self.assertTrue(response.is_json and response.json.get("error"), action)

    def activate(self, client, username, password=INITIAL):
        user = self.ok(client, "login", username=username, password=password)["user"]
        self.assertTrue(user["mustChange"])
        self.assertTrue(self.ok(client, "change-password", current=password, password=CHANGED)["ok"])
        self.assertIsNone(self.ok(client, "session")["user"])
        user = self.ok(client, "login", username=username, password=CHANGED)["user"]
        self.assertFalse(user["mustChange"])
        return user

    def member(self, username, role):
        created = self.ok(self.admin, "create-user", username=username, password=INITIAL, role=role)["user"]
        client = self.app.test_client()
        user = self.activate(client, username)
        self.assertEqual((user["id"], user["role"]), (created["id"], role))
        return client, user["id"]

    def test_official_news(self):
        import io
        import zipfile
        from scholar.frontier import SITES
        news = self.app.extensions["frontier"]
        samples = {
            "igarss": b"<table><tr><td>Abstract/Manuscript Submission Deadline</td><td>11 January 2099</td></tr></table>",
            "policy": b"<p>The final submission deadline is 11 January 2099.</p><p>Full Papers (4 pages)</p><p>Abstracts (400-600 words)</p>"
        }
        news.refresh(samples.__getitem__)
        self.denied(self.admin, "news")
        self.activate(self.admin, "admin")
        viewer, _ = self.member("viewer10", "viewer")
        row = self.ok(viewer, "news")["items"][0]
        self.assertTrue(row["verified"])
        data = dict(id=row["id"], version=row["version"])
        self.denied(viewer, "news-refresh")
        self.denied(viewer, "news-draft", **data)
        d = self.ok(self.admin, "news-draft", **data)["draft"]
        d.update(body="编辑过的正文", references="omit")
        saved = self.ok(self.admin, "save", **d)
        self.assertIn("信息来源", saved["html"])
        self.assertIn(SITES["policy"][1], saved["copy"])
        self.assertEqual(self.ok(self.admin, "news-draft", **data)["draft"]["body"], d["body"])
        export = self.post(self.admin, "export", saved["draft"])
        with zipfile.ZipFile(io.BytesIO(export.data)) as bundle:
            self.assertTrue(any(SITES["igarss"][1].encode() in bundle.read(n)
                                for n in bundle.namelist() if n.endswith(".md")))
        samples["policy"] = samples["policy"].replace(b"11 January", b"12 January")
        news.refresh(samples.__getitem__)
        self.assertEqual(news.listing()["items"][0]["blocked"], "官网日期冲突")
        self.denied(self.admin, "news-draft", **data)
        news.refresh({}.__getitem__)
        self.assertTrue(news.listing()["sources"]["igarss"]["error"])
        self.assertNotIn("article", news.listing()["items"][0])

    def picture(self, client, library, download):
        key = library["papers"][0]["pictures"][0]["key"]
        download.return_value = self.png(128)
        path = self.ok(client, "picture", key=key)["src"]
        self.assertEqual(path, "/pictures/" + key)
        self.assertEqual(client.get(path, base_url=ORIGIN).data, download.return_value)
        return key, path

    @staticmethod
    def png(value):
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 120), False)
        pix.clear_with(value)
        return pix.tobytes("png")

    @staticmethod
    def upload(client, draft, png):
        headers = {**HEADERS, "X-Draft": draft["id"], "X-Revision": str(draft["rev"])}
        return client.post("/api/image", data=png, headers=headers, base_url=ORIGIN, content_type="image/png")

    def test_public_origin_needs_tls_and_sets_private_cookie(self):
        from scholar.team_server import create_app

        with self.assertRaises(ValueError):
            create_app(self.home, origin="http://team.invalid", catalog_loader=lambda: [])
        origin = "https://team.invalid"
        app = create_app(self.home, origin=origin, catalog_loader=lambda: [])
        client = app.test_client()
        res = client.post("/api/login", json={"username": "admin", "password": INITIAL},
                          base_url=origin, headers={**HEADERS, "Origin": origin})
        self.assertEqual(res.status_code, 200)
        attrs = res.headers["Set-Cookie"].split("; ")[1:]
        for attr in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/"):
            self.assertIn(attr, attrs)
        self.assertIn("no-store", res.headers["Cache-Control"])
        self.assertEqual(client.get("/", base_url="https://other.invalid").status_code, 403)

    def test_initial_session_private_and_static_assets_revalidated(self):
        def get(path, **headers):
            return self.admin.get(path, base_url=ORIGIN, headers=headers)

        self.assertIn(b'name="initial-user" content="null"', get("/").data)
        self.activate(self.admin, "admin")
        index = get("/")
        self.assertIn(b'&quot;username&quot;: &quot;admin&quot;', index.data)
        self.assertIn("no-store", index.headers["Cache-Control"])
        self.assertNotIn(b"initial-user", get("/", **{"Sec-Fetch-Site": "cross-site"}).data)
        script = get("/accounts.js")
        self.assertEqual(get("/accounts.js", **{"If-None-Match": script.headers["ETag"]}).status_code, 304)
        self.assertIn("max-age=", get("/geosql.webp").headers["Cache-Control"])

    def test_origin_and_custom_header_required_even_on_login(self):
        login = {"username": "admin", "password": INITIAL}
        for headers in ({"Origin": ORIGIN}, {"X-Studio": "accounts"},
                        {**HEADERS, "Origin": "http://127.0.0.1:8778"}, {**HEADERS, "X-Studio": "wrong"}):
            with self.subTest(headers=headers):
                res = self.post(self.admin, "login", login, headers)
                self.assertEqual(res.status_code, 403)
                self.assertTrue(res.json["error"])
        self.assertIsNone(self.ok(self.admin, "session")["user"])
        self.activate(self.admin, "admin")
        res = self.post(self.admin, "logout", headers={**HEADERS, "Origin": "https://other.invalid"})
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.ok(self.admin, "session")["user"]["username"], "admin")

    def test_extended_session_requires_explicit_opt_in_and_personal_password(self):
        import time

        def login(password, remember):
            return self.post(self.admin, "login", {"username": "admin", "password": password,
                                                   "remember": remember}).headers["Set-Cookie"]

        self.assertIn("Max-Age=43200", login(INITIAL, True))
        self.ok(self.admin, "change-password", current=INITIAL, password=CHANGED)
        self.assertIn("Max-Age=43200", login(CHANGED, "false"))
        self.assertIn("Max-Age=2592000", login(CHANGED, True))
        now = time.time()
        with patch("scholar.accounts.time.time", return_value=now + 29 * 86400):
            self.assertIsNotNone(self.ok(self.admin, "session")["user"])
        with patch("scholar.accounts.time.time", return_value=now + 31 * 86400):
            self.assertIsNone(self.ok(self.admin, "session")["user"])

    def test_first_login_and_password_rotation_revoke_sessions(self):
        other = self.app.test_client()
        self.assertIsNone(self.ok(self.admin, "session")["user"])
        self.denied(self.admin, "list")
        self.denied(self.admin, "login", username="admin", password="incorrect-test-password")
        for client in (self.admin, other):
            user = self.ok(client, "login", username="admin", password=INITIAL)["user"]
            self.assertEqual(set(user), USER_KEYS)
            self.assertIs(type(user["id"]), int)
            self.assertTrue(user["mustChange"] and user["active"])
            self.assertEqual(user["role"], "admin")
            self.denied(client, "users")
            self.denied(client, "list")
        self.denied(other, "change-password", current=RESET, password=CHANGED)
        for invalid in ("ab" * 5 + "c", "ab" * 64 + "c"):
            self.denied(other, "change-password", current=INITIAL, password=invalid)
        self.assertTrue(self.ok(other, "change-password", current=INITIAL, password=CHANGED)["ok"])
        for client in (self.admin, other):
            self.assertIsNone(self.ok(client, "session")["user"])
            self.denied(client, "list")
        self.denied(other, "login", username="admin", password=INITIAL)
        # Retain a snapshot to check that logout invalidates the server-side session too.
        login = self.post(other, "login", {"username": "admin", "password": CHANGED})
        cookie = "; ".join(h.split(";", 1)[0] for h in login.headers.getlist("Set-Cookie"))
        snapshot = self.app.test_client(use_cookies=False)
        headers = {**HEADERS, "Cookie": cookie}
        self.assertIsNotNone(self.post(snapshot, "session", headers=headers).json["user"])
        self.assertTrue(self.ok(other, "logout")["ok"])
        self.assertIsNone(self.post(snapshot, "session", headers=headers).json["user"])
        self.assertIsNone(self.ok(other, "session")["user"])
        self.denied(other, "list")

    def test_admin_controls_and_revocation_on_reset_or_disable(self):
        admin = self.activate(self.admin, "admin")
        self.denied(self.admin, "update-user", id=admin["id"], active=False)
        self.denied(self.admin, "create-user", username="sample", role="owner", password=INITIAL)
        editor, uid = self.member("sample", "editor")
        self.denied(self.admin, "create-user", username="sample", role="admin", password=INITIAL)
        users = self.ok(self.admin, "users")["users"]
        self.assertEqual({u["username"] for u in users}, {"admin", "sample"})
        for user in users:
            self.assertEqual(set(user), USER_KEYS)
        self.denied(editor, "users")
        self.denied(editor, "update-user", id=uid, role="admin")
        self.denied(editor, "create-user", username="third", role="admin", password=INITIAL)
        reset = self.ok(self.admin, "update-user", id=uid, password=RESET)["user"]
        self.assertTrue(reset["mustChange"])
        self.denied(editor, "list")
        self.denied(editor, "login", username="sample", password=CHANGED)
        self.ok(editor, "login", username="sample", password=RESET)
        self.denied(editor, "list")
        self.ok(editor, "change-password", current=RESET, password=INITIAL)
        self.ok(editor, "login", username="sample", password=INITIAL)
        self.ok(editor, "list")
        self.assertFalse(self.ok(self.admin, "update-user", id=uid, active=False)["user"]["active"])
        self.denied(editor, "list")
        self.denied(editor, "login", username="sample", password=INITIAL)
        self.ok(self.admin, "update-user", id=uid, active=True)
        self.denied(editor, "list")
        self.ok(editor, "login", username="sample", password=INITIAL)

    @patch("scholar.paper_images.download")
    def test_viewer_can_read_papers_and_figures_only(self, download):
        self.activate(self.admin, "admin")
        viewer, uid = self.member("reader", "viewer")
        library = self.ok(viewer, "list")
        self.assertNotIn("个人研究方向", str(library))
        self.assertNotIn(str(self.home), str(library))
        self.assertFalse(library["drafts"])
        _, path = self.picture(viewer, library, download)
        self.denied(viewer, "users")
        self.denied(viewer, "update-user", id=uid, role="editor")
        self.denied(viewer, "create", **BRIEF)
        self.ok(viewer, "logout")
        self.assertIn(viewer.get(path, base_url=ORIGIN).status_code, (401, 403))

    @patch("scholar.paper_images.download")
    def test_drafts_and_attachment_bytes_are_private_even_from_other_admins(self, download):
        self.activate(self.admin, "admin")
        editor, uid = self.member("writer", "editor")
        peer, _ = self.member("peer", "editor")
        key, _ = self.picture(editor, self.ok(editor, "list"), download)
        draft = self.ok(editor, "create", **BRIEF, picture=key)["draft"]
        private = self.png(255)
        upload = self.upload(editor, draft, private)
        self.assertEqual(upload.status_code, 200)
        saved = self.ok(editor, "save", **{**upload.json["draft"], "title": "编辑的私稿"})["draft"]
        path = f'/img/{saved["id"]}/{upload.json["added"]}'
        self.assertEqual(editor.get(path, base_url=ORIGIN).data, private)
        self.assertIn(self.app.test_client().get(path, base_url=ORIGIN).status_code, (401, 403))
        for client in (self.admin, peer):
            self.assertFalse(self.ok(client, "list")["drafts"])
            for action in ("read", "save", "archive", "export"):
                with self.subTest(action=action):
                    self.denied(client, action, **saved)
            self.assertIn(self.upload(client, saved, private).status_code, (400, 403, 404))
            self.assertIn(client.get(path, base_url=ORIGIN).status_code, (400, 403, 404))
        self.assertEqual(self.ok(editor, "read", id=saved["id"])["draft"], saved)
        self.ok(self.admin, "update-user", id=uid, role="viewer")
        self.denied(editor, "read", id=saved["id"])
        self.ok(editor, "login", username="writer", password=CHANGED)
        self.assertFalse(self.ok(editor, "list")["drafts"])
        self.denied(editor, "read", id=saved["id"])
        self.denied(editor, "generate", **saved, engine="team", confirm=True)
        self.assertIn(editor.get(path, base_url=ORIGIN).status_code, (403, 404))

    @patch("scholar.paper_images.download")
    def test_catalog_pdf_cache_is_authenticated_and_scoped(self, download):
        self.activate(self.admin, "admin")
        with fitz.open() as pdf:
            pdf.new_page().insert_text((50, 60), "Paper")
            download.return_value = pdf.tobytes()
        with patch.dict(PAPER, doi="10.14778/3860016.3860027"):
            paper = self.ok(self.admin, "list")["papers"][0]
        self.assertEqual(paper["pdf_url"], "https://www.vldb.org/pvldb/vol20/p609-tong.pdf")
        key = paper["pdfKey"]
        self.denied(self.admin, "paper-pdf", key="https://example.org/other.pdf")
        for _ in range(2):
            self.assertTrue(self.ok(self.admin, "paper-pdf", key=key)["ready"])
        download.assert_called_once_with(paper["pdf_url"], True)
        path = "/paper-pdf/" + key
        self.assertEqual(self.app.test_client().get(path, base_url=ORIGIN).status_code, 401)
        with self.admin.get(path, base_url=ORIGIN) as response:
            self.assertEqual(response.data, download.return_value)
            self.assertIn("attachment", response.headers["Content-Disposition"])
        region = next(pic for pic in paper["pictures"] if pic["kind"] == "region")
        self.denied(self.admin, "picture", key=region["key"])

    def test_background_generation_is_private_nonblocking_and_revision_safe(self):
        self.activate(self.admin, "admin")
        other, _ = self.member("othereditor", "editor")
        viewer, _ = self.member("readonly", "viewer")
        draft = self.ok(self.admin, "create", **BRIEF)["draft"]
        request = dict(id=draft["id"], rev=draft["rev"], engine="team", background=True, confirm=True)
        started, finish = threading.Event(), threading.Event()

        def delayed(*args):
            started.set()
            finish.wait(5)
            return dict(body="模型初稿", notes="", title="标题", summary="摘要")

        with patch.object(studio.writer, "generate", side_effect=delayed) as generate:
            try:
                job = self.ok(self.admin, "generate", **request)
                self.assertTrue(started.wait(2))
                self.assertEqual(job["state"], "running")
                self.assertEqual(self.ok(self.admin, "generate", **request)["token"], job["token"])
                generate.assert_called_once()
                self.denied(viewer, "generation-status", id=draft["id"])
                self.assertEqual(self.ok(other, "generation-status", id=draft["id"])["state"], "idle")
                self.ok(self.admin, "save", **{**draft, "title": "用户仍在编辑"})
            finally:
                finish.set()
            for _ in range(100):
                status = self.ok(self.admin, "generation-status", id=draft["id"])
                if status["state"] != "running":
                    break
                time.sleep(.01)
            self.assertEqual(status["result"]["body"], "模型初稿")
            self.assertEqual(self.ok(self.admin, "read", id=draft["id"])["draft"]["title"], "用户仍在编辑")
            self.assertEqual(self.ok(other, "generation-status", id=draft["id"])["state"], "idle")
            for token, state in (("stale", "ready"), (job["token"], "idle")):
                result = self.ok(self.admin, "generation-dismiss", id=draft["id"], token=token)
                self.assertEqual(result["state"], state)

    def test_confirmed_team_generation_only_and_no_desktop_tools(self):
        self.activate(self.admin, "admin")
        editor, _ = self.member("writer", "editor")
        proposal = {"title": "建议标题", "summary": "摘要", "body": "正文", "notes": ""}
        with (patch.object(studio.writer, "generate", return_value=proposal) as team,
              patch.object(studio.writer, "generate_personal") as personal,
              patch.object(studio.codex, "generate") as codex,
              patch.object(studio.Workspace, "extract") as extract,
              patch.object(studio.wechat, "submit") as submit):
            for client in (self.admin, editor):
                settings = self.ok(client, "list")["settings"]
                self.assertEqual(settings["trackNames"][:3], [
                    "GeoSQL 与空间数据库", "文本中的地理位置提取和定位", "图文检索"])
                self.assertEqual([n.startswith("Nature") for n in settings["trackNames"]],
                                 [False] * 6 + [True] * 5)
                for flag in ("codex", "personalApi", "pdf", "miner", "wechat"):
                    self.assertFalse(settings.get(flag), flag)
                draft = self.ok(client, "create", **BRIEF)["draft"]
                self.denied(client, "submit", **draft, confirm=True)
                self.denied(client, "pdf", **draft, miner=True)
                self.denied(client, "generate", **draft, engine="team")
                for engine in ("codex", "api"):
                    self.denied(client, "generate", **draft, engine=engine, confirm=True)
                team.assert_not_called()
                result = self.ok(client, "generate", **draft, engine="team", confirm=True)
                self.assertEqual(result["body"], proposal["body"])
                team.assert_called_once()
                team.reset_mock()
                self.assertEqual(self.ok(client, "read", id=draft["id"])["draft"], draft)
            for tool in (personal, codex, extract, submit):
                tool.assert_not_called()


if __name__ == "__main__":
    unittest.main()
