"""Build the Pages studio from a fixed list of assets and a separate encrypted catalog."""
import argparse
import base64
import hashlib
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fitz

from . import paper_images, paper_pdf, studio_publish, vault
from .util import ROOT

STATIC = ROOT / "studio"
FILES = ("mark.svg", "studio.css", "studio.js", "art.js", "pages-layout.js", "pages.js", "index.html")
RECENT = 30
# Budget includes data URL headers and base64 expansion, before envelope encryption.
IMAGE_BUDGET = 5_000_000
# The existing downloader also bounds the duration of each outstanding request.
START_WINDOW_SECONDS = 35


def _thumbnail(data):
    """Render a new, bounded raster without copying source metadata or raw PDF bytes."""
    paper_images.validate(data)
    ext = paper_images.image_type(data)
    with paper_pdf.FITZ_LOCK, fitz.open(stream=data, filetype=ext) as doc:
        page = doc[0]
        for size, quality in ((1360, 87), (1100, 78), (850, 70), (650, 63), (420, 55)):
            scale = min(1.5, size / max(page.rect.width, page.rect.height))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
            # Diagrams with flat colors and labels are often smaller losslessly.
            for fmt in (("png", "jpeg") if size == 1360 else ("jpeg",)):
                raw = pix.tobytes(fmt, jpg_quality=quality)
                if 32 + 4 * ((len(raw) + 2) // 3) <= IMAGE_BUDGET // RECENT:
                    return f"data:image/{fmt};base64," + base64.b64encode(raw).decode("ascii")
    raise ValueError("预览图超出大小限制")


def _extra_preview(picture, deadline):
    if time.monotonic() >= deadline:
        return None
    try:
        return _thumbnail(paper_images.download(picture["url"], pdf=False))
    except Exception:
        return None


def _first_preview(paper, deadline):
    """Only sanitized catalog links are candidates. Never consult the local studio cache."""
    for picture in paper["pictures"]:
        if time.monotonic() >= deadline:
            return None
        try:
            src = _thumbnail(paper_images.download(picture["url"], pdf=False))
            return {**picture, "src": src}
        except Exception:
            # Unavailable paper assets should not prevent the catalog from being built.
            continue
    url = paper.get("pdf_url") or ""
    if not paper_images.allowed(url, paper_images.PDF_HOSTS) or time.monotonic() >= deadline:
        return None
    try:
        data, label = paper_pdf.preview(paper_images.download(url, pdf=True))
        key = hashlib.sha256(f"{paper['uid']}\npdf\n\n{url}\n".encode()).hexdigest()
        return {"key": key, "kind": "image", "label": label, "caption": label,
                "note": "", "url": "", "src": _thumbnail(data)}
    except Exception:
        return None


def embed_previews(papers):
    """Promote the first working image, retaining the other public links in their original order."""
    newest = sorted(papers, key=lambda p: p.get("date", ""), reverse=True)[:RECENT]
    deadline = time.monotonic() + START_WINDOW_SECONDS
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [(p, pool.submit(_first_preview, p, deadline)) for p in newest]
        count = 0
        untried = []
        for paper, job in jobs:
            preview = job.result()
            if preview:
                index = next((i for i, pic in enumerate(paper["pictures"]) if pic["key"] == preview["key"]), None)
                if index is not None:
                    # Only later links are untried. Give every paper a first image before extras.
                    untried.extend(paper["pictures"][index + 1:])
                rest = [pic for pic in paper["pictures"] if pic["key"] != preview["key"]]
                paper["pictures"] = [preview, *rest]
                count += 1
        remaining = IMAGE_BUDGET - sum(len(pic.get("src", "")) for p in newest for pic in p["pictures"])
        more = [(pic, pool.submit(_extra_preview, pic, deadline)) for pic in untried if remaining > 0]
        for pic, job in more:
            src = job.result()
            if src and len(src) <= remaining:
                pic["src"] = src
                remaining -= len(src)
    print(f"已内嵌 {count}/{len(newest)} 篇论文的预览图。")


def build(out: Path, *, offline=False):
    """Only stage files known to be public. Never populate the bundle from a recursive copy."""
    if out.is_symlink() or out.resolve().is_relative_to(vault.DATA.resolve()):
        raise ValueError("工作台输出路径无效。")
    permitted = {*FILES, "catalog.json"}
    if out.exists() and (not out.is_dir() or any(
            p.name not in permitted or p.is_symlink() or not p.is_file() for p in out.iterdir())):
        raise ValueError("工作台输出目录含其他文件，请使用独立的空目录或已有的工作台目录。")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp)
        for name in FILES:
            source = STATIC / name
            if source.is_symlink() or not source.is_file():
                raise ValueError(f"缺少工作台静态文件 {name}。")
            content = source.read_bytes()
            if name == "index.html":
                if b"__SESSION__" not in content:
                    raise ValueError("工作台 HTML 缺少会话标记。")
                content = content.replace(b"__SESSION__", b"pages")
            (stage / name).write_bytes(content)
        total = studio_publish.publish(stage / "catalog.json", prepare_papers=None if offline else embed_previews)
        out.mkdir(exist_ok=True)
        for name in (*FILES, "catalog.json"):
            (stage / name).replace(out / name)
    return total


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成 GitHub Pages 团队工作台文件，不上传。")
    parser.add_argument("--offline", action="store_true", help="离线构建，只保留经校验的原图链接。")
    parser.add_argument("--out", type=Path, default=ROOT / "web" / "studio", help="工作台输出目录")
    args = parser.parse_args(argv)
    try:
        count = build(args.out, offline=args.offline)
    except ValueError as exc:
        parser.error(str(exc))
    except OSError:
        parser.error("无法读写工作台文件，请检查目录及权限。")
    print(f"已生成工作台及 {count} 篇论文的加密目录。")


if __name__ == "__main__":
    main()
