"""Nature 系列期刊：直接读 nature.com 的“研究论文”栏目页（research-articles），按日期翻页。

- 栏目页只收研究类文章（Article / Analysis / Brief Communication / Registered Report 等），
  评论、新闻、News & Views 本来就不在这里；Matters Arising（对已发论文的商榷）及其回复也排除。
- 本机直连 nature.com 有机构权限，能拿到付费文章的全文；云端拿不到时退回摘要。
"""
import datetime as dt
import html
import re
import time

import requests
from bs4 import BeautifulSoup

from .util import _direct, log

BASE = "https://www.nature.com"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/130.0 Safari/537.36"}
EXCLUDE_TYPES = {"Matters Arising", "Reply", "Correction", "Retraction", "Addendum", "Author Correction",
                 "Publisher Correction", "Editorial", "Comment", "News & Views", "Correspondence"}
CARD_RX = re.compile(r'<article class="u-full-height c-card.*?</article>', re.S)


def _get(url, **kw):
    """nature.com 偶尔直接断开连接（ConnectionReset）或返回 429/5xx：间隔递增重试 4 次。"""
    for i, wait in enumerate((5, 20, 60, 0)):
        try:
            r = _direct.get(url, headers=UA, timeout=(10, 60), **kw)
            if r.status_code < 500 and r.status_code != 429 or not wait:
                return r
        except requests.RequestException:
            if not wait:
                raise
        time.sleep(wait)


def _text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _card(c, journal_name):
    m = re.search(r'href="/articles/(s?\d[\w.-]+)"[^>]*>(.*?)</a>', c, re.S)
    if not m:
        return None
    aid, title = m.group(1), _text(m.group(2))
    typ = _text((re.search(r'c-meta__type">([^<]+)<', c) or [None, ""])[1])
    date = (re.search(r'datetime="([\d-]+)"', c) or [None, ""])[1]
    summ = _text((re.search(r'data-test="article-description"[^>]*>(.*?)</div>', c, re.S) or [None, ""])[1])
    authors = [_text(a) for a in re.findall(r'itemprop="name">([^<]+)<', c)]
    return {"aid": aid, "title": title, "type": typ, "date": date, "summary": summ, "authors": authors,
            "open_access": 'data-test="open-access"' in c}


def fetch_journal(code, name, since: dt.date, max_pages=40):
    """返回 since 之后发表的研究论文（dict 列表，格式同 sources._paper）。"""
    from .sources import _paper
    out, seen = [], set()
    for page in range(1, max_pages + 1):
        try:
            r = _get(f"{BASE}/{code}/research-articles", params={"page": page})
        except Exception as e:  # noqa: BLE001
            log(f"nature {code} page {page} failed:", e)
            break
        if r.status_code != 200:
            log(f"nature {code} page {page}: HTTP {r.status_code}")
            break
        cards = [x for x in (_card(c, name) for c in CARD_RX.findall(r.text)) if x]
        if not cards:
            break
        older = 0
        for c in cards:
            if not c["date"] or dt.date.fromisoformat(c["date"]) < since:
                older += 1
                continue
            if c["type"] in EXCLUDE_TYPES or c["aid"] in seen:
                continue
            seen.add(c["aid"])
            doi = f"10.1038/{c['aid']}"
            out.append(_paper(
                uid=f"doi:{doi}", doi=doi, title=c["title"], abstract=c["summary"], abstract_src="nature.com 简介",
                authors=c["authors"],
                venue=name, published=c["date"], url=f"{BASE}/articles/{c['aid']}",
                pdf_url=None, sources=[name], summary=c["summary"], article_type=c["type"],
                open_access=c["open_access"]))
        if older == len(cards):  # 整页都早于 since：后面更旧，停止翻页
            break
    log(f"nature {code}: {len(out)} research papers since {since}")
    return out


def _article_soup(p):
    r = _get(p["url"])
    if r.status_code != 200:
        return None
    return BeautifulSoup(r.text, "html.parser")


def fill_abstract(p):
    """从文章页补摘要（卡片上只有编辑写的一句话简介）。"""
    if p.get("abstract") and p.get("abstract_src") != "nature.com 简介":
        return
    try:
        soup = _article_soup(p)
    except Exception as e:  # noqa: BLE001
        log("nature abstract failed:", p["uid"], e)
        soup = None
    if soup:
        box = soup.select_one("#Abs1-content") or soup.select_one('section[data-title="Abstract"]')
        if box and len(_text(str(box))) > 200:
            p["abstract"] = _text(str(box))
            p["abstract_src"] = "nature.com"
        p["_soup"] = soup
    if (not p.get("abstract") or p.get("abstract_src") == "nature.com 简介") and p.get("summary"):
        p["abstract"] = p["summary"]
        p["abstract_src"] = "nature.com 简介"


def figures(body):
    out = []
    for fig in body.select("figure"):
        img = fig.find("img")
        if not img or not img.get("src"):
            continue
        src = img["src"]
        src = "https:" + src if src.startswith("//") else src
        cap = fig.find("figcaption")
        desc = fig.select_one(".c-article-section__figure-description")
        text = " ".join(x for x in [_text(str(cap)) if cap else "", _text(str(desc))[:500] if desc else ""] if x)
        out.append({"url": src, "caption": text[:600]})
    return out


def fulltext(p, figs=None):
    """付费文章需要机构网络；拿不到正文时返回 None。figs 不为 None 时把文中的图追加进去。"""
    soup = p.pop("_soup", None) or _article_soup(p)
    if not soup:
        return None
    body = soup.select_one("div.c-article-body") or soup.select_one("article")
    if not body:
        return None
    if figs is not None:
        figs += figures(body)
    for sel in ["script", "style", "figure", "#references", ".c-article-references", "section[data-title='References']",
                "section[data-title='Acknowledgements']", "section[data-title='Author information']",
                "section[data-title='Ethics declarations']", "section[data-title='Additional information']",
                "section[data-title='Rights and permissions']", "section[data-title='About this article']",
                "section[data-title='Peer review']", "section[data-title='Supplementary information']"]:
        for el in body.select(sel):
            el.decompose()
    text = re.sub(r"\n\s*\n+", "\n\n", body.get_text("\n")).strip()
    # 没有机构权限时页面只有摘要：正文太短视为失败
    return text if len(text) > 6000 else None
