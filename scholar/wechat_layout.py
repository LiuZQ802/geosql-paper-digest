"""The studio's Markdown subset, shared by preview, portable export and WeChat."""
import html
import io
import re
import zipfile

THEMES = {"深海蓝": "#1F3864", "松林绿": "#2E5339", "勃艮第红": "#7B2D26", "湖水青": "#167C80"}
DEFAULT = next(iter(THEMES.values()))
IMAGE = re.compile(r"!\[([^\]\n]*)\]\(([^)\n]+)\)")
URL = re.compile(r"https?://[^\s<>\"']+", re.I)
ESC = html.escape


def title(p):
    return p.get("title_zh") or p.get("title") or ""


def lines(values):
    if isinstance(values, str):
        return values
    return "\n\n".join(str(v) for v in values or [])


def lead(p):
    return ((p.get("digest") or {}).get("tldr") or p.get("abstract_zh")
            or p.get("abstract") or p.get("one_liner") or "").strip()


def links(p):
    return "\n\n".join(f"**{label}**\n\n{p[k]}" for k, label in (
        ("code_url", "项目地址"), ("url", "论文链接")) if URL.fullmatch(p.get(k) or ""))


def summary(s):
    if len(s) <= 120:
        return s
    end = max(s.rfind("。", 0, 120), s.rfind(". ", 0, 120))
    return s[:end + 1] if end > 20 else s[:119] + "…"


def figure_caption(item, label):
    """Keep figure numbers in the source notes separate from the draft numbering."""
    text = item["note"] or item["caption"] or label
    text = re.sub(r"^(?:(?:图|表|Figure|Fig\.?)\s*\d+[.:：]?\s*)", "", text.strip(), flags=re.I)
    return re.sub(r"[\s*]+", " ", text).strip() or label


def with_figure(body, name, caption):
    pos = re.search(r"(?m)^(?:## |\*\*(?:研究发现|研究摘要|本文引用信息|结语)\*\*)", body)
    offset = pos.start() if pos else len(body)
    return (body[:offset].rstrip() + f"\n\n![图1]({name})\n\n**图1** {caption}\n\n" +
            body[offset:].lstrip()).strip()


def with_visuals(body, draft, additions=()):
    """Retain local images and edited captions, aligning by section when rewriting."""
    old = draft["body"]
    sections = list(re.finditer(r"(?m)^##\s+\d+[.、]?\s+", body))
    end = re.search(r"(?m)^(?:## 结语|\*\*(?:结语|本文引用信息)\*\*)", body)
    stop = end.start() if end else len(body)
    first = re.search(r"(?m)^(?:## |\*\*(?:研究发现|研究摘要|本文引用信息|结语)\*\*)", body)
    overview = first.start() if first else stop
    slots = {}
    used = set()
    for match in IMAGE.finditer(old):
        name = match[2]
        if name not in draft["assets"]:
            continue
        used.add(name)
        before = old[:match.start()]
        index = len(re.findall(r"(?m)^##\s+\d+[.、]?\s+", before))
        offset = (0 if not before.strip() else overview if not index else
                  sections[index].start() if index < len(sections) else stop)
        caption = re.match(r"\s*(\*\*(?:图|表|演示)\s*\d+\*\*[^\n]*)", old[match.end():])
        block = match[0] + ("\n\n" + caption[1] if caption else "")
        slots.setdefault(offset, []).append(block)
    count = len(used)
    for name in additions:
        if name in used or name not in draft["assets"] or name not in draft.get("credits", {}):
            continue
        used.add(name)
        record = draft["credits"][name]
        if record["label"].startswith("论文首页"):
            slots.setdefault(0, []).append(f"![论文首页]({name})")
            continue
        count += 1
        caption = record["caption"]
        offset = overview
        if count > 1 and sections:
            result = re.search(r"实验|结果|性能|消融|accuracy|performance|results?|ablation", caption, re.I)
            index = max(count, 3 if result else 2)
            offset = sections[index].start() if index < len(sections) else stop
        slots.setdefault(offset, []).append(f"![图{count}]({name})\n\n**图{count}** {caption}")
    for offset in sorted(slots, reverse=True):
        body = "\n\n".join(filter(None, [body[:offset].rstrip(), *slots[offset], body[offset:].lstrip()]))
    return body


