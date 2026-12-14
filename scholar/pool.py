"""候选池与“每日保底”：新论文不够的日子，用近两周打过分但没入选的论文补位。

- 每天打分后，没入选但分数不太低（≥ pool_min_score）的论文进池（加密保存在 state/pool.json，最多留 pool_days 天）
- 当天精读少于 min_deep 或总数少于 min_total 时，从池里挑分数最高的补上，并标记 fill=True（页面显示“补位”）
- python -m scholar.pool rebuild            从近两周的检索结果重建候选池（首次启用 / 补救用）
- python -m scholar.pool fill 2026-11-29    给某一天补位
"""
import datetime as dt
import sys
from concurrent.futures import ThreadPoolExecutor

import yaml

from . import sources, vault
from .enrich import enrich
from .util import ROOT, log, read_json

STATE = ROOT / "state"
POOL = STATE / "pool.json"
QUALITY_BONUS = {"A": 0.8, "B": 0.3, "C": 0.0}


def load_pool(today, days=21):
    pool = vault.load(POOL, {})
    cutoff = (today - dt.timedelta(days=days)).isoformat()
    return {k: v for k, v in pool.items() if (v.get("pooled_at") or "") >= cutoff}


def save_pool(pool):
    vault.save(POOL, pool)


def add_to_pool(pool, papers, today, public):
    for p in papers:
        if p["uid"] not in pool:
            pool[p["uid"]] = {**public(p), "pooled_at": today.isoformat()}


def _rank(p):
    return p["score"] + QUALITY_BONUS.get(p.get("quality"), 0)


def fill_minimum(llm, cfg, deep, skim, pool, have_deep=0, have_total=0, track="geosql"):
    """不够保底数量时从候选池补位（原地修改 pool）。返回新的 deep, skim。"""
    sel = cfg["select"]
    need_deep = max(0, sel.get("min_deep", 1) - have_deep - len(deep))
    shown = {p["uid"] for p in deep + skim}
    elsewhere = _displayed_keys()
    cands = sorted((p for p in pool.values() if p["uid"] not in shown and not _is_shown(p, elsewhere)
                    and (p.get("track") or "geosql") == track),
                   key=lambda p: -p["score"])
    if need_deep:
        # 候选：今天的速览（分数够、只是发表质量没达标）+ 候选池
        today_skim = [p for p in skim if p["score"] >= sel.get("fill_deep_min", 5.5)]
        dc = today_skim + [p for p in cands if p["score"] >= sel.get("fill_deep_min", 5.5)][:8]
        enrich(llm, dc, cfg)
        allowed = set(sel.get("deep_quality", ["A", "B"]))
        dc.sort(key=lambda p: ((p.get("quality") or "C") not in allowed, -_rank(p)))  # 质量够的优先，其次按分数
        for p in dc[:need_deep]:
            if p in skim:            # 今天的论文升为精读
                skim.remove(p)
                p["promoted"] = True
            else:                    # 从候选池补位
                p["fill"] = True
                pool.pop(p["uid"], None)
            deep.append(p)
    shown = {p["uid"] for p in deep + skim}
    need_total = max(0, sel.get("min_total", 3) - have_total - len(deep) - len(skim))
    if need_total:
        sc = [p for p in cands if p["uid"] not in shown and p["score"] >= sel.get("fill_skim_min", 5.0)][:need_total]
        enrich(llm, sc, cfg)
        for p in sc:
            p["fill"] = True
            skim.append(p)
            pool.pop(p["uid"], None)
    n = sum(1 for p in deep + skim if p.get("fill"))
    if n:
        log(f"filled {n} paper(s) from the candidate pool (pool size now {len(pool)})")
    return deep, skim


# ---------------- 重建候选池 / 给某天补位 ----------------
def _displayed_keys():
    """已经展示过的论文：按 uid 和标准化标题都记一遍（同一篇论文在不同来源里 uid 可能不同）。"""
    from .main import DATA
    from .util import norm_title
    keys = set()
    for f in (DATA / "daily").glob("*.json"):
        d = vault.load(f, None) or {}
        for p in d.get("deep", []) + d.get("skim", []):
            keys.update({p["uid"], "t:" + norm_title(p["title"])})
    return keys


