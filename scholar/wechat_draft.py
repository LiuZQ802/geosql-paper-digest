"""Send one reviewed article to the WeChat draft box. Never publish or mass-send."""
import json
import os
import re
from collections.abc import Callable
from threading import Lock
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup, Comment

API = "https://api.weixin.qq.com/cgi-bin/"
_STEPS = {
    "stable_token": "获取凭据", "media/uploadimg": "上传正文图",
    "material/add_material": "上传封面", "draft/add": "创建草稿",
}
_ERRORS = {
    40001: "请检查 AppSecret 和账号配置", 40007: "请检查永久封面素材 ID",
    40009: "请压缩图片后重试", 40013: "请检查 AppID", 40125: "请检查 AppSecret",
    40164: "请将当前出口 IP 加入微信 API 白名单", 42001: "接口凭据已过期",
    45002: "请精简正文或样式", 45003: "请缩短标题，建议在 32 字以内",
    45004: "请缩短摘要", 45005: "请缩短原文链接",
    45009: "接口调用已达限额", 45110: "请缩短作者署名",
    48001: "请确认账号具备相应接口权限", 89503: "请让公众号管理员确认 IP 授权",
}
_TAGS = set("section div p span em i b strong h1 h2 h3 img a br ul ol li hr blockquote code sub sup".split())
_STYLE = re.compile(
    r"(?:color|background(?:-color)?|font-(?:size|weight|style|family)|letter-spacing|line-height|"
    r"text-(?:align|indent|decoration)|display|vertical-align|word-break|overflow-wrap|white-space|"
    r"(?:max-|min-)?(?:width|height)|border-radius|(?:border|margin|padding)(?:-top|-right|-bottom|-left)?)"
    r"\s*:\s*(?:[\w#.% ,'\"-]+|rgba?\([\d.,% ]+\))", re.I
)
_IMAGE_LOCK = Lock()  # Keep concurrent uploads out of PyMuPDF at the same time.


def configured() -> bool:
    return all(os.getenv(k, "").strip() for k in ("WECHAT_APP_ID", "WECHAT_APP_SECRET"))


def _post(endpoint, field, **kwargs):
    # Neither URLs with tokens nor server-provided errors belong in browser responses.
    step = _STEPS[endpoint]
    try:
        response = requests.post(API + endpoint, timeout=(8, 45), allow_redirects=False, **kwargs)
        if response.status_code != 200:
            raise ValueError
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError
        code = int(data.get("errcode", 0))
        value = data.get(field)
        if not code and (not isinstance(value, str) or not value.strip()):
            raise ValueError
    except (requests.RequestException, ValueError, TypeError, OverflowError):
        note = "请先到微信草稿箱核对，避免重复提交" if endpoint == "draft/add" else "请检查网络后重试"
        raise ValueError(f"微信{step}未收到有效响应，{note}") from None
    if code:
        raise ValueError(f"微信{step}失败（{code}），" + _ERRORS.get(code, "请在微信开发者平台核对错误码"))
    return value.strip()


def _http(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                and not re.search(r"[\s\x00-\x1f\\]", url))
    except ValueError:
        return False


def _check_length(body):
    if len(str(body)) >= 20_000:
        raise ValueError("排版后的正文需少于 2 万字符，请精简正文或样式")


def _body(html):
    if not isinstance(html, str) or not html.strip():
        raise ValueError("请填写正文")
    soup = BeautifulSoup(html, "html.parser")
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for tag in soup.find_all(True):
        if tag.name not in _TAGS:
            raise ValueError("正文含不支持的标签，请使用工作台模板重新排版")
        attrs, tag.attrs = tag.attrs, {}
        style = ";".join(rule.strip() for rule in attrs.get("style", "").split(";")
                         if _STYLE.fullmatch(rule.strip()))
        if style:
            tag["style"] = style
        if tag.name == "img":
            tag["src"] = attrs.get("src", "")
            tag["alt"] = attrs.get("alt", "")
        if tag.name == "a" and _http(attrs.get("href", "")):
            tag["href"] = attrs["href"]
    if not soup.get_text(strip=True) and not soup.img:
        raise ValueError("请填写正文")
    _check_length(soup)
    return soup