def template(kind, selected):
    """Populate a working outline only from supplied fields, leaving private advice out."""
    if kind == "blank":
        return {}
    if not selected or kind not in ("roundup", "feature", "brief"):
        raise ValueError("请选择论文和模板")
    if kind == "roundup":
        body = "\n\n".join(f"## {i} {title(p)}\n\n{lead(p)}\n\n{links(p)}"
                           for i, p in enumerate(selected, 1))
        return {"title": f"地学论文速递｜{len(selected)}篇研究精选",
                "summary": summary("、".join(map(title, selected))), "body": body,
                "notes": "合辑按所选顺序编排。请逐篇核对原文、链接和发表状态。"}
    if len(selected) != 1:
        raise ValueError("单篇模板只能选择一篇论文")
    p = selected[0]
    d = p.get("digest") or {}
    post = d.get("post") or {}
    intro = post.get("lead") or lead(p)
    parts = ["**内容导读**", intro, links(p)]
    if kind == "feature":
        sections = [("研究要解决的具体问题", d.get("problem")), ("方法如何完成任务", d.get("method")),
                    ("实验设置与对照结果", d.get("evidence")), ("方法的适用范围", d.get("limitations")),
                    ("研究发现与实际价值", d.get("value"))]
        for i, (heading, content) in enumerate((s for s in sections if s[1]), 1):
            parts.extend([f"## {i} {heading}", lines(content)])
        if post.get("closing"):
            parts.extend(["## 结语", post["closing"]])
    elif d.get("evidence"):
        parts.extend(["**研究发现**", lines(d["evidence"][:1]) if isinstance(d["evidence"], list) else d["evidence"]])
    elif p.get("abstract_zh") and p["abstract_zh"] != lead(p):
        parts.extend(["**研究摘要**", p["abstract_zh"]])
    citation = ". ".join(x for x in [", ".join(p.get("authors") or []), p.get("title"), p.get("url")] if x)
    if citation:
        parts.extend(["**本文引用信息**", citation])
    return {"title": post.get("title") or title(p), "summary": summary(intro), "body": "\n\n".join(parts),
            "sourceUrl": p.get("url", ""),
            "notes": f"据{p.get('date', '')}日报整理，未重新核对原文。请检查导读、数据、出处和引用格式。"
                     "当前为日报提纲。使用 AI 起草可按论文荐读规范生成导读、分节正文、结语和引用。"}

# Raw HTML is always text. Only project images and HTTP(S) links can be embedded.
INLINE = re.compile(r"\*\*(.+?)\*\*|\*([^*\n]+)\*|\[([^\]]+)\]\((https?://[^\s)]+)\)|(https?://[^\s<>\"'，。]+)")


def inline(text, color):
    chunks, pos = [], 0
    for token in INLINE.finditer(text):
        chunks.append(ESC(text[pos:token.start()]))
        strong, italic, label, url, plain = token.groups()
        if strong:
            chunks.append(f'<strong style="color:{color};font-weight:700">{ESC(strong)}</strong>')
        elif italic:
            chunks.append(f"<em>{ESC(italic)}</em>")
        else:
            chunks.append(f'<a style="color:{color};word-break:break-all" href="{ESC(url or plain)}">{ESC(label or plain)}</a>')
        pos = token.end()
    return "".join(chunks) + ESC(text[pos:])


def complete_body(draft):
    # Keep the official citations outside the editable field, including in exports.
    return draft["body"] + ("\n\n" + draft["references"] if draft.get("references") else "")


def render(draft, prefix="", markers=False):
    color = draft.get("color", DEFAULT)
    if color not in THEMES.values():
        raise ValueError("请选择有效主题色")
    out = ['<section style="font-size:16px;color:#282e38;line-height:1.8;letter-spacing:0.4px;word-break:break-word">']
    for line in complete_body(draft).splitlines():
        line = line.strip()
        if not line:
            continue
        img = IMAGE.fullmatch(line)
        heading = re.fullmatch(r"#{1,3}\s+(.+)|\*\*(.+?)\*\*", line)
        if img:
            alt, name = img.groups()
            if markers or name not in draft.get("assets", []):
                out.append(f'<p style="color:{color};text-align:center">【配图 {ESC(name)}】</p>')
            else:
                out.append(f'<img src="{ESC(prefix + name)}" alt="{ESC(alt)}" '
                           'style="display:block;width:100%;height:auto;margin:14px auto 6px">')
        elif re.match(r"^\*\*(图|表|演示)\s*\d+", line):
            out.append('<p style="text-align:center;font-weight:bold;font-size:14px;line-height:1.6;margin:6px 0 12px">'
                       + inline(line, color) + '</p>')
        elif heading and (heading[1] or ("**" not in heading[2] and not heading[2].endswith(("。", "！", "？")))):
            text = heading[1] or heading[2]
            numbered = re.fullmatch(r"(\d+)[.、]?\s+(.+)", text)
            if numbered:
                out.append(f'<h2 style="font-size:17px;line-height:1.6;color:{color};margin:24px 0 12px">'
                           f'<span style="display:inline-block;background-color:{color};color:white;font-size:14px;'
                           f'padding:1px 8px;border-radius:12px;margin-right:8px">{numbered[1]}</span>'
                           f'{inline(numbered[2], color)}</h2>')
            else:
                out.append(f'<h1 style="font-size:18px;color:{color};border-left:4px solid {color};'
                           f'padding-left:10px;line-height:1.4;margin:24px 0 14px">{inline(text, color)}</h1>')
        else:
            text = re.sub(r"^[-*]\s+", "• ", line)
            out.append('<p style="margin:0 0 16px;font-size:16px;line-height:1.8">' + inline(text, color) + '</p>')
    return "\n".join(out) + "</section>"


