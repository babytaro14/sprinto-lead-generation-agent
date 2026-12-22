"""OpenAI-compatible JSON client (OpenRouter in this build). Returns None on failure: every caller has a rule fallback."""
import json
import re
import threading
import time

import httpx

from . import config, fetch

SYSTEM = "You are a precise analyst. Reply with valid JSON only."
_lock = threading.Lock()
_flags = {"no_reasoning_param": False, "no_response_format": False}
last_error = {"msg": ""}
usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0}


def reset_usage():
    with _lock:
        usage.update(calls=0, prompt_tokens=0, completion_tokens=0, cost=0.0)


def _record(data):
    u = data.get("usage") or {}
    pin, pout = u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0
    cost = u.get("cost")
    if cost is None:      # list price of deepseek-v4.1-flash on OpenRouter, per million tokens (override in .env)
        cost = pin * float(config.env("LLM_PRICE_IN", "0.13")) / 1e6 + pout * float(config.env("LLM_PRICE_OUT", "0.59")) / 1e6
    with _lock:
        usage["calls"] += 1
        usage["prompt_tokens"] += pin
        usage["completion_tokens"] += pout
        usage["cost"] += float(cost)


class LLMError(Exception):
    pass


def _parse(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}|\[.*\]", text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                pass
    raise LLMError("reply was not JSON")


def _call(prompt, model, system, temperature, timeout):
    body = {"model": model, "temperature": temperature,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    if not _flags["no_response_format"]:
        body["response_format"] = {"type": "json_object"}
    if not _flags["no_reasoning_param"]:
        body["reasoning"] = {"enabled": False}
    body["usage"] = {"include": True}
    base = config.env("LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
    if config.DEMO:
        base = "https://llm.demo.local/v1"
    headers = {"Authorization": f"Bearer {config.env('LLM_API_KEY', 'demo')}",
               "X-Title": "LeadEngine (academic)"}
    with fetch.client(timeout=timeout) as http:
        resp = http.post(f"{base}/chat/completions", json=body, headers=headers)
    if resp.status_code == 400:
        txt = resp.text.lower()
        if "reasoning" in txt and not _flags["no_reasoning_param"]:
            _flags["no_reasoning_param"] = True
            raise LLMError("retry: reasoning param rejected")
        if "response_format" in txt and not _flags["no_response_format"]:
            _flags["no_response_format"] = True
            raise LLMError("retry: response_format rejected")
    if resp.status_code == 429:
        raise LLMError("rate limited (429)")
    if resp.status_code >= 400:
        raise LLMError(f"HTTP {resp.status_code}")
    try:
        data = resp.json()
        choice = data["choices"][0]
    except (ValueError, KeyError, IndexError):
        raise LLMError("gateway returned a non-JSON or empty body")
    _record(data)
    if choice.get("finish_reason") == "length":
        raise LLMError("reply cut off (prompt chunk too large)")
    content = (choice.get("message") or {}).get("content") or ""
    if not content.strip():
        raise LLMError("empty answer")
    return _parse(content)


def _patience(timeout):
    return min(timeout, 40) if config.env("AUTO_REPLY", "off") == "on" else timeout      # someone is waiting for the answer


def ask_json(prompt, *, temperature=0.1, model=None, system=SYSTEM, retries=2, timeout=120):
    if not config.llm_enabled():
        return None
    model = model or config.env("LLM_MODEL") or "demo-model"
    for attempt in range(retries + 1):
        try:
            return _call(prompt, model, system, temperature, _patience(timeout))
        except LLMError as e:
            last_error["msg"] = str(e)
            msg = str(e)
            if msg.startswith("retry:"):
                continue
            if attempt == retries:
                break
            if not config.DEMO:
                time.sleep(20 if "429" in msg else 3 if "JSON" in msg else 8)
        except httpx.HTTPError as e:
            last_error["msg"] = f"network: {type(e).__name__}"
            if attempt == retries:
                break
            if not config.DEMO:
                time.sleep(8)
    return None


def unwrap_list(obj, key="results"):
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        if isinstance(obj.get(key), list):
            return obj[key]
        lists = [v for v in obj.values() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    return []



def ask_tools(prompt, tools, *, system="You schedule meetings by calling exactly one tool.", model=None, timeout=90):
    """Function calling (S4: the model picks the tool). Returns (name, args), ("", {}) if it chose no tool,
    or None on failure (last_error starts with 'tools:' when the provider refused tool calling)."""
    if not config.llm_enabled():
        return None
    model = model or config.env("LLM_MODEL") or "demo-model"
    body = {"model": model, "temperature": 0, "tools": tools, "tool_choice": "auto",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "usage": {"include": True}}
    if not _flags["no_reasoning_param"]:
        body["reasoning"] = {"enabled": False}
    base = config.env("LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
    if config.DEMO:
        base = "https://llm.demo.local/v1"
    headers = {"Authorization": f"Bearer {config.env('LLM_API_KEY', 'demo')}", "X-Title": "LeadEngine (academic)"}
    for attempt in range(3):
        try:
            with fetch.client(timeout=timeout) as http:
                resp = http.post(f"{base}/chat/completions", json=body, headers=headers)
        except httpx.HTTPError as e:
            last_error["msg"] = f"network: {type(e).__name__}"
            if not config.DEMO:
                time.sleep(5)
            continue
        if resp.status_code == 400 and "tool" in resp.text.lower():
            last_error["msg"] = "tools: provider refused tool calling"
            return None
        if resp.status_code >= 400:
            last_error["msg"] = f"HTTP {resp.status_code}"
            if not config.DEMO:
                time.sleep(20 if resp.status_code == 429 else 5)
            continue
        try:
            data = resp.json()
            msg = data["choices"][0]["message"]
        except (ValueError, KeyError, IndexError):
            last_error["msg"] = "gateway returned a non-JSON or empty body"
            continue
        _record(data)
        calls = msg.get("tool_calls") or []
        if not calls:
            return "", {}
        fn = calls[0].get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        return fn.get("name") or "", args if isinstance(args, dict) else {}
    return None
