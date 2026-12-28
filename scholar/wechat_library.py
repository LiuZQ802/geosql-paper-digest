"""只读连接日报、网页上传记录，以及 wechat-paper-digest 的本地输出。"""
import datetime as dt
import hashlib
import json
import re
import stat
from pathlib import Path

from cryptography.exceptions import InvalidTag

from . import vault
from .util import log

_CONFLICT = re.compile(r"<<<<<<< [^\n]*\n(.+?)\n=======\n(.+?)\n>>>>>>> [^\n]*\n?", re.S)
_BEIJING = dt.timezone(dt.timedelta(hours=8))


def _decode(text):
    record = json.loads(text)
    if isinstance(record, dict) and record.get("v") == 1 and "ct" in record:
        if not vault.META.is_file() or not vault.enabled():
            raise ValueError("读取加密日报需要原有的 vault.json 和 SITE_PASSWORD。")
        return vault.decrypt_blob(record)
    return record


def _records(path):
    """兼容整份密文发生 Git 冲突的文件。两个版本分别验证，绝不改写源文件。"""
    try:
        # vault.key() 在缺少元数据时会创建新密钥，读库时禁止这种副作用。
        if vault.META.is_file():
            record = vault.load(path, None)
            if isinstance(record, dict):
                yield record
                return
        text = path.read_text(encoding="utf-8-sig")
        conflict = _CONFLICT.fullmatch(text)
        for raw in conflict.groups() if conflict else [text]:
            try:
                record = _decode(raw)
                if isinstance(record, dict):
                    yield record
                else:
                    log("跳过格式有误的记录", path.name)
            except (json.JSONDecodeError, InvalidTag, KeyError):
                log("跳过无法解析的记录", path.name)
    except SystemExit as exc:
        raise ValueError("请检查 .env.local 里的 SITE_PASSWORD 与日报密码是否一致。") from exc
    except (InvalidTag, OSError, UnicodeError, KeyError):
        log("跳过无法读取的文件", path.name)


def _date(value):
    try:
        timestamp = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return ""
    if timestamp.tzinfo:
        timestamp = timestamp.astimezone(_BEIJING)
    return timestamp.date().isoformat()


def _entries():
    for path in sorted((vault.DATA / "daily").glob("*.json")):
        for day in _records(path):
            date = _date(day.get("date")) or _date(path.stem)
            if not date or day.get("preview"):
                continue
            for kind in ("deep", "skim"):
                for paper in day.get(kind) or []:
                    if isinstance(paper, dict):
                        yield {**paper, "kind": kind, "date": date}
    for path in sorted((vault.DATA / "uploads").glob("*.json")):
        if path.name == "index.json":
            continue
        for item in _records(path):
            date = _date(item.get("submitted_at")) or _date(item.get("finished_at"))
            if date and item.get("status") == "done" and isinstance(item.get("paper"), dict):
                yield {**item["paper"], "kind": "upload", "date": date}


def _keys(paper):
    # 手动上传的 uid 由英文标题截断而来，纯中文及前缀相同的标题会碰撞。
    uid = str(paper.get("uid") or "").strip()
    if uid and not uid.startswith(("url:", "upload:")):
        yield uid
    for key in ("doi", "arxiv_id"):
        if paper.get(key):
            yield ("doi:" if key == "doi" else "arxiv:") + paper[key].strip().casefold()
    title = paper.get("title") or paper.get("title_zh")
    if title:
        normalized = "".join(c for c in title.casefold() if c.isalnum())
        if normalized:
            yield "title:" + hashlib.sha256(normalized.encode()).hexdigest()[:24]


def papers() -> list[dict]:
    """按收录日期倒序，合并重复项时保留最早的标识和已有的精读信息。"""
    index = vault.DATA / "index.json"
    tracks = next(_records(index), {}).get("tracks") if index.is_file() else []
    names = {t["id"]: t["name"] for t in tracks or []}
    grouped, aliases = {}, {}
    for item in sorted(_entries(), key=lambda p: p["date"]):
        ids = list(_keys(item))
        if not ids:
            continue
        keys = {s.casefold() for s in ids}
        matches = {aliases[k] for k in keys if k in aliases}
        # 一条记录可能同时补全了原来两条记录的 DOI 和 arXiv ID。
        uid = min(matches, key=lambda u: grouped[u][0]) if matches else ids[0]
        if uid not in grouped:
            grouped[uid] = (len(aliases), [], set())
        _, records, known = grouped[uid]
        for other in matches - {uid}:
            _, more, extra = grouped.pop(other)
            records.extend(more)
            known.update(extra)
        records.append(item)
        known.update(keys)
        aliases.update(dict.fromkeys(known, uid))

    results = []
    for uid, (_, records, _) in grouped.items():
        paper = max(records, key=lambda p: (p["date"], bool(p.get("digest")), p.get("score") or 0))
        merged = {**paper, "uid": uid}
        # 当期的评分和精读/速览归类保持不变，历史精读仅作补充材料。
        previous = max((p for p in records if p.get("digest")), key=lambda p: p["date"], default=None)
        if previous and not merged.get("digest"):
            merged.update(digest=previous["digest"], digestDate=previous["date"])
        for item in records:
            if item["kind"] == "upload":
                merged["kind"] = "upload"
            for key in ("doi", "arxiv_id", "url", "pdf_url", "code_url", "title_zh", "abstract_zh", "track", "figures"):
                if not merged.get(key) and item.get(key):
                    merged[key] = item[key]
        merged["trackName"] = names.get(merged.get("track") or "geosql", merged.get("track") or "GeoSQL")
        results.append(merged)
    return sorted(results, key=lambda p: (p["date"], p.get("score") or 0), reverse=True)


