"""Account-only HTTP surface. Run one threaded WSGI worker behind the bundled TLS proxy."""
import argparse
import html
import json
import mimetypes
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

from . import studio, frontier
from .accounts import AccountError, Accounts, REMEMBER_SECONDS, SESSION_SECONDS
from .team_feed import TeamFeed

STATIC_FILES = {*studio.FILES, "accounts.js", "pages-layout.js", "geosql.webp", "admin.js", "team.css"}
EDIT_ACTIONS = {"create", "read", "save", "archive", "export", "image", "add-picture", "generate", "preview-proposal",
                "generation-status", "generation-dismiss"}


class Workspaces:
    """Only the sanitized paper cache is common. A user's directory comes from the DB id."""
    def __init__(self, home, loader):
        self.home = home
        self.track_names = studio.track_names()
        self.feed = TeamFeed(home, catalog_loader=loader, background=True)
        self.lock = threading.Lock()
        self.spaces = {}
        self.generating = set()
        self.jobs = {}
        self.team = studio.writer.available()
        self.models = studio.writer.team_models() if self.team else []

    def space(self, user):
        uid = user["id"]
        with self.lock:
            if uid not in self.spaces:
                # No access to the owner's personal library, settings or project paths.
                self.spaces[uid] = studio.Workspace(self.home / "empty", self.home / "users" / str(uid))
            space = self.spaces[uid]
        if not space.papers:
            papers, pictures, _ = self.feed.get()
            with space.lock:
                space.papers, space.pictures = papers, pictures
        return space

    def listing(self, user, refresh):
        papers, pictures, notice = self.feed.get(refresh=refresh)
        viewer = user["role"] == "viewer"
        drafts = []
        if not viewer:
            space = self.space(user)
            with space.lock:
                space.papers, space.pictures = papers, pictures
                for path in space.home.glob("*/draft.json"):
                    try:
                        drafts.append(studio.info(space.read(path.parent.name)))
                    except (OSError, ValueError, KeyError):
                        notice = "个别草稿无法读取，已保留文件，请联系管理员。"
            drafts.sort(key=lambda d: d["updated"], reverse=True)
        enabled = self.team and not viewer
        return {"papers": list(papers.values()), "articles": [], "drafts": drafts,
                "settings": {"trackNames": self.track_names, "team": enabled, "teamModels": self.models if enabled else [],
                             "ai": enabled, "personalApi": False, "codex": False,
                             "wechat": False, "pdf": False, "miner": False, "defaultCover": False,
                             "themes": studio.layout.THEMES, "catalogNotice": notice, "catalogSource": "accounts"}}

    def _expire_jobs(self):
        now = time.monotonic()
        for key, job in list(self.jobs.items()):
            if job.get("finished", now) + 3600 <= now:
                del self.jobs[key]

    def status(self, uid, data, dismiss=False):
        if not isinstance(data.get("id"), str):
            raise AccountError("请选择稿件。")
        key = (uid, data["id"])
        with self.lock:
            self._expire_jobs()
            job = self.jobs.get(key)
            if not job:
                return {"state": "idle"}
            if dismiss and job["token"] == data.get("token") and job["state"] != "running":
                del self.jobs[key]
                return {"state": "idle"}
            return {**job, "elapsed": int(job.get("finished", time.monotonic()) - job["started"])}

    def _run_job(self, space, uid, data, job):
        try:
            result = space.action("generate", data)
            update = {"state": "ready", "result": result}
        except Exception as exc:
            message = "起草失败，原稿已保留，请稍后重试。"
            if isinstance(exc, ValueError) and str(exc).startswith(("模型", "草稿", "缺少", "论文", "请先")):
                message = str(exc)[:160]
            update = {"state": "failed", "message": message}
        with self.lock:
            job.update(update, finished=time.monotonic())
            self.generating.discard(uid)

    def generate(self, user, data):
        if data.get("engine", "team") != "team" or not self.team:
            raise AccountError("服务器仅提供已配置的团队模型。", 403)
        if data.get("confirm") is not True or not isinstance(data.get("id"), str):
            raise AccountError("请先确认起草。")
        uid = user["id"]
        background = data.get("background") is True
        space = self.space(user)
        if background:
            with space.lock:
                if space.read(data["id"])["rev"] != data.get("rev"):
                    raise AccountError("草稿已更新，请刷新后重试。", 409)
        with self.lock:
            self._expire_jobs()
            key = (uid, data["id"])
            if background and key in self.jobs:
                return dict(self.jobs[key])
            if uid in self.generating or len(self.generating) >= 3:
                raise AccountError("有稿件正在生成，请稍后再试。", 429)
            self.generating.add(uid)
            if background:
                job = {"token": secrets.token_hex(12), "rev": data["rev"],
                       "state": "running", "started": time.monotonic()}
                self.jobs[key] = job
                try:
                    threading.Thread(target=self._run_job, args=(space, uid, data, job), daemon=True).start()
                except RuntimeError:
                    self.generating.discard(uid)
                    del self.jobs[key]
                    raise
                return dict(job)
        try:
            return space.action("generate", data)
        finally:
            with self.lock:
                self.generating.discard(uid)


