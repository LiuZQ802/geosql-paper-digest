"""微信推送（Server酱）。设置环境变量 SERVERCHAN_KEY 后生效，没设置就什么都不做。

Server酱：https://sct.ftqq.com 微信扫码登录 → 复制 SendKey。
免费版每天 5 条；每日推荐只推 1 条（只推本次新增的论文），网页上传解析完成各推 1 条。
"""
import os
import re

from .util import http_post, log

SITE = "https://liuzq802.github.io/geosql-paper-digest/"
VERDICT = {"must_read": "必读", "worth_reading": "值得读", "skim_only": "速览即可"}
MAX_CHARS = 30000  # Server酱 desp 上限 32KB


def _endpoint(key):
    m = re.match(r"^sctp(\d+)t", key)  # Server酱³ 的 key 带 uid
    return f"https://{m.group(1)}.push.ft07.com/send/{key}.send" if m else f"https://sctapi.ftqq.com/{key}.send"


def send(title, desp, short=""):
    key = os.getenv("SERVERCHAN_KEY", "").strip()
    if not key:
        return False
    try:
        r = http_post(_endpoint(key), retries=2, timeout=30,
                      data={"title": title[:32], "desp": desp[:MAX_CHARS], "short": short[:64]})
        ok = r.status_code == 200 and (r.json().get("code") in (0, None))
        log(f"wechat push: {'ok' if ok else 'failed ' + r.text[:200]}")
        return ok
    except Exception as e:  # noqa: BLE001  推送失败不影响主流程
        log("wechat push failed:", e)
        return False


# ---------------- 消息内容 ----------------
def _li(x):
    if not x:
        return ""
    if isinstance(x, str):
        return x + "\n"
    return "".join(f"- {i}\n" for i in x)


def _tags(p):
    t = []
    if p.get("venue_tier") == "top":
        t.append("顶会顶刊")
    if p.get("inst_tier") == "top":
        t.append("顶尖单位")
    if p.get("cites_seed"):
        t.append(f"引用 {p['cites_seed']}")
    if p.get("code_url"):
        t.append("开源代码")
    if p.get("fill"):
        t.append("补位")
    if p.get("promoted"):
        t.append("保底精读")
    return " · ".join(f"`{x}`" for x in t)


def _who(p):
    pp = p.get("people") or {}
    venue = p.get("venue_norm") or p.get("venue") or ""
    parts = []
    if pp.get("first_author"):
        parts.append(f"一作 {pp['first_author']}" + (f"（{pp['first_affil']}）" if pp.get("first_affil") else ""))
    corr = [c for c in pp.get("corresponding") or [] if c.get("name") and c.get("name") != pp.get("first_author")]
    if corr:
        parts.append("通讯 " + "、".join(c["name"] + (f"（{c['affil']}）" if c.get("affil") else "") for c in corr[:2]))
    if venue:
        parts.append(venue)
    return " · ".join(parts)


def _links(p):
    out = [f"[原文]({p['url']})"] if p.get("url") else []
    if p.get("pdf_url"):
        out.append(f"[PDF]({p['pdf_url']})")
    if p.get("code_url"):
        out.append(f"[代码]({p['code_url']})")
    return " · ".join(out)


def deep_md(p, idx=None):
    d = p.get("digest") or {}
    title = p.get("title_zh") or p["title"]
    head = f"### {f'{idx}. ' if idx else ''}{title}\n"
    lines = [head]
    if p.get("title_zh"):
        lines.append(f"*{p['title']}*\n")
    meta = " · ".join(x for x in [_who(p), f"综合分 {p['score']:.1f}" if p.get("score") is not None else "",
                                  VERDICT.get(d.get("verdict"), "")] if x)
    lines.append(f"{meta}\n")
    if _tags(p):
        lines.append(f"{_tags(p)}\n")
    if d.get("tldr"):
        lines.append(f"> {d['tldr']}\n")
    for label, key in [("对你研究的启发", "inspiration"), ("要解决的问题", "problem"), ("怎么做的", "method"),
                       ("关键证据", "evidence"), ("价值与亮点", "value"), ("局限与疑点", "limitations"),
                       ("阅读建议", "verdict_reason")]:
        if d.get(key):
            lines.append(f"**{label}**\n\n{_li(d[key])}")
    if d.get("fulltext_source"):
        lines.append(f"<small>解读依据：{d['fulltext_source']}</small>\n")
    if _links(p):
        lines.append(_links(p) + "\n")
    return "\n".join(lines)


def skim_md(p):
    title = p.get("title_zh") or p["title"]
    link = f"[{title}]({p['url']})" if p.get("url") else title
    meta = " · ".join(x for x in [f"{p['score']:.1f} 分" if p.get("score") is not None else "",
                                  p.get("venue_norm") or p.get("venue") or "", _tags(p)] if x)
    return f"- **{link}**　{meta}\n  {p.get('one_liner') or ''}\n"


def daily(date, deep, skim, cost=None):
    """推送当天新增的推荐。deep/skim 是本次新增的论文（已是 public 字段）。"""
    if not deep and not skim:
        return False
    md = date[5:].replace("-", "/")
    title = f"地学SQL日报 {md}：精读 {len(deep)} · 速览 {len(skim)}"
    short = (deep[0].get("title_zh") or deep[0]["title"]) if deep else (skim[0].get("title_zh") or skim[0]["title"])
    body = [f"**{date} 文献日报**　精读 {len(deep)} 篇 · 速览 {len(skim)} 篇"
            + (f" · LLM 花费 ${cost:.2f}" if cost else "") + "\n"]
    if deep:
        body.append("## 精读\n")
        body += [deep_md(p, i + 1) for i, p in enumerate(deep)]
    if skim:
        body.append("## 速览\n")
        body += [skim_md(p) for p in skim]
    body.append(f"\n---\n[打开网页查看全部]({SITE}#day-{date})（需要访问密码）")
    text = "\n".join(body)
    if len(text) > MAX_CHARS:  # 太长：速览保留，精读截断
        text = text[: MAX_CHARS - 200] + f"\n\n……内容过长已截断，[在网页查看完整版]({SITE}#day-{date})"
    return send(title, text, short)


def upload_done(item):
    """网页上传的论文解析完成（或失败）。"""
    if item.get("status") != "done":
        return send("论文解析失败", f"{item.get('input') or ''}\n\n{item.get('message') or ''}\n\n[打开我的上传]({SITE})",
                    (item.get("message") or "")[:60])
    p = item["paper"]
    mode = "精读" if item.get("mode_final") == "deep" else "速览"
    body = deep_md(p) if item.get("mode_final") == "deep" and p.get("digest") else skim_md(p)
    return send(f"解析完成（{mode}）：{(p.get('title_zh') or p['title'])[:20]}",
                f"{item.get('reason') or ''}\n\n{body}\n\n---\n[打开网页“我的上传”]({SITE})",
                (p.get("title_zh") or p["title"])[:60])
