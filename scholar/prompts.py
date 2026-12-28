"""两段式提示词：① 批量打分（只看标题+摘要）② 精读解读（读全文）。

评分标准（rubric）和解读视角（digest_focus）按方向传入；不传就是主方向（GeoSQL）的写法。
"""
import json

GEOSQL_RUBRIC = """- relevance 相关性：9–10 = 直接研究空间/地学 Text-to-SQL、PostGIS 或空间数据库的自然语言查询；
  7–8 = 通用 Text-to-SQL 的新方法/新数据/新评测，或 GIS 代码生成 Agent，方法明显可迁移；
  4–6 = 相邻方向（KG 问答、空间推理、一般代码生成），有一定借鉴意义；0–3 = 无关。
  空间数据库 / GIS 原理类论文（空间索引、查询处理、拓扑关系、空间分析、数据模型与标准）不要求涉及 LLM：
  按它对“让 LLM 正确生成、执行、评测空间 SQL”的帮助打分，例如能帮助形式化空间语义、设计评测题、
  理解 PostGIS 函数行为或优化查询的给 6–8，与 SQL/查询完全无关的纯算法或纯应用给 ≤4。
  注意：“spatial / 空间”必须指地理空间（GIS、地图、坐标、地理实体）。空间组学、空间转录组、
  医学影像、细胞/组织空间、机器人室内空间等其他领域的 spatial 都不算地学：这类论文的 direction
  不得选“空间/地学 Text-to-SQL”，relevance 最多按“通用 Text-to-SQL 前沿”给分（≤8）。
- transfer 可迁移性：能否直接启发 PostGIS SQL 生成、空间 SQL benchmark 构建或模型微调。"""

GEOSQL_FOCUS = """- 这不是摘要翻译。要像一位懂行的同事当面讲解：这篇论文到底在干什么、真正的新东西是什么、
  证据够不够硬、对“LLM 生成 PostGIS 空间 SQL”这件事有什么可以拿来用的。
- “启发”必须具体、可操作，紧扣研究者的现状（已有 PostGIS SQL benchmark 和微调模型），
  例如“可以在你们的 benchmark 里增加 X 类题目来检验 Y”“微调数据可以借鉴其 Z 合成策略”，
  不要写“可以借鉴其思路”这种空话。如果确实启发有限，就老实说。"""


def _focus(track):
    f = (track or {}).get("digest_focus")
    if not f:
        return GEOSQL_FOCUS
    lines = [x.strip() for x in f.strip().splitlines() if x.strip()]
    return ("- 这不是摘要翻译。要像一位懂行的同事当面讲解这篇论文。\n"
            + "\n".join(f"- {x}" for x in lines)
            + "\n- “启发”必须具体、可操作，不要写“可以借鉴其思路”这种空话；确实启发有限就老实说。")


def _directions(profile):
    return "\n".join(f"- {d['name']}：{d.get('hint', '')}" for d in profile["directions"])


def score_system(profile, rubric=None):
    rubric = (rubric or GEOSQL_RUBRIC).strip()
    return f"""你是一位严格、挑剔的资深研究顾问，为下面这位研究者筛选每日新论文。

【研究者】
{profile['description'].strip()}

【关注方向】
{_directions(profile)}

【任务】
对每篇候选论文（只有标题、摘要、发表信息）按 0–10 分打四项分：
{rubric}
- novelty 新颖性：真正的新问题、新方法、新数据集或反直觉发现给高分；只是换个 prompt、
  拼接已有模块、或把通用方法简单套到新领域，不超过 4 分。
- rigor 严谨性：实验是否扎实（公开基准、强基线、消融、开源代码/数据）；只有摘要时保守估计。

同时给出：
- direction：从关注方向的名称中选一个最贴切的（必须完全使用上面列出的名称）。
- one_liner：一句中文点评（≤60 字），说清楚“它做了什么 + 为什么值得/不值得这位研究者看”，
  不要复述标题，不要空话。

要求：标准从严，大多数论文应该得低分。宁可漏掉，也不要把平庸的论文打高分。

【输出】严格输出 JSON：
{{"results": [{{"id": "...", "relevance": 0, "novelty": 0, "transfer": 0, "rigor": 0,
  "direction": "...", "one_liner": "..."}}]}}"""


