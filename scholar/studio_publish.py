"""Build the encrypted team catalog locally. This command never uploads anything."""
import argparse
import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import vault, wechat_library
from .util import ROOT
from .wechat_layout import THEMES


_FIELDS = (
    "uid", "kind", "date", "digestDate", "title", "title_zh", "abstract", "abstract_zh",
    "doi", "arxiv_id", "published", "venue", "venue_norm", "venue_abbr", "venue_status",
    "direction", "track", "trackName",
)
_DIGEST = ("tldr", "problem", "method", "evidence", "value", "limitations", "tags")
# Even an ostensibly general discussion can mention the original reader's research.
_PERSONAL = re.compile(r"你们|您|你的|对你|本课题|本团队|我们团队|团队已有|与团队|课题组|个人研究|私人备注")
_CODE_HOSTS = {"github.com", "gitlab.com", "huggingface.co"}
_PAPER_HOSTS = {
    "doi.org", "dx.doi.org", "arxiv.org", "www.nature.com", "www.semanticscholar.org",
    "api.elsevier.com", "elib.dlr.de", "www.mdpi.com", "www.researchsquare.com",
    "www.sciencedirect.com", "sol.sbc.org.br", "zenodo.org", "eartharxiv.org", "dl.acm.org",
    "www.tandfonline.com", "ibimapublishing.com", "onlinelibrary.wiley.com", "biss.pensoft.net",
    "v3.cadernoscajuina.pro.br", "www.alphaxiv.org", "www.irejournals.com", "www.sciopen.com",
    "journals.zeuspress.org", "papers.academic-conferences.org", "www.biorxiv.org",
    "aclanthology.org", "openreview.net", "www.vldb.org", "vldb.org",
}


def _url(value, hosts, image=False):
    """Keep original percent-encoding (Springer embeds an encoded DOI) but no credentials."""
    if not isinstance(value, str) or re.search(r"[\s\\\x00-\x1f]", value):
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    host = parsed.netloc.lower()
    if parsed.scheme != "https" or host not in hosts:
        return ""
    path = unquote(parsed.path)
    if re.search(r"[\x00-\x1f\\?#%]", path) or set(path.split("/")) & {"..", "."}:
        return ""
    if image:
        if parsed.query or parsed.fragment or "/elements/" in path.lower():
            return ""
        if host == "arxiv.org" and not parsed.path.startswith("/html/"):
            return ""
        if not re.search(r"\.(?:png|jpe?g|webp|gif)$", path, re.I):
            return ""
    return parsed._replace(query="", fragment="").geturl()


def _text(value):
    return value if isinstance(value, str) and not _PERSONAL.search(value) else ""


def _post(value):
    if not isinstance(value, dict) or value.get("model") != "Qwen4-35B-A3B":
        return None
    result = {"model": value["model"]}
    for field, limit in (("title", 64), ("lead", 120), ("closing", 350)):
        text = _text(value.get(field))
        if not text.strip() or len(text) > limit:
            return None
        result[field] = text
    return result


def _pictures(uid, candidates):
    results = {}
    for entry in candidates:
        if not isinstance(entry, dict) or entry.get("kind", "image") != "image":
            continue
        url = _url(entry.get("url"), {"arxiv.org", "media.springernature.com"}, image=True)
        if not url or url in results:
            continue
        # Same identifier as the local studio's remote image, independent of ranking.
        key = hashlib.sha256(f"{uid}\nimage\n\n{url}\n".encode()).hexdigest()
        results[url] = {"key": key, "kind": "image", "label": "原文配图", "url": url,
                        "caption": _text(entry.get("caption")), "note": _text(entry.get("note"))}
    return list(results.values())


