"""微信推送（Server酱）。设置环境变量 SERVERCHAN_KEY 后生效，没设置就什么都不做。

Server酱：https://sct.ftqq.com 微信扫码登录 → 复制 SendKey。
免费版每天 5 条；每日推荐只推 1 条（只推本次新增的论文），网页上传解析完成各推 1 条。
"""
import os
import re

from .util import http_post, log

SITE = "https://liuzq802.github.io/geosql-paper-digest/"
VERDICT = {"must_read": "必读", "worth_reading": "值得读", "skim_only": "速览即可"}
MAX_BYTES = 60000  # Server酱 desp 上限按字节算（数据库 TEXT 列 64KB）；中文 1 字 = 3 字节


def _endpoint(key):
    m = re.match(r"^sctp(\d+)t", key)  # Server酱³ 的 key 带 uid
    return f"https://{m.group(1)}.push.ft07.com/send/{key}.send" if m else f"https://sctapi.ftqq.com/{key}.send"


def send(title, desp, short=""):
    key = os.getenv("SERVERCHAN_KEY", "").strip()
    if not key:
        return False
    try:
        r = http_post(_endpoint(key), retries=2, timeout=30,
                      data={"title": title[:32], "desp": _cut(desp, MAX_BYTES), "short": short[:64]})
        ok = r.status_code == 200 and (r.json().get("code") in (0, None))
        log(f"wechat push: {'ok' if ok else 'failed ' + r.text[:200]}")
        return ok
    except Exception as e:  # noqa: BLE001  推送失败不影响主流程
        log("wechat push failed:", e)
        return False


def _b(text):
    return len(text.encode("utf-8"))


def _cut(text, limit, note=""):
    """按字节截断（不切坏汉字）。"""
    if _b(text) <= limit:
        return text
    cut = text.encode("utf-8")[: limit - _b(note) - 16].decode("utf-8", "ignore")
    return cut + note


# ---------------- 消息内容 ----------------
def _li(x):
    if not x:
        return ""
    if isinstance(x, str):
        return x + "\n"
    return "".join(f"- {i}\n" for i in x)


def _tags(p):
    t = []
    if p.get("venue_tier") in ("top", "good"):
        src = p.get("venue_src") or ""
        if src and "模型判断" not in src:
            t.append(src)
        elif p.get("venue_tier") == "top":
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
    fig = next((f for f in p.get("figures") or [] if (f.get("url") or "").startswith("https://")), None)
    if fig:
        lines.append(f"![]({fig['url']})\n\n<small>{fig.get('note') or fig.get('caption', '')[:120]}</small>\n")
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


def compact_md(p, idx=None):
    """精简版：标题、出处、一句话、启发。内容放不下时用于非主方向。"""
    d = p.get("digest") or {}
    title = p.get("title_zh") or p["title"]
    lines = [f"**{f'{idx}. ' if idx else ''}{title}**　{_who(p)}\n"]
    if d.get("tldr"):
        lines.append(f"> {d['tldr']}\n")
    if d.get("inspiration"):
        lines.append("启发：\n" + _li(d["inspiration"]))
    if _links(p):
        lines.append(_links(p) + "\n")
    return "\n".join(lines)


def skim_md(p):
    title = p.get("title_zh") or p["title"]
    link = f"[{title}]({p['url']})" if p.get("url") else title
    meta = " · ".join(x for x in [f"{p['score']:.1f} 分" if p.get("score") is not None else "",
                                  p.get("venue_norm") or p.get("venue") or "", _tags(p)] if x)
    return f"- **{link}**　{meta}\n  {p.get('one_liner') or ''}\n"


def _track_sections(deep, skim, names, compact=()):
    """按方向分组：主方向在前，其余按配置顺序。每个方向一段 markdown。"""
    order = list(names) if names else []
    ids = []
    for p in deep + skim:
        t = p.get("track") or "geosql"
        if t not in ids:
            ids.append(t)
    ids.sort(key=lambda t: (t != "geosql", order.index(t) if t in order else 99))
    out = []
    for t in ids:
        d = [p for p in deep if (p.get("track") or "geosql") == t]
        s = [p for p in skim if (p.get("track") or "geosql") == t]
        parts = [f"## {names.get(t, t) if names else t}　精读 {len(d)} · 速览 {len(s)}\n"]
        fmt = compact_md if t in compact else deep_md
        parts += [fmt(p, i + 1) for i, p in enumerate(d)]
        if s:
            parts.append("**速览**\n")
            parts += [skim_md(p) for p in s]
        out.append("\n".join(parts))
    return out


def daily(date, deep, skim, cost=None, names=None, max_msgs=3):
    """推送当天新增的推荐，按方向分组，最多 max_msgs 条（免费版每天 5 条，给网页上传的提醒留余量）。
    放不下时：主方向保持完整解读，其他方向依次改为精简版（一句话 + 启发）；仍放不下才截断。"""
    if not deep and not skim:
        return False
    md = date[5:].replace("-", "/")
    head = (f"**{date} 文献日报**　精读 {len(deep)} 篇 · 速览 {len(skim)} 篇"
            + (f" · LLM 花费 ${cost:.2f}" if cost else "") + "\n")
    tail = f"\n---\n[打开网页查看全部]({SITE}#day-{date})（需要访问密码）"
    budget = MAX_BYTES - _b(tail) - 400

    def pack(sections):
        msgs, cur = [], head
        for sec in sections:
            if _b(cur) + _b(sec) > budget and cur.strip() and len(msgs) < max_msgs - 1:
                msgs.append(cur)
                cur = ""
            cur += "\n" + sec
        msgs.append(cur)
        return msgs

    names = names or {}
    others = [t for t in names if t != "geosql"][::-1]  # 从最后一个方向开始改精简版
    compact = set()
    msgs = pack(_track_sections(deep, skim, names, compact))
    while any(_b(m) > budget for m in msgs) and others:
        compact.add(others.pop(0))
        msgs = pack(_track_sections(deep, skim, names, compact))
    ok = True
    first = (deep or skim)[0]
    for k, text in enumerate(msgs):
        text = _cut(text, MAX_BYTES - _b(tail) - 50, f"\n\n……内容过长已截断，[在网页查看完整版]({SITE}#day-{date})") + tail
        part = f"（{k + 1}/{len(msgs)}）" if len(msgs) > 1 else ""
        title = f"文献日报 {md}{part}：精读 {len(deep)} · 速览 {len(skim)}"
        ok = send(title, text, (first.get("title_zh") or first["title"])) and ok
    return ok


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