def _image(path, load_image, *, inline):
    if not re.fullmatch(r"(?:[\w-]+/)*[\w() -][\w(). -]*\.(?:jpe?g|png)", path, re.I):
        raise ValueError("微信提交仅支持稿件内的本地 PNG 或 JPEG 图片，动图请到公众号后台手动添加")
    try:
        raw = load_image(path)
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            ext, mime = "png", "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            ext, mime = "jpg", "image/jpeg"
        else:
            raise ValueError
        if len(raw) < (1_000_000 if inline else 10_000_000):
            return f"image.{ext}", raw, mime
        # Only the uploaded copy is resized. A white page keeps transparent charts legible.
        import fitz
        with _IMAGE_LOCK, fitz.open(stream=raw, filetype=ext) as doc:
            page = doc[0]
            for width, quality in ((2400, 92), (1800, 85), (1280, 80), (960, 75)):
                scale = min(2, width / max(page.rect.width, page.rect.height))
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                image = pix.tobytes("jpg", jpg_quality=quality)
                if len(image) < 1_000_000:
                    return "image.jpg", image, "image/jpeg"
    except Exception:
        raise ValueError(f"无法读取或处理图片 {path}，请检查文件或重新上传") from None
    raise ValueError(f"图片 {path} 过大，请先压缩再提交")


def submit(draft: dict, html: str, load_image: Callable[[str], bytes]) -> str:
    """Create a single draft. load_image must be scoped to the current article's assets."""
    if not configured():
        raise ValueError("请在本机配置 WECHAT_APP_ID 和 WECHAT_APP_SECRET 后重启工作台")
    if not isinstance(draft, dict):
        raise ValueError("草稿格式有误")

    def field(key):
        value = draft.get(key) or ""
        if not isinstance(value, str):
            raise ValueError("草稿字段格式有误")
        return value.strip()

    title, digest, author = field("title"), field("summary"), field("author")
    source, cover = field("sourceUrl"), field("cover")
    thumb_id = os.getenv("WECHAT_THUMB_MEDIA_ID", "").strip()
    if not title:
        raise ValueError("请填写标题")
    for name, value, limit in (("标题", title, 64), ("作者", author, 16), ("摘要", digest, 120)):
        if len(value) > limit:
            raise ValueError(f"{name}共 {len(value)} 字，请缩短到 {limit} 字以内")
    if source and (not _http(source) or len(source.encode()) > 1024):
        raise ValueError("请输入有效的 HTTP 或 HTTPS 原文链接，长度不超过 1 KB")
    if not (cover or thumb_id):
        raise ValueError("请选择封面，或配置 WECHAT_THUMB_MEDIA_ID 指向永久图片素材")

    # Finish local checks before the first network request. No automatic retries on writes.
    body = _body(html)
    paths = dict.fromkeys(img["src"] for img in body.find_all("img"))
    images = {path: _image(path, load_image, inline=True) for path in paths}
    if cover:
        thumb = images.get(cover) or _image(cover, load_image, inline=False)
    token = _post("stable_token", "access_token", json={
        "grant_type": "client_credential", "force_refresh": False,
        "appid": os.environ["WECHAT_APP_ID"].strip(), "secret": os.environ["WECHAT_APP_SECRET"].strip(),
    })
    params = {"access_token": token}
    urls = {}
    for path, media in images.items():
        url = _post("media/uploadimg", "url", params=params, files={"media": media})
        if not _http(url):
            raise ValueError("微信返回的正文图片地址无效")
        urls[path] = url
    for img in body.find_all("img"):
        img["src"] = urls[img["src"]]
    _check_length(body)
    if cover:
        thumb_id = _post("material/add_material", "media_id", params={**params, "type": "image"},
                         files={"media": thumb})
    article = {"article_type": "news", "title": title, "content": str(body), "thumb_media_id": thumb_id}
    for key, value in (("author", author), ("digest", digest), ("content_source_url", source)):
        if value:
            article[key] = value
    return _post("draft/add", "media_id", params=params,
                 headers={"Content-Type": "application/json; charset=utf-8"},
                 data=json.dumps({"articles": [article]}, ensure_ascii=False).encode("utf-8"))