def referenced(draft):
    return list(dict.fromkeys([n for _, n in IMAGE.findall(draft["body"])] +
                              ([draft["cover"]] if draft.get("cover") else [])))


def warnings(draft):
    issues = []
    if draft.get("template") == "feature" and not re.search(r"(?m)^(?:## 结语|\*\*结语\*\*)", draft["body"]):
        issues.append("论文荐读尚缺结语，请补充研究结果和具体价值")
    if not draft["title"].strip() or not draft["body"].strip():
        issues.append("请补充标题和正文")
    if not draft["summary"].strip() or len(draft["summary"]) > 120:
        issues.append("分享摘要建议填写 1 至 120 字")
    if any(name not in draft["assets"] for name in referenced(draft)):
        issues.append("有配图未导入，请检查素材和图片路径")
    if any("![" in s and not IMAGE.fullmatch(s.strip()) for s in draft["body"].splitlines()):
        issues.append("请将每张图片的 Markdown 单独放在一行")
    if re.search(r"(?m)^(?:## .+|\*\*(?:内容导读|结语|研究发现|论文链接|本文引用信息)\*\*)"
                 r"\s*(?=^## |^\*\*(?:内容导读|结语|论文链接|项目地址|本文引用信息|研究发现)\*\*\s*$|\Z)",
                 draft["body"]):
        issues.append("有空章节，请补写或删除")
    return issues


def portable(draft, load_image):
    """One snapshot for all three files. Never execute scripts from imported manuscripts."""
    name, desc = (draft[k].strip() for k in ("title", "summary"))
    body = complete_body(draft).strip()
    md = f"**标题**\n\n{name}\n\n**摘要**\n\n{desc}\n\n{body}\n"
    meta = f"**建议标题**\n\n{name}\n\n**建议分享摘要**\n\n{desc}\n\n**封面卡片图**\n\n{draft.get('cover') or '未指定'}\n\n**编辑备注**\n\n{draft['notes']}\n"
    preview = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{ESC(name)}</title><style>body{{margin:30px auto;max-width:680px;padding:0 20px;font-family:sans-serif}}
button{{background:{draft['color']};color:white;border:none;padding:10px;cursor:pointer}}</style>
<h2 id="title">{ESC(name)}</h2><button onclick="copyBlock('title',this)">复制标题</button>
<p id="summary">{ESC(desc)}</p><button onclick="copyBlock('summary',this)">复制摘要</button>
<button onclick="copyBlock('copy',this)">复制正文</button> 配图请按标记手动上传
<main>{render(draft)}</main><div id="copy" hidden>{render(draft, markers=True)}</div>
<script>function copyBlock(id,b){{const el=document.getElementById(id),r=document.createRange(),s=getSelection();
el.hidden=false;r.selectNodeContents(el);s.removeAllRanges();s.addRange(r);
if(document.execCommand('copy'))b.textContent='已复制';else b.textContent='请手动复制';
s.removeAllRanges();if(id==='copy')el.hidden=true}}</script></html>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for filename, data in [("article.md", md), ("meta.md", meta), ("preview.html", preview)]:
            z.writestr(filename, data)
        for asset in referenced(draft):
            if asset not in draft["assets"]:
                raise ValueError("导出前请补齐素材或移除失效的图片引用")
            z.writestr(asset, load_image(asset))
    return buf.getvalue()