def catalog(papers, pictures=None):
    """Project daily records onto explicit fields. Optional uid-to-image-list overrides go first."""
    output = []
    for paper in papers:
        uid = paper.get("uid")
        # wechat_library also marks mixed daily/upload groups as upload.
        if paper.get("kind") not in ("deep", "skim") or not isinstance(uid, str) or not uid:
            continue
        if uid.lower().startswith(("upload:", "url:")):
            continue
        item = {k: paper[k] for k in _FIELDS if isinstance(paper.get(k), str)}
        for k in ("authors", "sources"):
            item[k] = [v for v in paper[k] if isinstance(v, str)] if isinstance(paper.get(k), list) else []
        if {"上传 PDF", "手动添加"}.intersection(item["sources"]):
            continue
        score = paper.get("score")
        if type(score) in (int, float) and math.isfinite(score):
            item["score"] = score
        for k in ("url", "pdf_url", "code_url"):
            value = _url(paper.get(k), _CODE_HOSTS if k == "code_url" else _PAPER_HOSTS)
            if value:
                item[k] = value
        # one_liner is personalized by the ranking prompt. Do not copy it or the raw digest.
        digest = paper.get("digest")
        if isinstance(digest, dict):
            clean = {}
            for key in _DIGEST:
                value = digest.get(key)
                if key == "tags" and not isinstance(value, list):
                    continue
                if key in ("method", "evidence", "limitations", "tags") and isinstance(value, list):
                    value = [v for v in value if _text(v)]
                else:
                    value = _text(value)
                if value:
                    clean[key] = value
            if post := _post(digest.get("post")):
                clean["post"] = post
            if clean:
                item["digest"] = clean
        candidates = list((pictures or {}).get(uid) or []) + list(paper.get("figures") or [])
        item["pictures"] = _pictures(uid, candidates)
        output.append(item)
    return {"papers": output, "articles": [], "drafts": [],
            "settings": {"ai": False, "wechat": False, "defaultCover": False, "pdf": False,
                         "miner": False, "themes": dict(THEMES)}}


def _access_key():
    value = os.getenv("STUDIO_ACCESS_KEY", "")
    if len(value) < 16 or len(set(value)) < 8 or value != value.strip():
        raise ValueError("请为团队设置独立的 STUDIO_ACCESS_KEY，至少 16 个字符、8 种不同字符，首尾不能有空白。")
    if value == os.getenv("SITE_PASSWORD", "").strip():
        raise ValueError("STUDIO_ACCESS_KEY 必须与个人日报 SITE_PASSWORD 不同。")
    return value


def publish(out: Path, pictures=None, *, prepare_papers=None):
    """Write only an encrypted file, preserving a previous catalog if the build fails."""
    password = _access_key()
    if vault.META.is_file() and not vault.enabled():
        raise ValueError("需要 SITE_PASSWORD 才能读取已有加密日报。")
    if out.suffix.lower() != ".json" or out.resolve().is_relative_to(vault.DATA.resolve()):
        raise ValueError("请把团队目录写入 web/data 以外的 JSON 文件。")
    data = catalog(wechat_library.papers(), pictures)
    if not data["papers"]:
        raise ValueError("没有可供团队查看的论文，未写入文件。")
    if prepare_papers:
        prepare_papers(data["papers"])
    salt = os.urandom(16)
    key = vault._derive(password, salt, vault.ITERATIONS)
    envelope = {"kdf": "PBKDF2-SHA256", "iterations": vault.ITERATIONS, "salt": vault._b64(salt),
                **vault._encrypt(key, data)}
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        path = Path(temp) / "catalog.json"
        path.write_text(json.dumps(envelope, separators=(",", ":")), encoding="utf-8")
        path.replace(out)
    return len(data["papers"])


def main(argv=None):
    parser = argparse.ArgumentParser(description="在本机生成团队版加密论文目录。密钥仅读取环境变量。")
    parser.add_argument("--out", type=Path, default=ROOT / "web" / "studio" / "catalog.json")
    args = parser.parse_args(argv)
    try:
        count = publish(args.out)
    except ValueError as exc:
        parser.error(str(exc))
    except OSError:
        parser.error("无法读写论文目录，请检查路径和文件权限。")
    print(f"已生成团队加密目录，共 {count} 篇论文。")


if __name__ == "__main__":
    main()
