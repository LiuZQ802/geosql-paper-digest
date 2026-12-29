"""Single worker, one serial task per host. Share cache and cooldown across restarts."""
import hashlib
import json
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests


def retry_seconds(value):
    try:
        return max(0, int(value))
    except (ValueError, TypeError):
        try:
            return max(0, int((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()) + 1)
        except (ValueError, TypeError, OverflowError):
            return 0


def write(path, body):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(body)
    tmp.replace(path)


class PublicHTTP:
    def __init__(self, folder):
        self.folder = folder
        folder.mkdir(exist_ok=True)
        self.last = {}

    def cooldown(self, url):
        path = self.folder / (urlsplit(url).hostname + ".pause")
        return float(path.read_text()) if path.exists() else 0

    def get(self, url):
        host = urlsplit(url).hostname
        if self.cooldown(url) > time.time():
            raise ValueError("同站冷却中")
        cache = self.folder / hashlib.sha256(url.encode()).hexdigest()
        info = cache.with_suffix(".json")
        headers = {"User-Agent": "GeoBrief/1.0 (academic bulletin monitor)"}
        if info.exists() and cache.exists():
            headers.update(json.loads(info.read_text("utf8")))
        wait = self.last.get(host, 0) + 4 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last[host] = time.monotonic()
        with requests.get(url, timeout=(5, 10), stream=True, allow_redirects=False, headers=headers) as r:
            if r.status_code == 304 and cache.exists():
                return cache.read_bytes()
            if r.status_code in (401, 403, 429, 503):
                delay = {401: 86400, 403: 86400, 429: 3600, 503: 1800}[r.status_code]
                until = time.time() + max(delay, retry_seconds(r.headers.get("Retry-After")))
                write(self.folder / (host + ".pause"), str(until).encode())
            if r.status_code != 200:
                raise ValueError("HTTP " + str(r.status_code))
            body = bytearray()
            start = time.monotonic()
            for part in r.iter_content(65536):
                body.extend(part)
                if len(body) > 5_000_000 or time.monotonic() - start > 25:
                    raise ValueError("下载超限")
            tags = {h: r.headers[name] for h, name in (("If-None-Match", "ETag"),
                    ("If-Modified-Since", "Last-Modified")) if r.headers.get(name)}
            if tags:
                write(cache, body)
            if tags or info.exists():
                write(info, json.dumps(tags).encode())
            return bytes(body)
