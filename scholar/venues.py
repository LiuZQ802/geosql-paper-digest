"""发表场所分级：CCF 推荐目录（第七版，2026）+ 中科院期刊分区表（2025 升级版，最后一版）。

规则（取两者中较高的一档）：
  top   = CCF-A，或中科院大类 1 区，或 Nature 系列期刊
  good  = CCF-B，或中科院大类 2 区
  other = 在目录里但低于上述档次（CCF-C、中科院 3/4 区）、预印本，
          以及会议的 workshop / Findings / 短文（CCF 只认可主会正式长文）
两个目录都查不到的期刊/会议：按 config quality.unlisted 处理（model = 用模型判断并标注；other = 一律 other）。

数据来自 ShowJCR 整理的原始表（github.com/hitfyd/ShowJCR），转成 ref/venues.json 随仓库提交。

用法：
  python -m scholar.venues build      # 重新下载两张表，生成 ref/venues.json
  python -m scholar.venues regrade    # 用目录重算所有已保存论文的发表档次和 A/B/C
  python -m scholar.venues test "Expert Systems with Applications" [简称] [journal|conference]
"""
import csv
import difflib
import io
import json
import re
import sys
from functools import lru_cache

from .util import ROOT, log

REF = ROOT / "ref" / "venues.json"
RAW = "https://raw.githubusercontent.com/hitfyd/ShowJCR/master/中科院分区表及JCR原始数据文件/"
CCF_FILE, CAS_FILE = "CCF2026-UTF8.csv", "FQBJCR2025-UTF8.csv"

# 常见写法 → CCF 目录里的简称
ALIAS = {"pvldb": "vldb", "proc vldb endow": "vldb", "kdd": "sigkdd", "the web conference": "www",
         "nips": "neurips", "esec fse": "fse esec", "fse": "fse esec", "ijcai ecai": "ijcai",
         # ACM 把部分顶会论文集改成期刊形式出版
         "pacmmod": "sigmod", "pacmmod sigmod": "sigmod", "proceedings of the acm on management of data": "sigmod",
         "pacmse": "fse esec", "pacmse fse": "fse esec", "proceedings of the acm on software engineering": "fse esec",
         "ieee big data": "ieee bigdata", "bigdata": "ieee bigdata"}


def norm(s):
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"\b(19|20)\d\d\b", " ", s)          # 年份
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"^(the|proceedings of the|proceedings of)\s+", "", s.strip())
    return re.sub(r"\s+", " ", s).strip()


def build():
    import requests
    out = {"source": "CCF 推荐国际学术会议和期刊目录（第七版，2026）；中科院期刊分区表 2025 升级版。"
                     "原始表来自 github.com/hitfyd/ShowJCR", "ccf": [], "cas": []}
    ccf = requests.get(RAW + CCF_FILE, timeout=60)
    ccf.raise_for_status()
    for r in csv.DictReader(io.StringIO(ccf.content.decode("utf-8-sig"))):
        kind = "conference" if "会议" in r["CCF推荐类别（国际学术刊物/会议）"] else "journal"
        out["ccf"].append([r["刊物名称"].strip(), re.sub(r"\s+", " ", r["Journal"]).strip(),
                           r["CCF推荐类型"][0], kind, r["领域"]])
    cas = requests.get(RAW + CAS_FILE, timeout=120)
    cas.raise_for_status()
    for r in csv.DictReader(io.StringIO(cas.content.decode("utf-8-sig"))):
        zone = (r["大类分区"] or "").strip()[:1]
        if not zone.isdigit():
            continue
        issn = [i for i in (r["ISSN/EISSN"] or "").split("/") if re.match(r"\d{4}-\d{3}[\dXx]$", i)]
        out["cas"].append([r["Journal"].strip(), issn, int(zone), r["Top"] == "是", r["大类"]])
    REF.parent.mkdir(exist_ok=True)
    REF.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"venues: CCF {len(out['ccf'])}, 中科院 {len(out['cas'])} → {REF}")


@lru_cache(1)
def _tables():
    d = json.loads(REF.read_text(encoding="utf-8"))
    ccf_full, ccf_abbr = {}, {}
    for abbr, full, rank, kind, field in d["ccf"]:
        e = {"abbr": abbr, "full": full, "rank": rank, "kind": kind, "field": field}
        if norm(full):
            ccf_full.setdefault(norm(full), []).append(e)
        if abbr:
            for a in {norm(abbr), norm(abbr.replace("/", " "))}:
                ccf_abbr.setdefault(a, []).append(e)
            for part in abbr.split("/"):  # FSE/ESEC 也能用 FSE、ESEC 单独查到
                ccf_abbr.setdefault(norm(part), []).append(e)
    cas_name, cas_issn = {}, {}
    for name, issns, zone, top, cat in d["cas"]:
        e = {"name": name, "zone": zone, "top": top, "cat": cat}
        cas_name[norm(name)] = e
        for i in issns:
            cas_issn[i.upper()] = e
    return ccf_full, ccf_abbr, cas_name, cas_issn


def _pick_ccf(cands, full, kind):
    cands = list({id(e): e for e in cands}.values())
    if kind in ("journal", "conference"):
        cands = [e for e in cands if e["kind"] == kind] or cands
    if len(cands) > 1 and full:  # 同简称多条（如 FSE、ASE、WWW）：用全称挑最像的
        cands.sort(key=lambda e: -difflib.SequenceMatcher(None, norm(full), norm(e["full"])).ratio())
    elif len(cands) > 1:         # 旧记录没有全称和类型：取档次高的（如 WWW 会议 A 类 vs 同名期刊 B 类）
        cands.sort(key=lambda e: e["rank"])
    return cands[0] if cands else None


