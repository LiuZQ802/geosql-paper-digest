"""语义粗筛：用自建服务器上的向量模型（Qwen3-Embedding）和重排序模型（bge-reranker）
判断候选论文与研究兴趣的接近程度，弥补关键词规则的漏检。

- 兴趣锚点（config.yaml 的 semantic.anchors）：每个研究方向一两句英文描述 + 团队论文标题
- sem：论文（标题 + 摘要）与各锚点向量余弦相似度的最大值
- 服务器连不上时返回 False，流水线退回纯关键词粗筛，不影响当天运行
"""
import math
import os
import time

import requests

from .util import _direct, log

INSTRUCT = "Instruct: Given a research interest, retrieve paper abstracts that are relevant to it\nQuery: "


def _ep(cfg):
    base = os.getenv(cfg.get("base_url_env", "QWEN_BASE_URL"), "").rstrip("/")
    key = os.getenv(cfg.get("api_key_env", "QWEN_API_KEY"), "")
    return base, key


def _post(base, key, path, body, timeout=120, tries=3):
    for i in range(tries):
        try:
            r = _direct.post(base + path, json=body, timeout=(10, timeout), headers={"Authorization": f"Bearer {key}"})
            r.raise_for_status()
            return r.json()
        except requests.ConnectTimeout:
            raise  # 服务器连不上：不重试，直接退回关键词
        except requests.RequestException:
            if i == tries - 1:
                raise
            time.sleep(5 * (i + 1))  # 偶发的连接被重置：稍等重试


def embed(texts, cfg, batch=32):
    base, key = _ep(cfg)
    out = []
    for i in range(0, len(texts), batch):
        d = _post(base, key, "/embeddings", {"model": cfg["embed_model"], "input": texts[i:i + batch]})
        out += [x["embedding"] for x in sorted(d["data"], key=lambda x: x["index"])]
    return out


def rerank(query, docs, cfg):
    """bge-reranker：返回与 docs 等长的相关性分数（0–1）。"""
    base, key = _ep(cfg)
    d = _post(base, key, "/rerank", {"model": cfg["rerank_model"], "query": query, "documents": docs})
    scores = [0.0] * len(docs)
    for x in d["results"]:
        scores[x["index"]] = x["relevance_score"]
    return scores


def _norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def doc_text(p, limit=1500):
    return f"{p['title']}. {(p.get('abstract') or p.get('summary') or '')[:limit]}"


def score(papers, cfg):
    """给每篇论文写入 p['sem']（0–1，越高越接近研究兴趣）和 p['sem_anchor']（最接近的锚点序号）。
    成功返回 True；服务器不可用返回 False。"""
    if not papers:
        return True
    base, key = _ep(cfg)
    if not (base and key):
        log("semantic prefilter skipped: QWEN_BASE_URL / QWEN_API_KEY not set")
        return False
    try:
        anchors = [_norm(v) for v in embed([INSTRUCT + a for a in cfg["anchors"]], cfg)]
        vecs = [_norm(v) for v in embed([doc_text(p) for p in papers], cfg)]
    except (requests.RequestException, KeyError, ValueError) as e:
        log("semantic prefilter unavailable, keyword-only today:", e)
        return False
    for p, v in zip(papers, vecs):
        sims = [sum(a * b for a, b in zip(v, an)) for an in anchors]
        k = max(range(len(sims)), key=sims.__getitem__)
        p["sem"], p["sem_anchor"] = round(sims[k], 4), k
    return True