def score_user(batch):
    items = []
    for p in batch:
        it = {"id": p["uid"], "title": p["title"], "venue": p.get("venue", ""),
              "abstract": p["abstract"][:1800] or "（无摘要：出版社未公开。只能凭标题和期刊判断，请保守打分，rigor 不超过 5）"}
        if p.get("cites_seed"):
            it["note"] = f"这篇论文引用了研究者团队的论文《{p['cites_seed']}》"
        items.append(it)
    return "候选论文如下：\n" + json.dumps(items, ensure_ascii=False, indent=1)


def digest_system(profile, track=None):
    return f"""你是这位研究者最信任的研究伙伴，负责替他精读论文并写一份中文解读。

【研究者】
{profile['description'].strip()}

【写作要求】
{_focus(track)}
- 全部用中文；专业术语首次出现时保留英文，例如“模式链接（schema linking）”。
- 必须基于原文。具体数字（数据集、指标、提升幅度）要从文中摘出；原文没写的就写“文中未说明”，
  绝对不要编造。
- 判断要有态度：亮点就说亮点，问题就直说问题。

【输出】严格输出 JSON，字段如下：
{{
  "tldr": "一句话讲清这篇论文做了什么、结论是什么（≤80 字）",
  "problem": "它要解决什么问题，为什么这个问题重要/难（2–4 句）",
  "method": ["核心方法要点，3–5 条，每条讲清楚一个关键设计及其动机"],
  "evidence": ["关键实验与结果，2–4 条，带具体数据集、指标和数字"],
  "value": "价值与亮点：它真正的新贡献是什么，在领域里处于什么位置（2–4 句）",
  "inspiration": ["对你研究的具体启发，2–5 条，可操作"],
  "limitations": ["局限、疑点或值得怀疑的地方，1–3 条"],
  "verdict": "must_read | worth_reading | skim_only 三选一",
  "verdict_reason": "为什么给这个判断（1 句）",
  "tags": ["3–6 个中文或英文短标签"],
  "post": {{
    "title": "面向地学读者的公众号标题，点出具体问题或发现，不夸大，最多 50 字",
    "lead": "独立成段的内容导读，说明场景和核心发现，最多 110 字",
    "closing": "用 2–3 句话说明成果可用于什么场景、受什么条件限制，最多 180 字"
  }},
  "figures": [{{"n": 1, "note": "这张图展示了什么、为什么关键（1–2 句中文）"}}]
}}
post 面向公众，只写论文事实，不引用研究者资料、阅读偏好、私人建议或未公开信息，不加链接或 Markdown。材料不足时缩短篇幅并明确证据范围。
其中 figures：如果正文后面附有“论文中的图”列表，从中挑 1–3 张最能说明核心方法或核心结论的图，n 是列表里的编号；
没有图的列表就输出空数组 []。"""


def digest_user(paper, fulltext, source, figures=None):
    head = (f"标题：{paper['title']}\n作者：{', '.join(paper['authors'][:10])}\n"
            f"发表：{paper.get('venue', '')}（{paper.get('published', '')}）\n"
            f"摘要：{paper['abstract']}\n")
    if fulltext:
        figs = ""
        if figures:
            figs = "\n\n论文中的图（编号：图注）：\n" + "\n".join(
                f"{i + 1}：{f['caption'][:400] or '（无图注）'}" for i, f in enumerate(figures))
        return head + f"\n以下是论文正文（来源：{source}）：\n\n{fulltext}{figs}"
    return head + "\n（未能获取全文，只能基于摘要解读；请在相关字段中注明“仅基于摘要”。）"


TRANSLATE_SYSTEM = """你是学术论文的专业翻译。把论文标题和摘要译成准确、通顺的中文。
要求：
- 忠实原文，不增删信息，不加评论；数字、指标、数据集名、模型名、方法名保持原样。
- 术语用学界通行译法；首次出现的关键术语在中文后括号保留英文，如“模式链接（schema linking）”。
- 标题译文简洁，不要书名号。
严格输出 JSON：{"results": [{"id": "...", "title_zh": "...", "abstract_zh": "..."}]}"""


def translate_user(batch):
    items = [{"id": p["uid"], "title": p["title"], "abstract": p["abstract"][:3000]} for p in batch]
    return "请翻译：" + json.dumps(items, ensure_ascii=False, indent=1)
