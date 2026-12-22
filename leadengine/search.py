"""Search APIs. Tavily: funding news + website lookup. Serper (Google results): job-board and G2 snippets.

Both cache answers in api_cache, count queries per run, and switch themselves off for the run on auth or quota errors.
LinkedIn is never queried (decision D3).
"""
import json
import re

from . import config, db, fetch

NEWS_TTL = 20 * 3600
LOOKUP_TTL = 14 * 86400

state = {"tavily_off": False, "serper_off": False, "tavily_queries": 0, "serper_queries": 0}


def reset_run():
    state.update(tavily_off=False, serper_off=False, tavily_queries=0, serper_queries=0)


def tavily_enabled():
    return config.DEMO or bool(config.env("TAVILY_API_KEY"))


def serper_enabled():
    return config.DEMO or bool(config.env("SERPER_API_KEY"))


def tavily(conn, query, *, topic="general", time_range=None, max_results=10, include_domains=None, ttl=LOOKUP_TTL):
    """Returns [{title, url, content, published_date}], [] for no results, None if unavailable."""
    if not tavily_enabled() or state["tavily_off"]:
        return None
    body = {"query": query, "topic": topic, "max_results": max_results, "search_depth": "basic"}
    if time_range:
        body["time_range"] = time_range
    if include_domains:
        body["include_domains"] = include_domains
    key = "tavily:" + json.dumps(body, sort_keys=True)
    cached = db.cache_get(conn, key, ttl)
    if cached is not None:
        return cached
    if state["tavily_queries"] >= config.env_int("TAVILY_MAX_PER_RUN", 30):
        return None
    state["tavily_queries"] += 1
    try:
        code, data = fetch.get_json("https://api.tavily.com/search", method="POST", json_body=body,
                                    headers={"Authorization": f"Bearer {config.env('TAVILY_API_KEY', 'demo')}"})
    except Exception:
        return None
    if code in (401, 403, 429, 432, 433):
        state["tavily_off"] = True
        return None
    if code >= 400 or not isinstance(data, dict):
        return None
    results = [{"title": r.get("title") or "", "url": r.get("url") or "", "content": r.get("content") or "",
                "published_date": r.get("published_date")} for r in data.get("results") or []]
    db.cache_put(conn, key, results)
    return results


def serper(conn, query, num=10, ttl=LOOKUP_TTL, kind="search", tbs=None):
    """Returns [{title, link, snippet}], [] for none, None if unavailable.
    kind="news" uses Serper's Google News endpoint (licensed access; Google News RSS itself is closed to bots)."""
    if re.search(r"linkedin\.com", query, re.I):
        raise ValueError("LinkedIn queries are disabled (decision D3)")
    if not serper_enabled() or state["serper_off"]:
        return None
    key = f"serper:{num}:{query}" if kind == "search" and not tbs else f"serper-{kind}:{num}:{tbs}:{query}"
    cached = db.cache_get(conn, key, ttl)
    if cached is not None:
        return cached
    if state["serper_queries"] >= config.env_int("SERPER_MAX_PER_RUN", 80):
        return None
    state["serper_queries"] += 1
    try:
        body = {"q": query, "num": num, **({"tbs": tbs} if tbs else {})}
        code, data = fetch.get_json(f"https://google.serper.dev/{kind}", method="POST", json_body=body,
                                    headers={"X-API-KEY": config.env("SERPER_API_KEY", "demo")})
    except Exception:
        return None
    if code in (401, 403, 429):
        state["serper_off"] = True
        return None
    if code >= 400 or not isinstance(data, dict):
        return None
    results = [{"title": r.get("title") or "", "link": r.get("link") or "", "snippet": r.get("snippet") or "",
                "date": r.get("date") or "", "source": r.get("source") or ""}
               for r in data.get("news" if kind == "news" else "organic") or []]
    db.cache_put(conn, key, results)
    return results


def mentions(name, text):
    """Whole-word, case-insensitive mention of the company name."""
    if not name:
        return False
    return re.search(r"(?<![\w])" + re.escape(name.lower()) + r"(?![\w])", (text or "").lower()) is not None