def lookup(full="", abbr="", kind="", issns=()):
    """返回 {"ccf": 目录项或 None, "cas": 分区项或 None, "nature": bool}。"""
    ccf_full, ccf_abbr, cas_name, cas_issn = _tables()
    nf, na = norm(full), norm(abbr)
    ccf = _pick_ccf(ccf_full.get(nf, []), full, kind) if nf else None
    for key in (ALIAS.get(nf), ALIAS.get(na, na)):  # 全称或简称命中别名，按简称查
        if not ccf and key:
            ccf = _pick_ccf(ccf_abbr.get(key, []), "", "conference" if key in ALIAS.values() else kind)
    cas = None
    if kind != "conference":
        cas = next((cas_issn[i.upper()] for i in issns or () if i and i.upper() in cas_issn), None)
        cas = cas or (cas_name.get(nf) if nf else None) or (cas_name.get(na) if na and len(na) > 12 else None)
    nature = nf == "nature" or nf.startswith("nature ")
    return {"ccf": ccf, "cas": cas, "nature": nature}


def grade(info):
    """目录 → (venue_tier, 依据文字)；两个目录都没有时返回 (None, "")。"""
    marks, tiers = [], []
    if info["ccf"]:
        r = info["ccf"]["rank"]
        marks.append(f"CCF-{r}")
        tiers.append({"A": "top", "B": "good"}.get(r, "other"))
    if info["cas"]:
        z = info["cas"]["zone"]
        marks.append(f"中科院{z}区" + ("Top" if info["cas"]["top"] else ""))
        tiers.append({1: "top", 2: "good"}.get(z, "other"))
    if info["nature"]:
        marks.append("Nature 系列")
        tiers.append("top")
    if not tiers:
        return None, ""
    best = min(tiers, key=["top", "good", "other"].index)
    return best, " · ".join(marks)


def quality_of(venue_tier, inst_tier):
    if "top" in (venue_tier, inst_tier):
        return "A"
    if "good" in (venue_tier, inst_tier):
        return "B"
    return "C"


def apply(p, unlisted="model"):
    """按目录重算 p 的 venue_tier / venue_src / quality（原地修改）。p 里需已有模型给出的 venue 信息。"""
    status = p.get("venue_status")
    track = (p.get("venue_track") or "").lower()
    if not track:  # 旧记录没有 venue_track：从发表信息文字推断
        text = f'{p.get("venue_norm") or ""} {p.get("venue") or ""}'.lower()
        track = next((t for k, t in (("workshop", "workshop"), ("findings", "findings"), ("industry", "short"),
                                     ("demo", "short"), ("short paper", "short"), ("poster", "short"))
                      if k in text), "main")
    full = p.get("venue_full") or ""
    abbr = p.get("venue_abbr") or re.sub(r"\s*\b(19|20)\d\d\b.*$", "", p.get("venue_norm") or "").strip()
    if not full and p.get("venue") and "arxiv" not in (p.get("venue") or "").lower():
        full = p["venue"]  # 旧记录：数据源给的原始期刊名
    if status == "preprint" or not (full or abbr):
        tier, src = "other", "预印本"
    else:
        info = lookup(full, abbr, p.get("venue_kind") or "", p.get("_issn") or ())
        tier, src = grade(info)
        if tier and track != "main" and info["ccf"] and info["ccf"]["kind"] == "conference":
            tier, src = "other", src + "（非主会长文，不计）"
        if tier is None:
            if unlisted == "model":
                tier, src = p.get("venue_tier") or "other", "目录未收录，模型判断"
            else:
                tier, src = "other", "目录未收录"
    p["venue_tier"], p["venue_src"] = tier, src
    p["quality"] = quality_of(tier, p.get("inst_tier"))
    return p


def regrade():
    import yaml
    from . import vault
    from .main import DATA, update_index
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    unlisted = cfg.get("quality", {}).get("unlisted", "model")
    changed = total = 0
    for path in sorted((DATA / "daily").glob("*.json")):
        day = vault.load(path, None)
        if not day:
            continue
        n = 0
        for p in day.get("deep", []) + day.get("skim", []):
            if not p.get("quality"):
                continue
            total += 1
            before = (p.get("venue_tier"), p.get("quality"))
            apply(p, unlisted)
            n += before != (p.get("venue_tier"), p.get("quality"))
        if n:
            vault.save(path, day)
            update_index(path.stem, day)
        changed += n
        log(f"regrade {path.stem}: {n} changed")
    from .pool import POOL
    pool = vault.load(POOL, None)
    if pool:
        n = 0
        for p in pool.values():
            if p.get("quality"):
                total += 1
                before = (p.get("venue_tier"), p.get("quality"))
                apply(p, unlisted)
                n += before != (p.get("venue_tier"), p.get("quality"))
        if n:
            vault.save(POOL, pool)
        changed += n
        log(f"regrade pool: {n} changed")
    log(f"regrade done: {changed}/{total} papers changed tier or quality")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "build":
        build()
    elif cmd == "regrade":
        regrade()
    elif cmd == "test":
        a = sys.argv[2:] + ["", "", ""]
        info = lookup(a[0], a[1], a[2])
        print(info, grade(info))
    else:
        print(__doc__)
