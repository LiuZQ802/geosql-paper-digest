"""每日流水线：检索 → 去重 → 关键词粗筛 → LLM 打分 → 读全文精读 → 写入网页数据。

用法：
  python -m scholar.main                 # 正式运行（需要环境变量 LLM_API_KEY）
  python -m scholar.main --no-llm        # 只测试检索和粗筛，不调用 LLM、不记录已读
  python -m scholar.main --date 2026-11-14
"""
import argparse
import datetime as dt
import re
import time
from concurrent.futures import ThreadPoolExecutor

import yaml

from . import notify, prompts, semantic, sources, vault
from .access import find_oa_pdfs, recover_abstracts
from .enrich import enrich
from .pool import add_to_pool, fill_minimum, load_pool, save_pool
from .fulltext import get_fulltext
from .llm import LLM, USAGE
from .util import ROOT, log, read_json, write_json

CODE_RX = re.compile(r"https?://(?:www\.)?(?:github\.com|gitlab\.com|huggingface\.co)/[\w.-]+/[\w.-]+", re.I)
CODE_SKIP = ("github.com/features", "github.com/about", "github.com/pricing")

DATA = ROOT / "web" / "data"
STATE = ROOT / "state"


# ---------------- 关键词粗筛 ----------------

def _results(res):
    """模型返回的 results：只取字典项（偶尔会返回字符串列表或其他格式，跳过而不是崩溃）。"""
    items = res.get("results") if isinstance(res, dict) else None
    return [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []

def compile_terms(terms):
    out = []
    for term, w in terms.items():
        term = term.strip().lower()
        prefix = term.endswith("*")
        term = term.rstrip("*").strip()
        pat = r"\b" + re.escape(term).replace(r"\ ", r"[\s\-]+") + ("" if prefix else r"\b")
        out.append((term, re.compile(pat, re.I), float(w)))
    return out


def prefilter(papers, cfg):
    terms = compile_terms(cfg["terms"])
    kept = []
    for p in papers:
        text = f"{p['title']} {p['title']} {p['abstract']}"  # 标题算两次，更重要
        hits = [(t, w) for t, rx, w in terms if rx.search(text)]
        p["pre_score"] = round(sum(w for _, w in hits), 1)
        p["pre_hits"] = [t for t, _ in hits]
        if p.get("cites_seed"):  # 引用了团队论文的新文章：直接放行并加权
            p["pre_score"] += 10
            p["pre_hits"].insert(0, f"引用 {p['cites_seed']}")
        if p["pre_score"] >= cfg["min_score"]:
            kept.append(p)
    kept.sort(key=lambda p: -p["pre_score"])
    return kept


def candidates(papers, cfg):
    """关键词粗筛 + 语义粗筛，返回送去 LLM 打分的候选（最多 max_candidates 篇）。

    语义分 sem = 论文与研究兴趣锚点的向量相似度（scholar/semantic.py）：
    - 关键词没命中、但 sem ≥ rescue 的捞回来（换了说法的相关论文）
    - 关键词命中、但 sem < drop 的剔掉（摘要里顺带提了 GIS/spatial 的无关论文）
    - 引用了团队论文的一律保留；超过上限时按 sem 排序截断
    向量服务不可用时退回纯关键词。
    """
    cap = cfg["llm"].get("max_candidates", 120)
    sc = cfg.get("semantic") or {}
    if not cfg.get("prefilter"):  # 新方向没有关键词规则：只看语义分
        if not semantic.score(papers, sc):
            return papers[:cap], {"semantic": False}
        keep = sorted((p for p in papers if p["sem"] >= sc.get("keep_above", 0.45)), key=lambda p: -p["sem"])
        log(f"semantic prefilter: {len(papers)} → {len(keep)} (≥{sc.get('keep_above', 0.45)}) → cap {cap}")
        return keep[:cap], {"semantic": True}
    kw = prefilter(papers, cfg["prefilter"])
    if not sc.get("enabled", True) or not semantic.score(papers, sc):
        return kw[:cap], {"semantic": False}
    kw_ids = {p["uid"] for p in kw}
    drop, rescue = sc.get("drop_below", 0.40), sc.get("rescue_above", 0.50)
    keep = [p for p in papers if p.get("cites_seed")
            or (p["uid"] in kw_ids and p["sem"] >= drop) or p["sem"] >= rescue]
    keep.sort(key=lambda p: (not p.get("cites_seed"), -p["sem"]))
    info = {"semantic": True, "keyword": len(kw),
            "rescued": sum(p["uid"] not in kw_ids for p in keep),
            "dropped": sum(p["sem"] < drop and not p.get("cites_seed") for p in kw)}
    log(f"semantic prefilter: keyword {info['keyword']} - dropped {info['dropped']} + rescued {info['rescued']}"
        f" = {len(keep)} → cap {cap}")
    return keep[:cap], info


# ---------------- LLM 打分 ----------------
def final_score(s, weight):
    raw = 0.4 * s["relevance"] + 0.25 * s["transfer"] + 0.2 * s["novelty"] + 0.15 * s["rigor"]
    return round(raw * (0.6 + 0.4 * weight), 2)


def llm_score(llm, papers, cfg):
    profile, lcfg = cfg["profile"], cfg["llm"]
    weights = {d["name"]: d.get("weight", 1.0) for d in profile["directions"]}
    system = prompts.score_system(profile, cfg.get("rubric"))
    by_id = {p["uid"]: p for p in papers}
    bs = lcfg.get("score_batch_size", 8)
    batches = [papers[i:i + bs] for i in range(0, len(papers), bs)]

    def run(batch):
        try:
            return llm.chat_json(lcfg["score_model"], system, prompts.score_user(batch),
                                 max_tokens=3000, temperature=0)
        except RuntimeError:
            return {}

    done = 0
    with ThreadPoolExecutor(lcfg.get("concurrency", 4)) as pool:
        for res in pool.map(run, batches):
            done += 1
            log(f"scored batch {done}/{len(batches)}")
            _apply_scores(res, by_id, weights)
    return [p for p in papers if "score" in p]


def _apply_scores(res, by_id, weights):
    for r in _results(res):
        p = by_id.get(r.get("id"))
        if not p:
            continue
        s = {k: float(r.get(k, 0) or 0) for k in ("relevance", "novelty", "transfer", "rigor")}
        direction = r.get("direction") if r.get("direction") in weights else "其他"
        p.update(scores=s, direction=direction, one_liner=r.get("one_liner", ""),
                 score=final_score(s, weights.get(direction, 0.5)))


# ---------------- 选择 ----------------
QUALITY_BONUS = {"A": 0.8, "B": 0.3, "C": 0.0}


def select(shortlist, sel):
    """精读 = 分数够 + 发表质量够（顶会顶刊，或好单位的预印本）；其余进速览。"""
    allowed = set(sel.get("deep_quality", ["A", "B"]))
    eligible = [p for p in shortlist
                if p["score"] >= sel["deep_min_score"] and (p.get("quality") or "C") in allowed]
    eligible.sort(key=lambda p: -(p["score"] + QUALITY_BONUS.get(p.get("quality"), 0)))
    deep = eligible[: sel["max_deep"]]
    skim = [p for p in shortlist if p not in deep][: sel["max_skim"]]
    return deep, skim


# ---------------- 精读 ----------------
def digest(llm, paper, cfg):
    lcfg = cfg["llm"]
    if "_fulltext" not in paper:  # 信息补全阶段通常已经抓过，复用
        paper["_fulltext"] = get_fulltext(paper, lcfg.get("fulltext_max_chars", 60000))
    text, src = paper["_fulltext"]
    log(f"digest [{src}] {paper['title'][:70]}")
    if text and not paper.get("code_url"):
        paper["code_url"] = find_code_url(text[:20000])  # 只看正文前部，避免抓到参考文献里别人的仓库
    figs = paper.get("_figures") or []
    d = None
    for attempt in range(2):  # 看起来被截断（多出奇怪字段、句子说一半）就重写一次
        try:
            d = llm.chat_json(lcfg["digest_model"], prompts.digest_system(cfg["profile"], cfg),
                              prompts.digest_user(paper, text, src, figs), max_tokens=4600, temperature=0.3)
        except RuntimeError:
            return None
        bad = digest_problems(d)
        if not bad:
            break
        log(f"digest looks truncated ({', '.join(bad[:4])}), {'retrying' if attempt == 0 else 'keeping anyway'}")
    picks = []
    for f in d.pop("figures", None) or []:
        try:
            k = int(f.get("n")) - 1
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= k < len(figs) and figs[k]["url"] not in [x["url"] for x in picks]:
            picks.append({**figs[k], "note": str(f.get("note") or "")})
    if picks:
        paper["figures"] = picks[:3]
    # Only attach a model label when every possible route is a known Qwen replica.
    post = d.pop("post", None)
    routes = lcfg["digest_model"]
    routes = routes if isinstance(routes, list) else [routes]
    limits = {"title": 64, "lead": 120, "closing": 350}
    if (routes and set(routes) <= {"Qwen4-35B-A3B", "Qwen4-35B-A3B-2"}
            and isinstance(post, dict)
            and all(isinstance(post.get(k), str) and 0 < len(post[k].strip()) <= n for k, n in limits.items())):
        d["post"] = {**{k: post[k].strip() for k in limits}, "model": "Qwen4-35B-A3B"}
    d["fulltext_source"] = src
    return d


DIGEST_KEYS = {"tldr", "problem", "method", "evidence", "value", "inspiration", "limitations", "verdict",
               "verdict_reason", "tags", "figures", "fulltext_source", "post"}
_END = tuple("。！？；）」”.!?)%】…>")


def digest_problems(d):
    """检查解读是否像被截断：多出预期之外的字段、空条目、或者多处句子没说完。"""
    bad = [f"字段 {k!r}" for k in d if k not in DIGEST_KEYS]
    cut = 0
    for k in ("tldr", "problem", "method", "evidence", "value", "inspiration", "limitations", "verdict_reason"):
        v = d.get(k)
        for x in (v if isinstance(v, list) else [v]):
            if not isinstance(x, str) or not x.strip():
                bad.append(f"{k} 为空")
            elif len(x) > 15 and not x.strip().endswith(_END):
                cut += 1
    if cut >= 2:
        bad.append(f"{cut} 处句子没说完")
    return bad


def find_code_url(text):
    for m in CODE_RX.finditer(text or ""):
        url = m.group(0).rstrip(".,;)")
        if not any(s in url.lower() for s in CODE_SKIP):
            return url
    return None


# ---------------- 中文翻译 ----------------
def translate(llm, papers, cfg, batch_size=4):
    """给要展示的论文补中文标题和中文摘要（只翻译最终入选的，省钱）。"""
    todo = [p for p in papers if not p.get("title_zh") or (p.get("abstract") and not p.get("abstract_zh"))]
    batches = [todo[i:i + batch_size] for i in range(0, len(todo), batch_size)]
    by_id = {p["uid"]: p for p in todo}

    def run(batch):
        try:
            return llm.chat_json(cfg["llm"].get("aux_model", cfg["llm"]["score_model"]), prompts.TRANSLATE_SYSTEM,
                                 prompts.translate_user(batch), max_tokens=8000, temperature=0)
        except RuntimeError:
            return {}

    with ThreadPoolExecutor(cfg["llm"].get("concurrency", 4)) as pool:
        for res in pool.map(run, batches):
            for r in _results(res):
                p = by_id.get(r.get("id"))
                if p and r.get("title_zh"):
                    p["title_zh"] = r["title_zh"]
                    if r.get("abstract_zh") and p.get("abstract"):
                        p["abstract_zh"] = r["abstract_zh"]
    log(f"translated {sum(1 for p in todo if p.get('title_zh'))}/{len(todo)}")


# ---------------- 输出 ----------------
PUBLIC_FIELDS = ["uid", "arxiv_id", "doi", "title", "title_zh", "authors", "venue", "published", "url",
                 "pdf_url", "code_url", "cites_seed", "sources", "abstract", "abstract_zh", "scores", "score",
                 "direction", "one_liner", "digest", "people", "venue_norm", "venue_status", "venue_tier",
                 "venue_src", "venue_full", "venue_abbr", "venue_kind", "venue_track",
                 "inst_tier", "quality", "quality_reason", "no_abstract", "abstract_src", "fill", "promoted",
                 "track", "article_type", "sem", "figures"]


def public(p):
    out = {k: p.get(k) for k in PUBLIC_FIELDS if p.get(k) is not None}
    out["authors"] = p["authors"][:10]
    return out


def _count_tracks(day):
    out = {}
    for p in day["deep"] + day["skim"]:
        out[p.get("track") or "geosql"] = out.get(p.get("track") or "geosql", 0) + 1
    return out


def update_index(date_str, day, tracks=None):
    idx = vault.load(DATA / "index.json", {"days": []})
    if tracks:  # 方向列表（id、名称、顺序），网页据此画方向标签
        idx["tracks"] = tracks
    idx["days"] = [d for d in idx["days"] if d["date"] != date_str]
    idx["days"].append({
        "date": date_str, "deep": len(day["deep"]), "skim": len(day["skim"]),
        "top": [p["title"] for p in sorted(day["deep"], key=lambda p: (p.get("track") or "geosql") != "geosql")[:3]],
        "tracks": _count_tracks(day),
        "cost_usd": (day["stats"].get("cost") or {}).get("usd"),
        "cost_est": (day["stats"].get("cost") or {}).get("estimated", False),
        "preview": day.get("preview", False)})
    idx["days"].sort(key=lambda d: d["date"], reverse=True)
    idx["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    vault.save(DATA / "index.json", idx)


def _deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def track_configs(cfg):
    """把配置展开成方向列表（按处理顺序）：期刊全收 → 主方向 → 其余方向。
    每个方向是一份完整的 cfg（继承 llm / quality 等全局配置），流水线代码对所有方向一视同仁。"""
    mt = cfg.get("main_track") or {"id": "geosql", "name": "GeoSQL"}
    main_t = {**cfg, "id": mt["id"], "name": mt["name"], "mode": "search", "main": True}
    d = cfg.get("track_defaults") or {}
    self_hosted = list((cfg["llm"].get("endpoints") or {}).keys())
    others = []
    for t in cfg.get("tracks") or []:
        llm_cfg = {**cfg["llm"], "max_candidates": t.get("max_candidates", d.get("max_candidates", 150))}
        if self_hosted:  # 新方向只用自建模型：不产生中转站费用
            for k in ("score_model", "aux_model", "digest_model"):
                llm_cfg[k] = self_hosted
        others.append({
            **cfg, "id": t["id"], "name": t["name"], "main": False,
            "mode": t.get("mode", d.get("mode", "search")),
            "journal": t.get("journal"), "lookback_days": t.get("lookback_days", 7),
            "max_per_run": t.get("max_per_run", 10),
            "profile": t["profile"], "rubric": t.get("rubric"), "digest_focus": t.get("digest_focus"),
            "fetch": _deep_merge(d.get("fetch") or {}, t.get("fetch")),
            "prefilter": None,
            "semantic": {**{k: v for k, v in cfg["semantic"].items() if k not in ("anchors",)},
                         **(d.get("semantic") or {}), **(t.get("semantic") or {})},
            "select": _deep_merge(d.get("select") or {}, t.get("select")),
            "llm": llm_cfg, "seeds": [], "team_papers": []})
    first = [t for t in others if t["mode"] == "journal_all"]
    return first + [main_t] + [t for t in others if t["mode"] != "journal_all"]


def _seen_keys(tc, p):
    """“已读”按方向分开记：主方向沿用旧格式；其他方向加前缀，同一篇论文可以被不同方向各评估一次。"""
    keys = sources.seen_keys(p)
    return keys if tc["main"] else [f"{tc['id']}|{k}" for k in keys]


def fetch_track(tc, today, args):
    f = tc["fetch"]
    if tc["mode"] in ("journal_all", "journal_filter"):
        from . import nature
        js = tc["journal"] if isinstance(tc["journal"], list) else [tc["journal"]]  # 可以是多本期刊
        since = today - dt.timedelta(days=tc["lookback_days"])
        return [p for j in js for p in nature.fetch_journal(j["code"], j["name"], since)]
    raw = []
    raw += sources.fetch_arxiv(f.get("arxiv_queries") or [], today - dt.timedelta(days=f["arxiv_lookback_days"]),
                               f.get("arxiv_max_results", 150))
    raw += sources.fetch_openalex(f.get("openalex_queries") or [],
                                  today - dt.timedelta(days=f["openalex_lookback_days"]))
    if tc["main"]:
        raw += sources.fetch_s2_recommendations(tc.get("seeds") or [],
                                                today - dt.timedelta(days=f["s2_lookback_days"]))
        raw += sources.fetch_scopus(f.get("scopus_queries") or [],
                                    today - dt.timedelta(days=args.scopus_days or f.get("scopus_lookback_days", 7)))
        raw += sources.fetch_citing_papers(tc.get("team_papers") or [],
                                           today - dt.timedelta(days=f.get("citation_lookback_days", 60)))
    return raw


def run_track(tc, llm, today, seen, shown, old_day, args):
    """跑一个方向的完整流水线。返回 (deep, skim, stats)；deep/skim 已打上 track 标记。"""
    t0, tid, sel = time.time(), tc["id"], tc["select"]
    log(f"===== track {tid} · {tc['name']} ({tc['mode']}) =====")
    from .pool import _is_shown
    raw = fetch_track(tc, today, args)
    for p in raw:
        p["code_url"] = p.get("code_url") or find_code_url(f"{p['abstract']} {p.get('comment', '')}")
        p["track"] = tid
    papers = sources.dedupe([p for p in raw if p["title"]])
    fresh = [p for p in papers if not any(k in seen for k in _seen_keys(tc, p)) and not _is_shown(p, shown)]
    log(f"[{tid}] fetched {len(raw)} → unique {len(papers)} → new {len(fresh)}")
    stats = {"name": tc["name"], "fetched": len(raw), "unique": len(papers), "unseen": len(fresh)}

    if tc["mode"] == "journal_all":
        from . import nature
        cands = sorted(fresh, key=lambda p: p["published"])[: tc["max_per_run"]]  # 先处理积压的旧文章
        for p in cands:
            nature.fill_abstract(p)
    else:
        cands, sem_info = candidates(fresh, tc)
        if tc["mode"] == "journal_filter":
            pass  # 先凭标题 + 编辑简介打分，入选的再去文章页抓完整摘要（见下方 shortlist）
        elif not args.no_llm:
            recover_abstracts(cands)
        stats.update({k: v for k, v in sem_info.items() if k != "semantic"})
    stats["candidates"] = len(cands)
    if args.no_llm or not cands:
        stats.update(deep=0, skim=0, seconds=round(time.time() - t0))
        return [], [], stats

    ranked = sorted(llm_score(llm, cands, tc), key=lambda p: -p["score"])
    if tc["mode"] == "journal_all":
        deep, skim = list(ranked), []
        enrich(llm, deep, tc)
    else:
        shortlist = [p for p in ranked if p["score"] >= sel["skim_min_score"]][: sel.get("max_shortlist", 25)]
        if tc["mode"] == "journal_filter":
            from . import nature
            for p in shortlist:
                nature.fill_abstract(p)
        find_oa_pdfs(shortlist)
        enrich(llm, shortlist, tc)
        deep, skim = select(shortlist, sel)
        cpool = load_pool(today, sel.get("pool_days", 21))
        now = {p["uid"] for p in deep + skim}
        add_to_pool(cpool, [p for p in ranked if p["uid"] not in now
                            and p["score"] >= sel.get("pool_min_score", 4.5)], today, public)
        mine = [p for p in old_day["deep"] + old_day["skim"] if (p.get("track") or "geosql") == tid]
        have_deep = sum(1 for p in old_day["deep"] if (p.get("track") or "geosql") == tid)
        deep, skim = fill_minimum(llm, tc, deep, skim, cpool, have_deep, len(mine), track=tid)
    with ThreadPoolExecutor(tc["llm"].get("concurrency", 4)) as ex:
        for p, d in zip(deep, ex.map(lambda p: digest(llm, p, tc), deep)):
            p["digest"] = d
    failed = {p["uid"] for p in deep if not p.get("digest")}
    if failed:
        log(f"[{tid}] digest failed for {len(failed)} paper(s), will retry next run")
    if tc["mode"] != "journal_all":
        for p in deep:
            if p["uid"] in failed and p.get("fill"):
                cpool[p["uid"]] = {**public(p), "pooled_at": today.isoformat()}
        save_pool(cpool)
    deep = [p for p in deep if p["uid"] not in failed]
    try:
        translate(llm, deep + skim, tc)
    except Exception as e:  # noqa: BLE001  翻译失败不能连累已写好的解读
        log(f"[{tid}] translate failed:", e)
    for p in deep + skim:
        p["track"] = tid
    for p in cands:  # 打过分的记为本方向已读；解读失败的不记，下次重试
        if "score" in p and p["uid"] not in failed:
            seen.update(_seen_keys(tc, p))
    stats.update(scored=len(ranked), deep=len(deep), skim=len(skim), seconds=round(time.time() - t0))
    return deep, skim, stats


def _selfhosted_ok(llm, cfg):
    names = list((cfg["llm"].get("endpoints") or {}).keys())
    if not names:
        return False
    try:
        llm.chat_json(names, "只输出 JSON", '输出 {"ok": true}', max_tokens=200, retries=1)
        return True
    except RuntimeError as e:
        log("self-hosted models unavailable — extra tracks skipped today:", e)
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="日期 YYYY-MM-DD，默认今天")
    ap.add_argument("--no-llm", action="store_true", help="只检索和粗筛，不调用 LLM")
    ap.add_argument("--scopus-days", type=int, help="临时放宽 Scopus 回看天数（补检用）")
    ap.add_argument("--tracks", help="只跑这些方向（逗号分隔 id），默认全部")
    args = ap.parse_args()

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    today = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    t0 = time.time()
    tracks = track_configs(cfg)
    if args.tracks:
        want = set(args.tracks.split(","))
        tracks = [t for t in tracks if t["id"] in want]

    from .pool import _displayed_keys
    from .util import norm_title
    seen = set(read_json(STATE / "seen.json", []))
    shown = _displayed_keys()  # 以前任何方向展示过的论文，其他方向不再重复展示
    path = DATA / "daily" / f"{today.isoformat()}.json"
    old = vault.load(path, None)
    old_day = old if old and not old.get("preview") else {"deep": [], "skim": []}
    llm = None if args.no_llm else LLM(cfg["llm"])
    extra_ok = args.no_llm or _selfhosted_ok(llm, cfg)

    deep, skim, tstats = [], [], {}
    for tc in tracks:
        if not tc["main"] and not extra_ok:
            tstats[tc["id"]] = {"name": tc["name"], "skipped": "自建模型不可用"}
            continue
        try:
            d, s, st = run_track(tc, llm, today, seen, shown, old_day, args)
        except Exception as e:  # noqa: BLE001  一个方向出错不影响其他方向
            import traceback
            log(f"track {tc['id']} crashed:", e, traceback.format_exc()[-800:])
            tstats[tc["id"]] = {"name": tc["name"], "error": str(e)[:200]}
            continue
        deep += d
        skim += s
        tstats[tc["id"]] = st
        for p in d + s:  # 今天已被某个方向选中的，后面的方向不再选
            shown.update({p["uid"], "t:" + norm_title(p["title"])})
        if not args.no_llm:
            write_json(STATE / "seen.json", sorted(seen))  # 每个方向跑完就存，中途中断也不丢

    stats = {"fetched": sum(v.get("fetched", 0) for v in tstats.values()),
             "candidates": sum(v.get("candidates", 0) for v in tstats.values()),
             "scored": sum(v.get("scored", 0) for v in tstats.values()),
             "tracks": tstats, "deep": len(deep), "skim": len(skim), "seconds": round(time.time() - t0),
             "tokens": USAGE["prompt_tokens"] + USAGE["completion_tokens"], "llm_calls": USAGE["calls"]}
    if not args.no_llm:
        stats["cost"] = llm.cost()
        if stats["cost"]:
            log(f"cost ≈ ${stats['cost']['usd']:.3f} (relay quota)")

    # 同一天多次运行：合并而不是覆盖
    new_deep, new_skim = [public(p) for p in deep], [public(p) for p in skim]  # 本次新增（用于微信推送）
    if old and not old.get("preview") and not args.no_llm:
        old_cost = (old.get("stats") or {}).get("cost") or {}
        if old_cost.get("usd") is not None:
            new_cost = stats.get("cost") or {"usd": 0}
            stats["cost"] = {**new_cost, "usd": round(new_cost["usd"] + old_cost["usd"], 4),
                             "estimated": bool(old_cost.get("estimated"))}
        stats["tokens"] = stats.get("tokens", 0) + (old.get("stats") or {}).get("tokens", 0)
        stats["tracks"] = {**((old.get("stats") or {}).get("tracks") or {}), **tstats}
        known = {p["uid"] for p in old["deep"] + old["skim"]}
        new_deep = [p for p in new_deep if p["uid"] not in known]
        new_skim = [p for p in new_skim if p["uid"] not in known]
        deep = [*old["deep"], *new_deep]
        skim = [*old["skim"], *new_skim]
        stats["deep"], stats["skim"] = len(deep), len(skim)
    else:
        deep, skim = new_deep, new_skim
    deep.sort(key=lambda p: -p.get("score", 0))
    skim.sort(key=lambda p: -p.get("score", 0))

    day = {"date": today.isoformat(), "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "stats": stats, "deep": deep, "skim": skim}
    if args.no_llm:
        day["preview"] = True
        log(f"preview only (not saved): {stats}")
        return
    vault.save(path, day)
    update_index(today.isoformat(), day, [{"id": t["id"], "name": t["name"]} for t in
                                          sorted(track_configs(cfg), key=lambda t: not t["main"])])
    log(f"done: {len(deep)} deep, {len(skim)} skim, {stats['tokens']} tokens, {stats['seconds']}s → {path}")
    names = {t["id"]: t["name"] for t in track_configs(cfg)}
    notify.daily(today.isoformat(), new_deep, new_skim, ((stats.get("cost") or {}).get("usd")), names)


if __name__ == "__main__":
    main()
