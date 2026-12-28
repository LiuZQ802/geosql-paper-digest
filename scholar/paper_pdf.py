"""Render a source figure or the title area of a PDF, without network access."""
import math
import re

import fitz

from .wechat_draft import _IMAGE_LOCK as FITZ_LOCK


_CAPTION = re.compile(r"^\s*(?:fig(?:ure)?\.?|图)\s*[A-Z]?\d+(?:[.:：、\s]|$)", re.I)
_FRONT = re.compile(r"to cite this article|submit your article to this journal|view related articles", re.I)


def _large(rect, page):
    return (rect.width >= page.width * .24 and rect.height >= page.height * .075
            and .38 <= rect.width / rect.height <= 6 and rect.get_area() < page.get_area() * .72)


def _figure(page):
    """Group tiles and vector paths above the first matching caption in its column."""
    bounds = page.rect
    blocks = page.get_text("blocks")
    graphics = []
    for kind, box in page.get_bboxlog():
        if kind not in ("fill-image", "fill-path", "stroke-path"):
            continue
        r = fitz.Rect(box) & bounds
        # Running headers can contain small publisher marks close to a figure.
        if r.y1 < bounds.height * .06 and r.height < 18:
            continue
        if r.width >= 1 and r.height >= 1 and r.get_area() < .72 * bounds.get_area():
            graphics.append((r, kind))
    graphics.sort(key=lambda item: -item[0].y1)
    for x0, y0, x1, _, text, *_ in blocks:
        if not _CAPTION.match(text):
            continue
        mid = bounds.width / 2
        left = mid if x0 > mid else 0
        right = mid if x1 < mid else bounds.width
        region = fitz.Rect()
        count = 0
        has_image = False
        for r, kind in graphics:
            if r.y1 > y0 + 4 or r.x1 < left or r.x0 > right:
                continue
            if r.y1 < (region.y0 if count else y0) - 30:
                break
            region |= r
            count += 1
            has_image |= kind == "fill-image"
        if not _large(region, bounds) or (not has_image and count < 4):
            continue
        # Keep labels at the edges of plots. Do not cross into another column.
        for a, b, c, d, *_ in blocks:
            if (a >= left - 3 and c <= right + 3 and b >= region.y0 - 16
                    and d <= y0 and c > region.x0 - 16 and a < region.x1 + 16):
                region |= fitz.Rect(a, b, c, d)
        region.y1 = y0 - 1
        return (region + (-4, -4, 4, 0)) & bounds, True

    # Uncaptioned images need stronger size evidence to exclude logos and icons.
    standalone = [r for r, kind in graphics if kind == "fill-image" and _large(r, bounds)
                  and r.get_area() >= .085 * bounds.get_area()]
    return max(standalone, key=lambda r: r.get_area(), default=None), False


def _render(page, region):
    if region.is_empty or region.is_infinite or min(region.width, region.height) < 12:
        raise ValueError("论文页面范围无效")
    # The rasterizer rounds each edge outward to the nearest whole pixel.
    scale = min(5, 1598 / max(region.width, region.height))
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("论文页面尺寸无效")
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=region, alpha=False, annots=False)
    return pix.tobytes("png")


def preview(pdf: bytes) -> tuple[bytes, str]:
    """Return a PNG and a descriptive source label, or raise ValueError on unreadable input."""
    if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-") or len(pdf) > 48 * 1024 * 1024:
        raise ValueError("PDF 格式无效或文件超过 48 MB")
    try:
        with FITZ_LOCK, fitz.open(stream=pdf, filetype="pdf") as doc:
            if not doc.page_count or doc.needs_pass:
                raise ValueError("无法预览空文档或加密 PDF")
            first = int(doc.page_count > 1 and bool(_FRONT.search(doc[0].get_text())))
            best = None
            for number in range(first, min(doc.page_count, 8)):
                page = doc[number]
                if page.rotation:
                    continue
                rect, captioned = _figure(page)
                if rect is None:
                    continue
                rank = (captioned, rect.get_area() / page.rect.get_area())
                if best is None or rank > best[0]:
                    best = rank, number, rect
                if captioned and rank[1] >= .12:
                    break
            if best is not None:
                _, number, rect = best
                return _render(doc[number], rect), f"原文图 · 第 {number + 1} 页"
            page = doc[first]
            rect = page.rect
            rect.y1 *= .58
            label = "论文首页" if not first else "论文首页 · 第 2 页"
            return _render(page, rect), label
    except Exception as exc:
        raise ValueError("无法从 PDF 提取论文预览") from exc
