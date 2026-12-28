"""Public paper sources and verified PDF regions. Never accept URLs from a client."""
import hashlib
import re
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote

import fitz
import requests

from .paper_pdf import FITZ_LOCK, _render

# Exact DOI, edition fingerprint, then page and crop rectangle in PDF points.
VERIFIED = {
    "10.14778/3860016.3860027": (
        "https://www.vldb.org/pvldb/vol20/p609-tong.pdf",
        "c2828d19a8c5240cc4caf506b90f8b72974cb2514e3b303cf5f9bcb5e32d7bb2",
        [
            (2, 3, (48, 76, 564, 210), "GeoSQLForge从空间表整理、数据库构建到生成SQL、自然语言和偏好数据的流程"),
            (0, 1, (45, 0, 567, 240), "论文首页"),
            (3, 4, (314, 76, 564, 219), "依据表间关系采样并构建数据库的示例"),
            (4, 8, (51, 197, 299, 325), "GeoSQL-Synth中各难度级别的空间查询模式分布"),
            (6, 10, (312, 77, 565, 257), "移除不同组件后的实验结果"),
            (7, 11, (49, 77, 298, 283), "训练数据规模与空间文本转SQL任务表现的关系"),
            (1, 2, (49, 78, 300, 299), "现有方法与GeoSQLForge的数据合成流程对比"),
            (5, 10, (48, 77, 300, 221), "模型规模与执行准确率的关系"),
        ],
    ),
}


def direct(paper):
    doi = (paper.get("doi") or "").lower()
    if doi in VERIFIED:
        return VERIFIED[doi][0]
    if paper.get("pdf_url"):
        return paper["pdf_url"]
    for ref in (paper.get("arxiv_id"), doi, paper.get("url")):
        match = re.fullmatch(r"(?:https://arxiv\.org/(?:abs|pdf)/|10\.48550/arxiv\.)?(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?", ref or "", re.I)
        if match:
            return "https://arxiv.org/pdf/" + match[1]
    if re.fullmatch(r"10\.1038/s[\w-]+", doi):
        return "https://www.nature.com/articles/" + doi.split("/")[1] + ".pdf"
    return ""


def candidates(doi):
    if not re.fullmatch(r"10\.\d{4,9}/[^\s?#]{1,180}", doi):
        return
    url = "https://api.openalex.org/works/doi:" + quote(doi, safe="/")
    response = requests.get(url, params={"select": "doi,locations"}, timeout=(3, 5), allow_redirects=False)
    if response.status_code == 200:
        data = response.json()
        if (data.get("doi") or "").lower() == "https://doi.org/" + doi.lower():
            for loc in data.get("locations") or []:
                if loc.get("is_oa") and loc.get("pdf_url"):
                    yield loc["pdf_url"]


class PdfCache:
    def __init__(self, home):
        self.folder = home / "paper-pdfs"
        self.records = {}
        self.locks = [threading.Lock() for _ in range(32)]
        self.failures = {}

    def register(self, paper, url):
        doi = (paper.get("doi") or "").lower()
        key = hashlib.sha256((url or "doi:" + doi).encode()).hexdigest()
        self.records[key] = (url, doi)
        return key

    def get(self, key, *, cached_only=False):
        from .paper_images import allowed, download, PDF_HOSTS
        if not isinstance(key, str) or key not in self.records:
            raise ValueError("没有可用的论文文件")
        path = self.folder / (key + ".pdf")
        url, doi = self.records[key]
        with self.locks[int(key[:2], 16) % len(self.locks)]:
            if path.is_file() and not path.is_symlink():
                return path
            if cached_only or self.failures.get(key, 0) > time.monotonic():
                raise ValueError("没有已下载的 PDF")
            self.failures[key] = time.monotonic() + 120
            try:
                urls = iter([url]) if url else candidates(doi)
                for candidate in urls:
                    if not allowed(candidate, PDF_HOSTS):
                        continue
                    raw = download(candidate, True)
                    if not raw.startswith(b"%PDF-"):
                        break
                    with FITZ_LOCK, fitz.open(stream=raw, filetype="pdf") as pdf:
                        if not pdf.page_count or pdf.needs_pass:
                            break
                    self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
                        pending = Path(tmp) / "paper.pdf"
                        pending.write_bytes(raw)
                        pending.replace(path)
                    self.failures.pop(key, None)
                    return path
            except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                pass
            raise ValueError("未能下载公开 PDF，请通过论文链接查看原文。")


def extract_region(data, doi, index):
    _, fingerprint, regions = VERIFIED[doi]
    if hashlib.sha256(data).hexdigest() != fingerprint:
        raise ValueError("论文版本已变化，请重新核对图号")
    _, page, box, _ = regions[index]
    with FITZ_LOCK, fitz.open(stream=data, filetype="pdf") as doc:
        return _render(doc[page - 1], fitz.Rect(box))
