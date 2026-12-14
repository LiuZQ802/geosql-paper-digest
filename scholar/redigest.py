"""重写某天的精读解读（修复截断、补关键图）。不改变论文列表，不推送微信。

用法：
  python -m scholar.redigest 2026-12-14            # 只重写有问题的（截断、缺图且有图可用的都算）
  python -m scholar.redigest 2026-12-14 --all      # 全部重写
"""
import argparse
from concurrent.futures import ThreadPoolExecutor

import yaml

from . import vault
from .llm import LLM
from .main import DATA, digest, digest_problems, track_configs, update_index
from .util import ROOT, log


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("date")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    tracks = {t["id"]: t for t in track_configs(cfg)}
    path = DATA / "daily" / f"{args.date}.json"
    day = vault.load(path, None)
    if not day:
        raise SystemExit(f"没有 {args.date} 的数据")
    def has_fig_source(p):  # 只有 arXiv HTML 和 nature.com 能拿到图
        return bool(p.get("arxiv_id")) or "nature.com/articles/" in (p.get("url") or "")

    todo = [p for p in day["deep"] if args.all or not p.get("digest") or digest_problems(p["digest"])
            or (not p.get("figures") and has_fig_source(p))]
    log(f"redigest {args.date}: {len(todo)}/{len(day['deep'])} deep papers")
    llm = LLM(cfg["llm"])

    def run(p):
        tc = tracks.get(p.get("track") or "geosql") or tracks["geosql"]
        p.setdefault("authors", [])
        p.setdefault("abstract", "")
        d = digest(llm, p, tc)
        p.pop("_fulltext", None)
        p.pop("_figures", None)
        p.pop("_soup", None)
        return p, d

    done = 0
    with ThreadPoolExecutor(cfg["llm"].get("concurrency", 4)) as ex:
        for p, d in ex.map(run, todo):
            if d:  # 失败的保留原解读
                p["digest"] = d
                done += 1
    vault.save(path, day)
    update_index(args.date, day)
    log(f"redigest done: {done}/{len(todo)} rewritten, "
        f"{sum(1 for p in day['deep'] if p.get('figures'))} papers now have key figures")


if __name__ == "__main__":
    main()
