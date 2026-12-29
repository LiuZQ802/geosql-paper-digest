"""Local editing workspace. Start with python -m scholar.studio --open."""
import argparse
import datetime as dt
import gzip
import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests
import yaml
from cryptography.exceptions import InvalidTag

from . import studio_publish, vault
from . import wechat_codex as codex
from . import wechat_draft as wechat
from . import wechat_layout as layout
from . import wechat_library as library
from . import wechat_writer as writer
from .paper_images import Pictures, image_type
from .util import ROOT

STATIC = ROOT / "studio"
FILES = {"studio.js", "studio.css", "art.js", "mark.svg"}
FIELDS = ("title", "summary", "body", "notes", "cover", "author", "sourceUrl", "color")
MIB = 1 << 20
CATALOG_URL = "https://liuzq802.github.io/geosql-paper-digest/studio/catalog.json"
CATALOG_LIMIT = 64 * MIB


def track_names():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf8"))
    return [t["name"] for t in [cfg.get("main_track", {}), *cfg.get("tracks", [])] if t.get("name")]


def download_catalog(url=CATALOG_URL):
    """Fetch public ciphertext only. No application credentials, cookies or redirects."""
    with requests.Session() as client:
        client.trust_env = False
        with client.get(url, timeout=(4, 12), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise requests.RequestException()
            data = bytearray()
            for chunk in response.iter_content(65536):
                if len(data) + len(chunk) > CATALOG_LIMIT:
                    raise ValueError("团队论文库文件过大，请联系维护者。")
                data.extend(chunk)
            return bytes(data)


def team_papers(raw, password, *, embedded=None):
    """Read a studio_publish envelope without touching the personal vault or its cached key."""
    try:
        blob = json.loads(raw)
        if (blob["v"] != 1 or blob["kdf"] != "PBKDF2-SHA256" or blob["iterations"] != vault.ITERATIONS
                or len(vault._unb64(blob["salt"])) != 16 or len(vault._unb64(blob["iv"])) != 12):
            raise ValueError()
        key = vault._derive(password, vault._unb64(blob["salt"]), vault.ITERATIONS)
        records = vault._decrypt(key, blob)["papers"]
        if not isinstance(records, list):
            raise ValueError()
        # Re-apply the published field and image allowlists, ignoring any remote settings or drafts.
        pictures = {p["uid"]: p.get("pictures") for p in records}
        papers = studio_publish.catalog(records, pictures)["papers"]
        if not papers:
            raise ValueError()
        for paper in papers:
            paper["figures"] = paper.pop("pictures")
            if embedded is not None:
                for pic in pictures[paper["uid"]] or []:
                    if (isinstance(pic, dict) and isinstance(pic.get("src"), str)
                            and re.fullmatch(r"[0-9a-f]{64}", pic.get("key", ""))):
                        embedded[pic["key"]] = pic
        return papers
    except InvalidTag:
        raise ValueError("团队论文库解密失败，请检查 .env.local 中的 STUDIO_ACCESS_KEY 并重启。") from None
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise ValueError("团队论文库文件无效，请刷新数据或联系维护者。") from None


def environment():
    path = ROOT / ".env.local"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            match = re.fullmatch(r"\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*", line)
            if match:
                os.environ.setdefault(match[1], match[2])


def safe_path(path, base):
    if not path.resolve().is_relative_to(base.resolve()):
        raise ValueError("无效的稿件路径")
    return path


def info(draft):
    return {k: draft.get(k) for k in ("id", "title", "summary", "updated", "template", "papers",
                                      "folder", "submitted", "archived")}


class Workspace:
    def __init__(self, project, home):
        self.project, self.home = project, home
        self.scripts = project / "skills" / "wechat-paper-digest" / "scripts"
        self.engine = project / "paper" / "engine.json"
        self.home.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.catalog_lock = threading.Lock()
        self.team_cache = None
        self.papers = {}
        self.articles = {}
        self.pictures = Pictures(home, project)
        self.session = secrets.token_urlsafe(32)

    def folder(self, uid):
        if not re.fullmatch("[0-9a-f]{24}", uid):
            raise ValueError("无效草稿")
        return safe_path(self.home / uid, self.home)

    def read(self, uid):
        path = self.folder(uid) / "draft.json"
        if not path.is_file():
            raise ValueError("找不到这篇草稿")
        return json.loads(path.read_text(encoding="utf-8"))

    def write(self, d):
        d["updated"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        d["rev"] = d.get("rev", 0) + 1
        root = self.folder(d["id"])
        root.mkdir(exist_ok=True)
        tmp = root / "draft.tmp"
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(root / "draft.json")

    def cloud_catalog(self, refresh):
        password = studio_publish._access_key()
        if self.team_cache and not refresh:
            last_key, expires, papers, notice = self.team_cache
            if password == last_key and time.monotonic() < expires:
                return papers, notice
        notice = ""
        cache = safe_path(self.home / "catalog.enc.json", self.home)
        try:
            raw = download_catalog()
        except requests.RequestException:
            try:
                if cache.stat().st_size > CATALOG_LIMIT:
                    raise ValueError()
                raw = cache.read_bytes()
            except (OSError, ValueError):
                raise ValueError("无法下载团队论文库，请检查网络和 Pages 发布状态，再刷新数据。") from None
            notice = "团队论文库暂时无法更新，正在使用上次下载的加密缓存。"
        papers = team_papers(raw, password)
        if not notice:
            try:
                with tempfile.TemporaryDirectory(dir=self.home) as folder:
                    pending = Path(folder) / "catalog.json"
                    pending.write_bytes(raw)
                    pending.replace(cache)
            except OSError:
                notice = "已加载团队论文库，但未能保存离线缓存。"
        self.team_cache = (password, time.monotonic() + (30 if notice else 300), papers, notice)
        return papers, notice

    def catalog(self, refresh=False):
        use_pages = bool(not os.getenv("SITE_PASSWORD") and os.getenv("STUDIO_ACCESS_KEY"))
        notice = ""
        # Fetch outside the draft lock. Failed sync must not block local editing and uploads.
        with self.catalog_lock:
            if use_pages:
                try:
                    papers, notice = self.cloud_catalog(refresh)
                except ValueError as exc:
                    papers, notice = [], str(exc)
            else:
                papers = library.papers()
            with self.lock:
                return self._catalog(papers, "pages" if use_pages else "local", notice)

    def _catalog(self, papers, source, notice):
        self.papers = {p["uid"]: p for p in papers}
        self.articles = {a["folder"]: a for a in library.articles(self.project)}
        self.pictures.catalog(self.papers.values(), self.articles.values())
        old = []
        for article in self.articles.values():
            path = self.project / "output" / article["folder"] / "article.md"
            old.append({**info(article), "images": len(article["assets"]),
                        "updated": dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat()})
        drafts = []
        for path in self.home.glob("*/draft.json"):
            try:
                drafts.append(info(self.read(path.parent.name)))
            except (ValueError, OSError):
                print("无法读取草稿", path.parent.name, file=sys.stderr)
        drafts.sort(key=lambda d: d["updated"], reverse=True)
        engines = {"team": writer.available(), "personalApi": writer.personal_available(),
                   "codex": codex.available()}
        return {"papers": list(self.papers.values()), "articles": old, "drafts": drafts,
                "settings": {**engines, "trackNames": track_names(), "teamModels": writer.team_models(),
                             "ai": any(engines.values()), "wechat": wechat.configured(),
                             "catalogSource": source, "catalogNotice": notice,
                             "defaultCover": bool(os.getenv("WECHAT_THUMB_MEDIA_ID")),
                             "project": str(self.project), "home": str(self.home),
                             "pdf": (self.scripts / "extract_pdf_assets.py").is_file(),
                             "miner": self.engine.is_file() and (self.scripts / "mineru_extract.py").is_file(),
                             "themes": layout.THEMES}}

    def asset(self, d, name):
        if name not in d["assets"]:
            raise ValueError("图片不在素材库中")
        if d.get("folder") and name in d.get("originals", []):
            path = library.image_path(self.project, d["folder"], name)
        else:
            if not re.fullmatch(r"figures/[\w.-]+\.(png|jpg|gif)", name):
                raise ValueError("图片路径无效")
            root = self.folder(d["id"])
            path = safe_path(root / name, root)
        return path.read_bytes()

    def create(self, payload):
        kind = payload.get("template", "blank")
        ids = list(dict.fromkeys(payload.get("papers", [])))
        d = {k: "" for k in FIELDS}
        d.update(id=secrets.token_hex(12), template=kind, color=layout.DEFAULT, assets=[], papers=ids)
        if kind == "library":
            article = self.articles.get(payload.get("folder"))
            if not article:
                raise ValueError("原稿不存在，请刷新文库")
            d.update({**article, "assets": list(article["assets"]), "originals": article["assets"]})
        else:
            d.update(layout.template(kind, [self.papers[uid] for uid in ids]))
            if kind in ("feature", "brief"):
                keys = [payload["picture"]] if payload.get("picture") else payload.get("pictureKeys", [])
                if not isinstance(keys, list) or len(keys) > 6 or not all(isinstance(k, str) for k in keys):
                    raise ValueError("请选择有效的论文配图")
                names = [self.add_picture(d, key) for key in dict.fromkeys(keys)]
                if names:
                    d["body"] = layout.with_visuals(d["body"], d, names)
        self.write(d)
        return d

    def add_picture(self, d, key):
        source = self.pictures.sources.get(key)
        if not source or source[0] not in d["papers"]:
            raise ValueError("请选择本稿对应论文的图片")
        uid, item, _, _ = source
        credits = d.setdefault("credits", {})
        for name, record in credits.items():
            if record["key"] == key:
                return name
        data, label = self.pictures.cached(key)
        name = self.attach(d, data, "paper")
        p = self.papers[uid]
        caption = layout.figure_caption(item, label)
        credits[name] = {"key": key, "caption": caption, "label": label}
        d["notes"] += (f"\n\n配图 {name} · {label}\n{p.get('title', '')}\n{p.get('url') or uid}\n"
                       f"{item['caption']}\n请核对图注、裁切范围和转载许可。")
        return name

    def attach(self, d, data, label):
        if not data or len(data) > 16 * MIB:
            raise ValueError("单张图片大小请控制在 16 MB 以内")
        ext = image_type(data)
        name = f"figures/{label}-{secrets.token_hex(3)}.{ext}"
        root = self.folder(d["id"])
        path = safe_path(root / name, root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        d["assets"].append(name)
        return name

    def extract(self, d, data, miner):
        if not data.startswith(b"%PDF-") or len(data) > 32 * MIB:
            raise ValueError("请选择 32 MB 以内的 PDF")
        root = self.folder(d["id"])
        if not (self.scripts / "extract_pdf_assets.py").is_file():
            raise ValueError("未找到公众号技能的 PDF 脚本，请检查项目路径")

        def run(script, *args, timeout=90):
            res = subprocess.run([sys.executable, "-X", "utf8", str(self.scripts / script), *map(str, args)],
                                 cwd=tmp, capture_output=True, timeout=timeout, check=False)
            return res.returncode == 0

        with tempfile.TemporaryDirectory(dir=root) as tmp:
            tmp = Path(tmp)
            pdf = tmp / "paper.pdf"
            pdf.write_bytes(data)
            if not run("extract_pdf_assets.py", pdf, tmp, "--cover-pages", "2"):
                raise ValueError("本地 PDF 提取失败，请检查 PDF 是否加密以及 PyMuPDF 是否安装")
            text = (tmp / "text.txt").read_text(encoding="utf-8")
            figures = sorted((tmp / "figures_raw").glob("*"))
            notice = "已提取可用的嵌入图片和文字，请核对封面及配图。矢量图可另行上传。"
            if miner:
                if not self.engine.is_file():
                    raise ValueError("缺少 paper/engine.json")
                try:
                    ok = run("mineru_extract.py", pdf, tmp, "--engine-config", self.engine, timeout=750)
                except subprocess.TimeoutExpired:
                    ok = False
                imgs = list((tmp / "mineru").glob("**/images/*")) if ok else []
                if imgs:
                    figures = sorted(imgs)
                    notice = "MinerU 已提取候选图片，请核对图号及出处"
                else:
                    notice = "MinerU 未返回图片，已改用本地提取的内容"
            for page in (1, 2):
                dest = tmp / f"header{page}.png"
                if (tmp / "cover_candidates" / f"page{page}.png").exists() and run("crop_cover.py", pdf, page, dest):
                    self.attach(d, dest.read_bytes(), f"cover-p{page}")
            for path in figures[:80]:
                if path.is_file() and path.stat().st_size <= 16 * MIB:
                    try:
                        self.attach(d, path.read_bytes(), re.sub(r"[^\w-]", "", path.stem)[:36] or "img")
                    except ValueError:
                        continue
            d["hasText"] = bool(text.strip())
            if not d["hasText"]:
                notice += " 未提取到可用文字。"
        return notice, text

    def response(self, d):
        return {"draft": d, "html": layout.render(d, "/img/" + d["id"] + "/"),
                "copy": layout.render(d, markers=True), "warnings": layout.warnings(d)}

    def action(self, action, payload, raw=b""):
        if action == "list":
            return self.catalog(payload.get("refresh") is True)
        if action == "picture":
            key = payload["key"]
            _, label = self.pictures.load(key)
            return {"src": "/pictures/" + key, "label": label}
        with self.lock:
            if action == "create":
                return self.response(self.create(payload))
            d = self.read(payload["id"])
            if action == "read":
                return self.response(d)
            if d["rev"] != payload.get("rev"):
                raise ValueError("草稿已在其他页面更新，请先保存你的改动副本，再刷新页面")
            if action == "save":
                for key in FIELDS:
                    value = payload[key]
                    if not isinstance(value, str):
                        raise ValueError("字段类型不正确")
                    d[key] = value
                if d["cover"] and d["cover"] not in d["assets"]:
                    raise ValueError("封面不存在")
                if d["color"] not in layout.THEMES.values():
                    raise ValueError("主题颜色不正确")
                self.write(d)
                return self.response(d)
            if action == "archive":
                d["archived"] = not d.get("archived")
                self.write(d)
                return info(d)
            if action == "export":
                return layout.portable(d, lambda name: self.asset(d, name))
            if action == "image":
                name = self.attach(d, raw, "img")
                self.write(d)
                return {**self.response(d), "added": name}
            if action == "add-picture":
                name = self.add_picture(d, payload["key"])
                self.write(d)
                return {**self.response(d), "added": name}
            if action == "submit":
                if payload.get("confirm") is not True:
                    raise ValueError("请确认提交到微信草稿箱")
                if layout.warnings(d):
                    raise ValueError("请先处理预览中的检查提示")
                if d.get("submitted"):
                    raise ValueError("已经提交过此稿，请在微信后台编辑，避免重复提交")
                media_id = wechat.submit(d, layout.render(d), lambda name: self.asset(d, name))
                d["submitted"] = media_id
                self.write(d)
                return self.response(d)

        # Don't block other drafts while waiting for a model or a PDF engine.
        if action == "preview-proposal":
            body = payload.get("body")
            if not isinstance(body, str) or not body.strip() or len(body) > 100000 or "![" in body:
                raise ValueError("请粘贴不含外部配图的正文，已有配图由工作台保留。")
            proposal = {"body": body}
        elif action == "generate" and payload.get("confirm") is True:
            if len(d["papers"]) > 1:
                raise ValueError("请选择单篇论文进行 AI 起草")
            p = self.papers.get(d["papers"][0]) if d["papers"] else None
            if d["papers"] and not p and not d.get("hasText"):
                raise ValueError("论文暂不在选题库中，请刷新数据或先导入论文 PDF。")
            p = dict(p or {"url": d["sourceUrl"]})
            if d.get("hasText"):
                path = self.folder(d["id"]) / "text.txt"
                p["fullText"] = (path.read_text(encoding="utf-8") if path.is_file()
                                 else library.article_text(self.project, d.get("folder", "")))
            elif not d["papers"]:
                raise ValueError("请先导入论文 PDF 或从论文发现页选择一篇论文")
            engines = {"codex": codex.generate, "api": writer.generate_personal, "team": writer.generate}
            engine = engines.get(payload.get("engine", "team"))
            if not engine:
                raise ValueError("请选择有效的起草方式。")
            proposal = engine(p, "brief" if d["template"] == "brief" else "feature", self.project)
        if action == "preview-proposal" or (action == "generate" and payload.get("confirm") is True):
            additions = payload.get("includeAssets", [])
            if not isinstance(additions, list) or not all(isinstance(n, str) for n in additions):
                raise ValueError("配图选择无效")
            proposal["body"] = layout.with_visuals(proposal["body"], d, additions)
            proposal["html"] = layout.render({**d, "body": proposal["body"]}, "/img/" + d["id"] + "/")
            return proposal
        if action == "pdf":
            notice, text = self.extract(d, raw, payload.get("miner") is True)
            with self.lock:
                if d["rev"] != self.read(d["id"])["rev"]:
                    raise ValueError("稿件有其他改动，请刷新后重新导入")
                target = self.folder(d["id"]) / "text.txt"
                pending = target.with_suffix(".tmp")
                pending.write_text(text, encoding="utf-8")
                pending.replace(target)
                self.write(d)
                return {**self.response(d), "notice": notice}
        raise ValueError("不支持的操作")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, kind="application/json; charset=utf-8", status=200):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        if kind.startswith("application/json") and len(data) > 4096 and "gzip" in self.headers.get("Accept-Encoding", ""):
            data = gzip.compress(data, compresslevel=2)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; style-src 'self' 'unsafe-inline'")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_request(self, post):
        space = self.server.space
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host or self.headers.get("Origin", f"http://{host}") != f"http://{host}":
            return self.send({"error": "请从本机工作台打开"}, status=403)
        path = unquote(urlsplit(self.path).path)
        if post and path.startswith("/api/"):
            if self.headers.get("X-Studio") != space.session:
                return self.send({"error": "会话已过期，请刷新页面"}, status=403)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 32 * MIB:
                raise ValueError("请求大小无效，请检查文件是否超过 32 MB")
            raw = self.rfile.read(size)
            action = path[5:]
            if action in ("image", "pdf"):
                payload = {"id": self.headers["X-Draft"], "rev": int(self.headers["X-Revision"]),
                           "miner": self.headers.get("X-Miner") == "yes"}
            else:
                payload = json.loads(raw)
            result = space.action(action, payload, raw)
            return self.send(result, "application/zip") if isinstance(result, bytes) else self.send(result)
        if path == "/":
            page = (STATIC / "index.html").read_bytes().replace(b"__SESSION__", space.session.encode())
            return self.send(page, "text/html; charset=utf-8")
        if path[1:] in FILES:
            return self.send((STATIC / path[1:]).read_bytes(), mimetypes.guess_type(path)[0] or "text/plain")
        if match := re.fullmatch(r"/pictures/([0-9a-f]{64})", path):
            data, _ = space.pictures.cached(match[1])
            return self.send(data, mimetypes.guess_type("img." + image_type(data))[0])
        if match := re.fullmatch(r"/img/([0-9a-f]{24})/(.+)", path):
            return self.send(space.asset(space.read(match[1]), match[2]), mimetypes.guess_type(path)[0] or "image/jpeg")
        return self.send({"error": "内容不存在"}, status=404)

    def dispatch(self, post):
        try:
            self.handle_request(post)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except (KeyError, TypeError, json.JSONDecodeError):
            self.send({"error": "数据不完整，请刷新工作台并重试"}, status=400)
        except ValueError as exc:
            self.send({"error": str(exc)}, status=400)
        except Exception as exc:
            print(f"工作台操作失败 ({type(exc).__name__})", file=sys.stderr)
            self.send({"error": "操作失败，请检查项目路径、文件及服务配置"}, status=500)

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)


def main():
    environment()
    parser = argparse.ArgumentParser()
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--home", type=Path, default=ROOT / ".studio")
    parser.add_argument("--project", type=Path, default=Path(os.getenv("WECHAT_PROJECT", r"D:\Project\公众号")))
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        if args.open:
            conn = HTTPConnection("127.0.0.1", args.port, timeout=2)
            try:
                conn.request("GET", "/")
                if b"GeoBrief" in conn.getresponse().read(4096):
                    webbrowser.open(url)
                    return
            except (OSError, HTTPException):
                pass
            finally:
                conn.close()
        print(f"端口已被占用。如工作台已启动，请打开 {url} ，也可使用 --port 指定其他端口。")
        raise SystemExit(1)
    server.space = Workspace(args.project.resolve(), args.home.resolve())
    print("GeoBrief · 公众号工作台", url, flush=True)
    if args.open:
        webbrowser.open(url)
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
