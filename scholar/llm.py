"""OpenAI 兼容的 Chat Completions 客户端（DeepSeek / 中转站 / OpenAI 都能用）。"""
import json
import os
import re
import time

import threading

import requests

from .util import _direct, http_get, http_post, log

# 自建模型用受约束的 JSON 解码：字符串里出现英文双引号会被当成字符串结束，后半句丢失、冒出奇怪的字段。
QUOTE_RULE = ("\n\n【格式硬性要求】JSON 字符串内容里需要引号时，一律使用中文引号“”或「」，"
              "绝对不要在内容里使用英文双引号 \"，否则输出会被截断。")

USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0, "by_model": {}}
_lock = threading.Lock()


def _record(model, u):
    with _lock:
        p, c = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
        USAGE["prompt_tokens"] += p
        USAGE["completion_tokens"] += c
        USAGE["calls"] += 1
        m = USAGE["by_model"].setdefault(model, {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0})
        m["prompt_tokens"] += p
        m["completion_tokens"] += c
        m["calls"] += 1


class LLM:
    def __init__(self, cfg):
        self.base = (os.getenv(cfg.get("base_url_env", "LLM_BASE_URL")) or cfg.get("base_url") or "").rstrip("/")
        if not self.base:
            raise SystemExit("缺少接口地址：请设置环境变量 LLM_BASE_URL，或在 config.yaml 的 llm.base_url 中填写")
        self.key = os.getenv(cfg.get("api_key_env", "LLM_API_KEY"), "")
        if not self.key:
            raise SystemExit(f"缺少 API key：请设置环境变量 {cfg.get('api_key_env', 'LLM_API_KEY')}")
        # 不走中转站的模型（如自建 GPUStack）：每个模型单独的地址/key，环境变量没配就跳过该模型
        self.endpoints, self.missing, self.dead = {}, set(), set()
        for name, ep in (cfg.get("endpoints") or {}).items():
            base, key = os.getenv(ep["base_url_env"], "").rstrip("/"), os.getenv(ep["api_key_env"], "")
            if base and key:
                self.endpoints[name] = {**ep, "base": base, "key": key}
            else:
                self.missing.add(name)

    def chat_json(self, model, system, user, max_tokens=4000, temperature=0.2, retries=None):
        """model 可以是单个模型名，也可以是列表：按顺序尝试，前一个失败就换下一个。"""
        models = [model] if isinstance(model, str) else list(model)
        models = [m for m in models if m not in self.missing and m not in self.dead] or models
        # 列表开头连续的自建模型（同一模型的多个实例）轮流排第一，分摊负载
        k = 0
        while k < len(models) and models[k] in self.endpoints:
            k += 1
        if k > 1:
            with _lock:
                self._rr = getattr(self, "_rr", -1) + 1
                i = self._rr % k
            models = models[i:k] + models[:i] + models[k:]
        if retries is None:
            retries = 5 if len(models) == 1 else 2
        err = None
        for m in models:
            try:
                result = self._chat_once(m, system, user, max_tokens, temperature, retries)
                self.last_model = m
                return result
            except RuntimeError as e:
                err = e
                if "503" in str(e) or m in self.dead:  # 中转站该模型整体不可用：本次运行不再尝试
                    self.dead.add(m)
                if m != models[-1]:
                    log(f"model {m} unavailable, falling back to next model")
        raise err

    def _chat_once(self, model, system, user, max_tokens, temperature, retries):
        ep = self.endpoints.get(model)
        base, key = (ep["base"], ep["key"]) if ep else (self.base, self.key)
        if ep:  # 推理模型的思考过程也占输出额度，给足
            max_tokens = max(max_tokens, ep.get("min_max_tokens", 0))
        post = (lambda url, **kw: _direct.post(url, **kw)) if ep else http_post
        timeout = (10, ep.get("timeout", 300)) if ep else 300  # 连接 10 秒连不上就放弃
        body = {
            "model": model, "temperature": temperature, "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system + QUOTE_RULE}, {"role": "user", "content": user}],
        }
        err = None
        for i in range(retries):
            try:
                r = post(f"{base}/chat/completions", json=body, timeout=timeout,
                         headers={"Authorization": f"Bearer {key}"})
                if r.status_code != 200:
                    err = f"HTTP {r.status_code}: {r.text[:300]}"
                    if r.status_code in (400, 401, 402, 403, 404):
                        break  # 配置错误，重试无意义
                    time.sleep(15 * (i + 1))
                    continue
                data = r.json()
                if "choices" not in data:
                    err = str(data.get("error", data))[:300]
                    time.sleep(15 * (i + 1))
                    continue
                _record(model, data.get("usage") or {})
                ch = data["choices"][0]
                if not ch["message"].get("content"):
                    raise ValueError(f"空回复（finish_reason={ch.get('finish_reason')}）")
                obj = _parse_json(ch["message"]["content"])
                if not isinstance(obj, dict):
                    raise ValueError(f"返回的 JSON 不是对象：{str(obj)[:100]}")
                return obj
            except (requests.ConnectionError, requests.ConnectTimeout) as e:
                if ep:  # 自建服务器连不上（如云端访问不到）：本次运行不再尝试它
                    self.dead.add(model)
                    log(f"{model} unreachable, disabled for this run:", e)
                    raise RuntimeError(str(e)) from e
                err = str(e)
                time.sleep(3)
            except (ValueError, KeyError, TypeError, RuntimeError, requests.RequestException) as e:
                err = str(e)
                time.sleep(3)
        log(f"LLM call failed ({model}):", err)
        raise RuntimeError(err)


    def cost(self):
        """按中转站（New API）公开的价格表估算本次运行花费，单位是中转站的美元额度。

        New API 计费：quota = (输入 token + 输出 token × completion_ratio) × model_ratio × group_ratio，
        500000 quota = $1。部分模型有分时段加价表达式，这里只处理常见的“某时段 ×2”。
        """
        try:
            r = http_get(self.base.removesuffix("/v1") + "/api/pricing", retries=2, timeout=30,
                         headers={"Authorization": f"Bearer {self.key}"})
            data = r.json()
            prices = {row["model_name"]: row for row in data.get("data", [])}
            group = (data.get("group_ratio") or {}).get("default", 1)
        except Exception as e:  # noqa: BLE001
            log("pricing unavailable:", e)
            return None
        hour = time.gmtime().tm_hour + 8  # 北京时间
        hour %= 24
        total, by_model = 0.0, {}
        for model, u in USAGE["by_model"].items():
            row = prices.get(model)
            if not row:
                continue
            quota = (u["prompt_tokens"] + u["completion_tokens"] * row.get("completion_ratio", 1)) \
                * row.get("model_ratio", 0) * group
            for lo, hi in re.findall(r'hour\("Asia/Shanghai"\) >= (\d+) && hour\("Asia/Shanghai"\) < (\d+) \? 2',
                                     row.get("billing_expr") or ""):
                if int(lo) <= hour < int(hi):
                    quota *= 2
            usd = quota / 500000
            by_model[model] = {**u, "usd": round(usd, 4)}
            total += usd
        return {"usd": round(total, 4), "by_model": by_model}


def _parse_json(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise ValueError("LLM 返回的不是 JSON: " + text[:200])
