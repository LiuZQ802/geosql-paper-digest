"""推送冲突时在“数据层面”合并，而不是让 git 合并加密文件。

本机和云端（或网页上传任务）可能同时改同一天的加密数据，git 无法按行合并密文。做法：
  1. 备份本次运行改过的数据文件（解密后的内容）
  2. git fetch + reset 到远程最新
  3. 把备份逐个合并进去：论文列表按 uid / 标题去重合并、花费累加、已读记录与候选池取并集
  4. 提交并推送；还冲突就重复

用法：
  python -m scholar.merge push "digest: 2026-12-13 (local)"   提交并推送（冲突时自动合并），本机和云端都用它
  python -m scholar.merge recover <commit>                    把某个没推上去的提交里的数据合并进当前工作区
"""
import json
import subprocess
import sys
import time
from pathlib import Path

from . import vault
from .util import ROOT, log, norm_title, read_json, write_json

DATA = ROOT / "web" / "data"
STATE = ROOT / "state"
TRACKED = ["web/data", "state"]


def git(*args, check=True):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r


def _key(p):
    return norm_title(p.get("title", ""))


def merge_days(a, b):
    """合并同一天的两份结果：同一篇论文只留一份（精读优先、有解读优先），花费与 token 相加。"""
    if not a:
        return b
    if not b:
        return a
    best = {}
    for kind in ("deep", "skim"):
        for p in a.get(kind, []) + b.get(kind, []):
            k = _key(p) or p["uid"]
            cur = best.get(k)
            rank = (kind == "deep" and bool(p.get("digest")), kind == "deep", p.get("score", 0))
            if cur is None or rank > cur[0]:
                best[k] = (rank, kind, p)
    deep = sorted((p for _, kind, p in best.values() if kind == "deep"), key=lambda p: -p.get("score", 0))
    skim = sorted((p for _, kind, p in best.values() if kind == "skim"), key=lambda p: -p.get("score", 0))
    sa, sb = a.get("stats") or {}, b.get("stats") or {}
    ca, cb = sa.get("cost") or {}, sb.get("cost") or {}
    stats = {**sb, **sa, "deep": len(deep), "skim": len(skim),
             "tokens": (sa.get("tokens") or 0) + (sb.get("tokens") or 0)}
    if ca or cb:
        stats["cost"] = {"usd": round((ca.get("usd") or 0) + (cb.get("usd") or 0), 4),
                         "estimated": bool(ca.get("estimated") or cb.get("estimated"))}
    return {**b, **a, "stats": stats, "deep": deep, "skim": skim}


def _changed_files(base):
    out = git("diff", "--name-only", base, "HEAD", "--", *TRACKED).stdout.split()
    out += git("diff", "--name-only", "--", *TRACKED).stdout.split()
    return sorted(set(out))


def _snapshot(files, rev=None):
    """读取（并解密）这些文件在工作区或某个提交里的内容。"""
    snap = {}
    for f in files:
        if rev:
            r = git("show", f"{rev}:{f}", check=False)
            if r.returncode != 0:
                continue
            text = r.stdout
        else:
            path = ROOT / f
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
        if f.endswith(".json"):
            obj = json.loads(text) if text.strip() else None
            if isinstance(obj, dict) and obj.get("v") == 1 and "ct" in obj:
                obj = vault.decrypt_blob(obj)
            snap[f] = obj
        else:
            snap[f] = text
    return snap


def apply_snapshot(snap):
    """把备份合并进当前工作区（工作区已是远程最新）。返回合并过的日期。"""
    from .main import update_index
    from .pool import _displayed_keys, _is_shown

    dates = []
    for f, ours in snap.items():
        path = ROOT / f
        if f.endswith(".json") and path.exists():  # 读不出来（如残留冲突标记）就停下，绝不当成空文件
            try:
                _snapshot([f])
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"{f} 无法解析，停止合并以免丢数据：{e}") from e
        if f.startswith("web/data/daily/"):
            merged = merge_days(ours, vault.load(path, None))
            vault.save(path, merged)
            dates.append(merged["date"])
        elif f.startswith("web/data/uploads/") and not f.endswith("index.json"):
            if not path.exists():
                vault.save(path, ours)
        elif f == "state/seen.json":
            write_json(path, sorted(set(read_json(path, [])) | set(ours or [])))
        elif f == "state/pool.json":
            theirs = vault.load(path, {})
            vault.save(path, {**(ours or {}), **theirs})
        elif f == "state/last_local_run.txt":
            cur = path.read_text(encoding="ascii").strip() if path.exists() else ""
            path.write_text(max(cur, (ours or "").strip()) + "\n", encoding="ascii")
        # index.json / uploads/index.json 由下面重建
    for d in dates:
        update_index(d, vault.load(DATA / "daily" / f"{d}.json", None))
    if any(f.startswith("web/data/uploads/") for f in snap):
        from .manual import rebuild_index
        rebuild_index()
    # 候选池里去掉已经展示过的
    pool_path = STATE / "pool.json"
    if pool_path.exists():
        shown = _displayed_keys()
        pool = vault.load(pool_path, {})
        vault.save(pool_path, {k: v for k, v in pool.items() if not _is_shown(v, shown)})
    return dates


def push(message, attempts=5):
    git("add", *TRACKED)
    if git("diff", "--cached", "--quiet", check=False).returncode != 0:
        git("commit", "-q", "-m", message)
    for i in range(attempts):
        if git("push", "-q", check=False).returncode == 0:
            log("pushed")
            return True
        log(f"push rejected (attempt {i + 1}) — merging remote changes at the data level")
        git("fetch", "-q", "origin", "main")
        base = git("merge-base", "HEAD", "origin/main").stdout.strip()
        snap = _snapshot(_changed_files(base))          # 本次运行改过的文件（解密后）
        git("reset", "-q", "--hard", "origin/main")
        dates = apply_snapshot(snap)
        git("add", *TRACKED)
        if git("diff", "--cached", "--quiet", check=False).returncode != 0:
            git("commit", "-q", "-m", f"{message} (merged{' ' + ', '.join(dates) if dates else ''})")
        time.sleep(3 * (i + 1))
    log("push failed after retries")
    return False


def recover(rev):
    """把一个没推上去的提交（比如卡在 rebase 里的本机结果）的数据合并进当前工作区。"""
    parent = git("rev-parse", f"{rev}^").stdout.strip()
    files = git("diff", "--name-only", parent, rev, "--", *TRACKED).stdout.split()
    dates = apply_snapshot(_snapshot(files, rev))
    log(f"recovered {rev}: merged {len(files)} file(s), dates {dates}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "push":
        sys.exit(0 if push(sys.argv[2]) else 1)
    elif len(sys.argv) == 3 and sys.argv[1] == "recover":
        recover(sys.argv[2])
    else:
        print(__doc__)