def create_app(home: Path, origin="http://127.0.0.1:8777", catalog_loader=None):
    origin = origin.rstrip("/")
    address = urlsplit(origin)
    secure = address.scheme == "https"
    if not address.netloc or address.path or (not secure and address.hostname not in {"localhost", "127.0.0.1"}):
        raise ValueError("公网部署必须使用 HTTPS。")
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=16 * studio.MIB)
    app.json.ensure_ascii = False
    home = Path(home)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    accounts = Accounts(home / "accounts.sqlite3")
    app.extensions["accounts"] = accounts
    spaces = Workspaces(home, catalog_loader)
    news = app.extensions["frontier"] = frontier.Frontier(home)
    cookie = "__Host-GeoBrief" if secure else "GeoBrief-dev"
    origins = {address.netloc.lower(): origin}
    if secure and os.getenv("TEAM_SSH_TUNNEL") == "1":
        origins["127.0.0.1:18777"] = "https://127.0.0.1:18777"

    @app.before_request
    def verify():
        expected = origins.get(request.host.lower())
        if not expected:
            raise AccountError("请使用工作台的正确地址。", 403)
        if request.method == "POST":
            if request.headers.get("Origin") != expected or request.headers.get("X-Studio") != "accounts":
                raise AccountError("请从本站发起操作。", 403)
            if request.endpoint != "api" or request.view_args["action"] != "image":
                if not request.is_json or not 0 < (request.content_length or 0) <= 1024 * 1024:
                    raise AccountError("无效的 JSON 请求或内容过长。")

    @app.after_request
    def security(response):
        response.headers.update({
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; "
            "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; "
            "base-uri 'none'; form-action 'none'",
        })
        if request.endpoint == "static_file" and response.status_code == 200:
            if request.view_args["name"] in {"geosql.webp", "mark.svg"}:
                response.headers["Cache-Control"] = "private, max-age=86400"
            else:
                response.headers["Cache-Control"] = "private, no-cache"
                response.add_etag()
                response.make_conditional(request)
        return response

    @app.errorhandler(Exception)
    def fail(exc):
        if isinstance(exc, AccountError):
            return jsonify(error=str(exc)), exc.status
        if isinstance(exc, HTTPException):
            return jsonify(error="请求路径、格式或大小不正确。"), exc.code
        if isinstance(exc, (ValueError, TypeError, KeyError, FileNotFoundError, OverflowError)):
            return jsonify(error="数据格式错误或稿件不存在。"), 400
        app.logger.error("Studio request failed (%s)", type(exc).__name__)
        return jsonify(error="操作失败，请联系管理员。"), 500

    def current(*, allow_initial=False, editor=False):
        user = accounts.resolve(request.cookies.get(cookie))
        if not user:
            raise AccountError("请重新登录。", 401)
        if not allow_initial and user["mustChange"]:
            raise AccountError("请先修改临时密码。", 403)
        if editor and user["role"] == "viewer":
            raise AccountError("当前用户仅可阅读论文。", 403)
        return user

    @app.get("/")
    def index():
        content = (studio.STATIC / "index.html").read_bytes().replace(b"__SESSION__", b"accounts")
        head = ('<link rel="stylesheet" href="./team.css">'
                '<link rel="modulepreload" href="./accounts.js">'
                '<link rel="modulepreload" href="./art.js">')
        # A cross-site navigation may omit a Strict cookie. Recheck it from the page.
        if request.headers.get("Sec-Fetch-Site") != "cross-site":
            user = accounts.resolve(request.cookies.get(cookie))
            head += f'<meta name="initial-user" content="{html.escape(json.dumps(user))}">'
        content = content.replace(b"</head>", head.encode() + b"</head>")
        return Response(content.replace(b'content="no-referrer"', b'content="same-origin"'), mimetype="text/html")

    @app.get("/<name>")
    def static_file(name):
        if name not in STATIC_FILES:
            raise AccountError("文件不存在。", 404)
        return Response((studio.STATIC / name).read_bytes(), mimetype=mimetypes.guess_type(name)[0])

    @app.get("/pictures/<key>")
    def picture(key):
        current()
        data, _ = spaces.feed.get()[1].cached(key)
        return image(data)

    @app.get("/paper-pdf/<key>")
    def paper_pdf(key):
        current()
        path = spaces.feed.get()[1].pdfs.get(key, cached_only=True)
        return send_file(path, mimetype="application/pdf", as_attachment=True, download_name="paper.pdf")

    @app.get("/img/<draft_id>/<path:name>")
    def asset(draft_id, name):
        workspace = spaces.space(current(editor=True))
        with workspace.lock:
            return image(workspace.asset(workspace.read(draft_id), name))

    def image(data):
        return Response(data, mimetype=mimetypes.guess_type("x." + studio.image_type(data))[0])

    @app.post("/api/<action>")
    def api(action):
        token = request.cookies.get(cookie)
        data = {} if action == "image" else request.get_json()
        if not isinstance(data, dict):
            raise AccountError("请求数据无效。")
        if action == "session":
            return jsonify(user=accounts.resolve(token))
        if action == "login":
            # The private proxy overwrites X-Real-IP. No forwarding chains are trusted.
            ip = request.headers.get("X-Real-IP") if secure else None
            remember = data.get("remember") is True
            new_token, user = accounts.login(data.get("username"), data.get("password"), ip or request.remote_addr,
                                             remember=remember)
            accounts.logout(token)
            result = jsonify(user=user)
            duration = REMEMBER_SECONDS if remember and not user["mustChange"] else SESSION_SECONDS
            result.set_cookie(cookie, new_token, max_age=duration, httponly=True, secure=secure,
                              samesite="Strict", path="/")
            return result
        if action in {"logout", "change-password"}:
            if action == "change-password":
                accounts.change_password(current(allow_initial=True)["id"], data.get("current"), data.get("password"))
            else:
                accounts.logout(token)
            result = jsonify(ok=True)
            result.delete_cookie(cookie, secure=secure, httponly=True, samesite="Strict", path="/")
            return result
        user = current(editor=action in EDIT_ACTIONS)
        uid = user["id"]
        if action == "news":
            return jsonify(news.listing())
        if action == "news-refresh":
            if user["role"] != "admin":
                raise AccountError("仅管理员可启动采集。", 403)
            return jsonify(started=news.start())
        if action == "news-draft":
            if user["role"] == "viewer":
                raise AccountError("需要编辑权限。", 403)
            item = next((i for i in news.listing()["items"] if i["id"] == data.get("id")
                         and i["version"] == data.get("version") and "article" in i), None)
            if not item:
                raise AccountError("消息已更新、过期或待核对，请刷新后重试。", 409)
            space = spaces.space(user)
            key = frontier.digest(["news", item["id"], item["version"]])
            with space.lock:
                if (space.folder(key) / "draft.json").exists():
                    return jsonify(space.response(space.read(key)))
                d = dict.fromkeys(studio.FIELDS, "")
                d.update(id=key, template="news", color=studio.layout.DEFAULT, assets=[], papers=[],
                         **item["article"])
                space.write(d)
                return jsonify(space.response(d))
        if action == "users":
            return jsonify(users=accounts.users(uid))
        if action == "create-user":
            return jsonify(user=accounts.create(uid, data.get("username"), data.get("password"), data.get("role")))
        if action == "update-user":
            target = data.pop("id", None)
            return jsonify(user=accounts.update(uid, target, data))
        if action == "list":
            return jsonify(spaces.listing(user, data.get("refresh") is True))
        if action in {"generation-status", "generation-dismiss"}:
            return jsonify(spaces.status(uid, data, dismiss=action == "generation-dismiss"))
        if action == "picture":
            _, label = spaces.feed.get()[1].load(data["key"])
            return jsonify(src="/pictures/" + data["key"], label=label)
        if action == "paper-pdf":
            pictures = spaces.feed.get()[1]
            with pictures.slots:
                pictures.pdfs.get(data["key"])
            return jsonify(ready=True)
        if action not in EDIT_ACTIONS:
            raise AccountError("服务器不支持此操作。", 403)
        if action == "create":
            ids = data.get("papers", [])
            if (data.get("template") not in {"feature", "brief", "roundup", "blank"}
                    or not isinstance(ids, list) or len(ids) > 50 or not all(isinstance(k, str) for k in ids)):
                raise AccountError("请选择有效模板和至多 50 篇论文。")
        raw = b""
        if action == "image":
            data = {"id": request.headers["X-Draft"], "rev": int(request.headers["X-Revision"])}
            raw = request.get_data(cache=False)
        try:
            if action == "generate":
                result = spaces.generate(user, data)
            else:
                result = spaces.space(user).action(action, data, raw)
        except ValueError as exc:
            # Workspace errors are curated for the editor. Do not forward parser or OS diagnostics.
            if str(exc) and '\u4e00' <= str(exc)[0] <= '\u9fff' and len(str(exc)) <= 180:
                raise AccountError(str(exc)) from None
            raise
        return Response(result, mimetype="application/zip") if isinstance(result, bytes) else jsonify(result)

    return app


def production():
    os.umask(0o077)
    app = create_app(Path(os.environ["TEAM_HOME"]), os.environ["TEAM_ORIGIN"])
    app.extensions["frontier"].schedule()
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["bootstrap", "reset-admin"])
    parser.add_argument("username")
    args = parser.parse_args()
    os.umask(0o077)
    accounts = Accounts(Path(os.environ["TEAM_HOME"]) / "accounts.sqlite3")
    password = sys.stdin.readline().rstrip("\r\n")
    if args.operation == "bootstrap":
        if not accounts.bootstrap(args.username, password):
            sys.exit("账号库已初始化。")
    else:
        accounts.reset_admin(args.username, password)
    print("已设置管理员临时密码，请首次登录后修改。")