# 只接收项目的封面和 figures 目录下的普通图片，拒绝目录联接、符号链接、备用数据流。
_IMAGE = re.compile(r"(?:cover|figures/[\w-][\w. -]*)\.(?:png|jpe?g|gif|webp)", re.I)
_FOLDER = re.compile(r"[\w-][\w. -]*")


def _regular(path, directory=False):
    try:
        info = path.lstat()
    except (OSError, ValueError):
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if directory:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _article_folder(project, folder):
    if not _FOLDER.fullmatch(folder) or folder.endswith((".", " ")):
        return None
    output = project / "output"
    path = output / folder
    if _regular(output, True) and _regular(path, True) and _regular(path / "article.md"):
        return path
    return None


def image_path(project: Path, folder: str, name: str) -> Path:
    root = _article_folder(project, folder)
    if root and _IMAGE.fullmatch(name):
        path = root / name
        if (path.parent == root or _regular(path.parent, True)) and _regular(path):
            return path
    raise ValueError("找不到可用的稿件图片。")


def article_text(project: Path, folder: str) -> str:
    """Read only the original paper text, and only for an explicitly selected article."""
    root = _article_folder(project, folder)
    if root and _regular(root / "text.txt"):
        return (root / "text.txt").read_text(encoding="utf-8-sig")
    return ""


def _assets(root):
    paths = list(root.iterdir())
    if _regular(root / "figures", True):
        paths.extend((root / "figures").iterdir())
    for path in paths:
        name = path.relative_to(root).as_posix()
        if _IMAGE.fullmatch(name) and _regular(path):
            yield name


def _take_field(text, label, leading=False):
    # 摘要留空时不能把封面或下一段的小标题当作摘要。
    pattern = re.compile(r"^\*\*(?:" + label + r")\*\*[ \t]*\n(?:[ \t]*\n)?"
                         r"((?!\*\*|!\[|#)[^\n]*)?\n*", re.M)
    match = pattern.match(text) if leading else pattern.search(text)
    if not match:
        return "", text
    return (match[1] or "").strip(), text[:match.start()] + text[match.end():]


def _article(root):
    body = (root / "article.md").read_text(encoding="utf-8-sig").lstrip("\n")
    meta = root / "meta.md"
    notes = meta.read_text(encoding="utf-8-sig") if _regular(meta) else ""
    # 新版模板在正文前附上标题和摘要，老稿仅将这两项记录在 meta.md。
    title, body = _take_field(body, "标题", leading=True)
    summary, body = _take_field(body, "摘要", leading=True)
    suggestion, notes = _take_field(notes, "建议标题|建议公众号发布标题|标题")
    share, notes = _take_field(notes, "建议分享摘要|分享摘要|摘要")
    source = re.search(r"(?m)^\*\*论文链接\*\*\s*\n(https?://[^\s<>\"']+)$", body)
    assets = sorted(_assets(root))
    return {
        "folder": root.name,
        "hasText": _regular(root / "text.txt"),
        "title": title or suggestion or root.name,
        "summary": summary or share,
        "sourceUrl": source[1] if source else "",
        "body": body,
        "notes": notes,
        "assets": assets,
        "cover": next((name for name in assets if "/" not in name), ""),
    }


def articles(project: Path) -> list[dict]:
    output = project / "output"
    if not _regular(output, True):
        return []
    results = []
    for folder in sorted(output.iterdir()):
        root = _article_folder(project, folder.name)
        if not root:
            continue
        try:
            results.append(((root / "article.md").stat().st_mtime, _article(root)))
        except (OSError, UnicodeError):
            log("跳过无法读取的稿件", folder.name)
    return [data for _, data in sorted(results, key=lambda pair: pair[0], reverse=True)]