def _is_shown(p, keys):
    from .util import norm_title
    return p["uid"] in keys or "t:" + norm_title(p["title"]) in keys


def rebuild(cfg, days=14):
    """把近 days 天检索到、打过分、但从没展示过的论文重新打分，放进候选池。"""
    from .access import recover_abstracts
    from .llm import LLM
    from .main import candidates, llm_score, public

    today = dt.date.today()
    f = cfg["fetch"]
    since = today - dt.timedelta(days=days)
    raw = sources.fetch_arxiv(f["arxiv_queries"], since, f.get("arxiv_max_results", 150))
    raw += sources.fetch_openalex(f["openalex_queries"], since)
    raw += sources.fetch_scopus(f.get("scopus_queries") or [], since)
    raw += sources.fetch_citing_papers(cfg.get("team_papers") or [], today - dt.timedelta(days=60))
    papers = sources.dedupe([p for p in raw if p["title"]])
    seen = set(read_json(STATE / "seen.json", []))
    shown = _displayed_keys()
    old = [p for p in papers if not _is_shown(p, shown) and any(k in seen for k in sources.seen_keys(p))]
    cands, _ = candidates(old, cfg)
    log(f"rebuild pool: {len(papers)} recent → {len(old)} scored before but never shown → {len(cands)} after prefilter")
    llm = LLM(cfg["llm"])
    recover_abstracts(cands)
    scored = llm_score(llm, cands, cfg)
    pool = load_pool(today)
    keep = [p for p in scored if p["score"] >= cfg["select"].get("pool_min_score", 4.5)]
    add_to_pool(pool, keep, today, public)
    save_pool(pool)
    log(f"pool rebuilt: {len(keep)} added, {len(pool)} total, cost {llm.cost()}")


def fill_day(cfg, date):
    """给已经生成的某一天补位（精读写解读、翻译），并更新索引。"""
    from .llm import LLM
    from .main import DATA, digest, public, translate, update_index

    path = DATA / "daily" / f"{date}.json"
    day = vault.load(path, None)
    if not day:
        raise SystemExit(f"{date} 还没有数据")
    llm = LLM(cfg["llm"])
    pool = load_pool(dt.date.fromisoformat(date))
    skim = list(day["skim"])           # 当天已有的速览也参与“保底精读”的挑选
    deep, skim = fill_minimum(llm, cfg, [], skim, pool, len(day["deep"]), len(day["deep"]))
    with ThreadPoolExecutor(4) as ex:
        for p, d in zip(deep, ex.map(lambda p: digest(llm, p, cfg), deep)):
            p["digest"] = d
    ok_deep = [p for p in deep if p.get("digest")]
    for p in deep:
        if not p.get("digest") and p.get("fill"):  # 补位的解读失败就放回池里
            pool[p["uid"]] = {**public(p), "pooled_at": date}
    for p in deep:
        if not p.get("digest") and p.get("promoted"):  # 升格失败：放回速览
            p.pop("promoted", None)
            skim.append(p)
    translate(llm, ok_deep + skim, cfg)
    day["deep"] += [public(p) for p in ok_deep]
    day["skim"] = [public(p) for p in skim]
    cost = llm.cost() or {"usd": 0}
    old = (day.get("stats") or {}).get("cost") or {}
    day.setdefault("stats", {})["cost"] = {**cost, "usd": round(cost["usd"] + (old.get("usd") or 0), 4),
                                         "estimated": bool(old.get("estimated"))}
    day["stats"]["deep"], day["stats"]["skim"] = len(day["deep"]), len(day["skim"])
    vault.save(path, day)
    update_index(date, day)
    save_pool(pool)
    log(f"{date}: now {len(day['deep'])} deep, {len(day['skim'])} skim, cost {cost}")


if __name__ == "__main__":
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    if len(sys.argv) >= 2 and sys.argv[1] == "rebuild":
        rebuild(cfg)
    elif len(sys.argv) == 3 and sys.argv[1] == "fill":
        fill_day(cfg, sys.argv[2])
    else:
        print(__doc__)
