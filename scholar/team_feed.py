"""Read-only shared paper feed for the account server, separate from all user drafts."""
import base64
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import requests

from . import paper_images, server_seal, studio
from .paper_images import Pictures

FEED_URL = "https://liuzq802.github.io/geosql-paper-digest/feeds/geobrief-v1.json"
TTL = 300
COOLDOWN = 30
_commit_lock = threading.Lock()


@contextmanager
def _commit(home):
    # Multiple server workers can finish their downloads in a different order.
    with _commit_lock:
        if os.name == "posix":
            import fcntl
            with (home / ".feed.lock").open("a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield
        else:
            yield


def _atomic(path, data):
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder) / "pending"
        temp.write_bytes(data)
        temp.replace(path)


def _preview(pictures, key, pic):
    """Only write a key recomputed by Pictures from a sanitized paper and URL."""
    _, item, url, _ = pictures.sources[key]
    if pic.get("key") != key or pic.get("url") != ("" if item["kind"] == "pdf" else url):
        return False
    header, _, encoded = pic["src"].partition(",")
    ext = {"data:image/jpeg;base64": "jpg", "data:image/png;base64": "png"}.get(header)
    if not ext or len(encoded) > 256 * 1024:
        return False
    data = base64.b64decode(encoded, validate=True)
    if paper_images.image_type(data) != ext:
        return False
    paper_images.validate(data)
    label = pic.get("label")
    if not isinstance(label, str) or not label.isprintable() or not 0 < len(label.encode()) < 110:
        label = item["label"]
    pictures.folder.mkdir(mode=0o700, exist_ok=True)
    path = pictures.folder / key
    if not path.exists():  # Keep any full-resolution source already fetched.
        _atomic(path, label.encode() + b"\n" + data)
    return True


def _rank(papers):
    return max((p.get("date") or "" for p in papers.values()), default=""), len(papers)


class TeamFeed:
    def __init__(self, home: Path, catalog_loader=None, *, background=False):
        self.home = Path(home)
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cache = self.home / "feed.json"
        self.loader = catalog_loader
        self.background = background and catalog_loader is None
        self._worker = None
        self.lock = threading.Lock()
        self._key = None
        self._reset()

    def _reset(self):
        self.papers = {}
        self.pictures = Pictures(self.home, self.home)
        self.notice = ""
        self._stamp = None
        self._expires = self._manual = float("-inf")

    def _credential(self):
        if self.loader is not None:
            return None
        try:
            stat = (self.home / server_seal.PRIVATE_FILE).lstat()
            return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_mode
        except FileNotFoundError:
            # Only installations that have not provisioned a key may read the legacy feed.
            return os.getenv("STUDIO_SERVER_KEY")
        except OSError:
            return None

    def _decode(self, raw, embedded):
        password = self._key if isinstance(self._key, str) else server_seal.unwrap(self.home, raw)
        return studio.team_papers(raw, password, embedded=embedded)

    def _install(self, records, embedded):
        papers = {p["uid"]: dict(p) for p in records}
        if _rank(papers) < _rank(self.papers):
            return False
        pictures = Pictures(self.home, self.home)
        pictures.catalog(papers.values(), [], resolve_doi=True)
        for paper in papers.values():
            ready, pending = [], []
            for item in paper["pictures"]:
                key = item["key"]
                try:
                    if key in embedded and _preview(pictures, key, embedded[key]):
                        # The UI prefers ready images. Keep the PDF source type for re-extraction.
                        ready.append({**item, "kind": "image"})
                        continue
                except (ValueError, TypeError, OSError, RuntimeError):
                    pass  # A bad thumbnail must not make the paper unavailable.
                pending.append(item)
            paper["pictures"] = ready + pending
        self.papers, self.pictures = papers, pictures
        return True

    def _read_cache(self):
        try:
            stat = self.cache.stat()
            stamp = stat.st_mtime_ns, stat.st_size, stat.st_ino
            if stamp == self._stamp or stat.st_size > studio.CATALOG_LIMIT or self.cache.is_symlink():
                return False
            embedded = {}
            records = self._decode(self.cache.read_bytes(), embedded)
            self._stamp = stamp
            return self._install(records, embedded)
        except (ValueError, OSError, TypeError, KeyError):
            return False

    def _sync(self, refresh):
        if self.loader is not None:
            if not self._install(self.loader(), {}):
                raise ValueError()
            return ""
        if not self._key:
            return "服务器尚未配置团队论文库密钥，请联系管理员。"
        # A provisioned feed must be immediately usable, even on an offline first boot.
        if self._read_cache() and not refresh:
            return ""
        return self._accept(studio.download_catalog(FEED_URL))

    def _accept(self, raw):
        embedded = {}
        records = self._decode(raw, embedded)
        with _commit(self.home):
            self._read_cache()  # Check again after waiting for the network or another worker.
            if not self._install(records, embedded):
                return "远端论文库较旧，已保留服务器上的较新版本。"
            try:
                _atomic(self.cache, raw)
                stat = self.cache.stat()
                self._stamp = stat.st_mtime_ns, stat.st_size, stat.st_ino
            except OSError:
                return "论文已加载，但无法写入离线缓存，请联系管理员。"
        return ""

    def _update(self, key):
        # Download outside the reader lock. Never install across credential changes.
        try:
            raw = studio.download_catalog(FEED_URL)
            with self.lock:
                if key == self._key == self._credential():
                    self.notice = self._accept(raw)
        except (requests.RequestException, OSError, ValueError, TypeError, KeyError):
            with self.lock:
                if key == self._key:
                    self.notice = "团队论文库暂时无法更新，正在使用已验证的缓存。"
        finally:
            with self.lock:
                if key == self._key:
                    self._expires = time.monotonic() + (COOLDOWN if self.notice else TTL)
                self._worker = None

    def get(self, refresh=False):
        result = self._get(refresh)
        if isinstance(result, threading.Thread):
            # Only the user who clicked refresh waits, never holding the reader lock.
            result.join()
            return self._get(False)
        return result

    def _get(self, refresh):
        with self.lock:
            key = self._credential()
            if key != self._key:
                self._reset()
                self._key = key
            now = time.monotonic()
            if self.background and self.papers:
                if not self._worker and (now >= self._expires or (refresh and now >= self._manual)):
                    self._worker = threading.Thread(target=self._update, args=(key,), daemon=True)
                    self._worker.start()
                if refresh and self._worker:
                    self._manual = now + COOLDOWN
                    return self._worker
                return self.papers, self.pictures, self.notice
            if now >= self._expires or (refresh and now >= self._manual):
                try:
                    self.notice = self._sync(refresh)
                except (requests.RequestException, OSError, ValueError, TypeError, KeyError):
                    self.notice = ("团队论文库暂时无法更新，正在使用已验证的缓存。" if self.papers else
                                   "无法读取团队论文库，请联系管理员检查网络或密钥。仍可编辑本人的草稿。")
                now = time.monotonic()
                self._expires = now + (COOLDOWN if self.notice else TTL)
                if refresh:
                    self._manual = now + COOLDOWN
            return self.papers, self.pictures, self.notice
