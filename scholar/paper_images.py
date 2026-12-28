"""Lazy paper previews. Fetch only catalogued sources, never a URL from a request."""
import hashlib
import re
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import fitz
import requests

from . import paper_files, wechat_library as library
from .paper_pdf import FITZ_LOCK, preview
from .util import UA
from .wechat_layout import IMAGE

IMAGE_HOSTS = {"arxiv.org", "media.springernature.com"}
PDF_HOSTS = {"arxiv.org", "www.vldb.org", "vldb.org", "www.nature.com", "www.mdpi.com", "mdpi-res.com",
             "www.researchsquare.com", "assets-eu.researchsquare.com", "assets.researchsquare.com",
             "ibimapublishing.com", "www.sciencedirect.com", "pdf.sciencedirectassets.com",
             "zenodo.org", "eartharxiv.org", "www.biorxiv.org", "openreview.net", "aclanthology.org"}
MIB = 1024 * 1024


def allowed(url, hosts):
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.netloc.lower() in hosts
                and not re.search(r"[\s\\\x00-\x1f]", url))
    except ValueError:
        return False


def download(url, pdf):
    limit = (32 if pdf else 16) * MIB
    start = time.monotonic()
    for _ in range(4):
        if not allowed(url, PDF_HOSTS if pdf else IMAGE_HOSTS):
            break
        with requests.get(url, stream=True, timeout=(4, 10), allow_redirects=False,
                          headers={"User-Agent": UA}) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["Location"])
                continue
            if response.status_code != 200 or int(response.headers.get("Content-Length") or 0) > limit:
                break
            data = bytearray()
            for block in response.iter_content(65536):
                if len(data) + len(block) > limit or time.monotonic() - start > 24:
                    raise ValueError("下载文件太大或超时")
                data.extend(block)
            return bytes(data)
    raise ValueError("图源不可用")


def image_type(data):
    for sig, ext in [(b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif")]:
        if data.startswith(sig):
            return ext
    raise ValueError("请使用 PNG、JPEG 或 GIF 格式图片")


def validate(data):
    if not data or len(data) > 16 * MIB:
        raise ValueError("无效图片")
    ext = image_type(data)
    with FITZ_LOCK, fitz.open(stream=data, filetype=ext) as doc:
        w, h = doc[0].rect.width, doc[0].rect.height
        if min(w, h) < 45 or w * h > 80_000_000:
            raise ValueError("图片尺寸不适合预览")


def _ids(p):
    # Match only exact DOI or arXiv identifiers, not fuzzy paper titles.
    for url in (p.get("url"), p.get("sourceUrl")):
        if url and (m := re.match(r"https?://(?:dx\.)?doi\.org/([^?#]+)", url, re.I)):
            yield "doi:" + m[1].rstrip("/").lower()
    if p.get("doi"):
        yield "doi:" + p["doi"].lower()
    for raw in (p.get("url"), p.get("sourceUrl"), p.get("doi"), p.get("arxiv_id")):
        if raw and (m := re.fullmatch(r"(?:https?://arxiv.org/(?:abs|pdf)/|10\.48550/arxiv\.)?(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?", raw, re.I)):
            yield "arxiv:" + m[1]


class Pictures:
    def __init__(self, home: Path, project: Path):
        self.project = project
        self.folder = home / "pictures"
        self.pdfs = paper_files.PdfCache(home)
        self.regions = {}
        self.sources = {}
        self.failures = {}
        self.slots = threading.BoundedSemaphore(3)
        self.locks = [threading.Lock() for _ in range(64)]

    def catalog(self, papers, articles, *, resolve_doi=False):
        """Add public metadata for candidate pictures without any network calls."""
        known = {k: article for article in articles for k in _ids(article)}
        sources = {}
        for p in papers:
            p["pictures"] = []

            def add(kind, url, label, caption="", note="", folder="", stamp=""):
                key = hashlib.sha256(f"{p['uid']}\n{kind}\n{folder}\n{url}\n{stamp}".encode()).hexdigest()
                if key in sources:
                    return
                item = dict(key=key, label=label, kind=kind, caption=caption, note=note)
                p["pictures"].append(item)
                sources[key] = (p["uid"], item, url, folder)
                return key

            old = next((known[k] for k in _ids(p) if k in known), None)
            if old:
                for alt, name in IMAGE.findall(old["body"]):
                    if name not in old["assets"] or name == old["cover"]:
                        continue
                    path = library.image_path(self.project, old["folder"], name)
                    add("local", name, "文库配图", alt, folder=old["folder"], stamp=path.stat().st_mtime_ns)
            for fig in p.get("figures") or []:
                url = fig.get("url") or ""
                if allowed(url, IMAGE_HOSTS) and "/elements/" not in url.lower():
                    add("image", url, "原文配图", fig.get("caption") or "", fig.get("note") or "")
            url = paper_files.direct(p)
            doi = (p.get("doi") or "").lower()
            if not allowed(url, PDF_HOSTS):
                url = ""
            if not old and (url or (resolve_doi and doi)):
                if url:
                    p["pdf_url"] = url
                p["pdfKey"] = self.pdfs.register(p, url)
                if doi in paper_files.VERIFIED:
                    for index, (num, page, _, note) in enumerate(paper_files.VERIFIED[doi][2]):
                        label = f"原文图 {num} · 第 {page} 页" if num else "论文首页"
                        key = add("region", url, label, note, note, stamp=str(num))
                        self.regions[key] = (doi, index)
                add("pdf" if url else "lookup", url, "PDF 预览")
                for item in p["pictures"]:
                    if item["kind"] in ("pdf", "region", "lookup"):
                        item["pdfKey"] = p["pdfKey"]
        self.sources = sources

    def cached(self, key):
        if key not in self.sources:
            raise ValueError("配图不存在")
        path = self.folder / key
        if not path.is_file():
            raise ValueError("配图尚未加载")
        # One atomic file keeps the PDF page label tied to the correct picture.
        with path.open("rb") as f:
            label = f.readline(120).decode().strip()
            data = f.read()
        return data, label

    def load(self, key):
        if key not in self.sources:
            raise ValueError("配图不存在")
        _, item, url, folder = self.sources[key]
        with self.locks[int(key[:2], 16) % len(self.locks)]:
            if (self.folder / key).is_file():
                return self.cached(key)
            if self.failures.get(key, 0) > time.monotonic():
                raise ValueError("暂时无法获取配图")
            label = item["label"]
            try:
                if folder:
                    data = library.image_path(self.project, folder, url).read_bytes()
                else:
                    with self.slots:
                        if item.get("pdfKey"):
                            data = self.pdfs.get(item["pdfKey"]).read_bytes()
                            if key in self.regions:
                                data = paper_files.extract_region(data, *self.regions[key])
                            else:
                                data, label = preview(data)
                        else:
                            data = download(url, False)
                validate(data)
                self.folder.mkdir(exist_ok=True)
                temp = self.folder / (key + ".tmp")
                temp.write_bytes((label + "\n").encode() + data)
                temp.replace(self.folder / key)
                self.failures.pop(key, None)
                return data, label
            except Exception:
                self.failures[key] = time.monotonic() + 90
                raise ValueError("暂时无法获取配图，可导入论文 PDF") from None
