"""Polite, bounded HTTP. robots.txt per hop, per-host delay with jitter, wall-clock deadline, byte cap,
no private IPs, page cache. A bot challenge (Cloudflare, CAPTCHA) is a stop signal: the page is marked blocked and
never retried through a browser (S2 p31). A JavaScript-only page may be rendered once with a headless browser when
Playwright is installed and HEADLESS=1."""
import ipaddress
import json
import random
import re
import socket
import threading
import time
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from . import config, db
from .clean import clean_html

TIMEOUT = 25
MAX_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 4
PAGE_TTL = 7 * 86400
ERROR_TTL = 86400
ROBOTS_TTL = 7 * 86400
_TEXT_TYPES = ("text/html", "application/xhtml", "text/plain", "application/xml", "text/xml",
               "application/rss", "application/atom")

_transport_override = None
HOST_DELAY = (1.0, 2.5)            # seconds between requests to one host, with jitter
_last_hit, _hit_lock = {}, threading.Lock()
_CHALLENGE = re.compile(r"just a moment\.\.\.|cf-chl-|challenge-platform|attention required! \| cloudflare|"
                        r"g-recaptcha|h-captcha|hcaptcha\.com|captcha-delivery|are you a robot|verify you are human|"
                        r"px-captcha|perimeterx", re.I)


def set_transport(transport):
    """The sandbox and tests route every client through an httpx.MockTransport."""
    global _transport_override
    _transport_override = transport


def client(**kw):
    kw.setdefault("timeout", TIMEOUT)
    kw.setdefault("headers", {"User-Agent": config.USER_AGENT})
    if _transport_override is not None:
        kw["transport"] = _transport_override
    return httpx.Client(**kw)


class FetchError(Exception):
    pass


def host_is_public(host):
    """Refuse loopback, private, link-local and reserved addresses (SSRF guard)."""
    if _transport_override is not None:
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            return False
    return True


def polite_wait(host):
    """Space requests to one host 1–2.5 s apart (random), so a run never hammers a site. Off in the sandbox."""
    if _transport_override is not None:
        return
    with _hit_lock:
        gap = random.uniform(*HOST_DELAY)
        last = _last_hit.get(host, 0)
        wait = max(0.0, last + gap - time.monotonic())
        _last_hit[host] = time.monotonic() + wait
    if wait:
        time.sleep(wait)


def read_capped(resp, deadline, max_bytes=MAX_BYTES):
    chunks, size = [], 0
    for chunk in resp.iter_bytes():
        chunks.append(chunk)
        size += len(chunk)
        if size > max_bytes:
            raise FetchError("too large")
        if time.monotonic() > deadline:
            raise FetchError("deadline")
    return b"".join(chunks)


def _age(ts):
    return (datetime.now(timezone.utc) - db.parse_ts(ts)).total_seconds()


# ---- robots.txt ----------------------------------------------------------------------------------

def robots_allows(conn, url, http):
    parts = urlsplit(url)
    host = parts.netloc.lower()
    r = conn.execute("SELECT rule, body, fetched_at FROM robots_cache WHERE host=?", (host,)).fetchone()
    if not r or _age(r["fetched_at"]) > ROBOTS_TTL:
        rule, body = "disallow_all", ""
        try:
            resp = http.get(f"{parts.scheme}://{host}/robots.txt", follow_redirects=True)
            if resp.status_code < 300:
                rule, body = "parsed", resp.text[:200_000]
            elif resp.status_code < 500:
                rule = "allow_all"
        except httpx.HTTPError:
            pass
        conn.execute("INSERT OR REPLACE INTO robots_cache(host, rule, body, fetched_at) VALUES (?,?,?,?)",
                     (host, rule, body, db.now()))
    else:
        rule, body = r["rule"], r["body"]
    if rule != "parsed":
        return rule == "allow_all"
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(body.splitlines())
    return rp.can_fetch(config.USER_AGENT, url)


# ---- pages ---------------------------------------------------------------------------------------

@dataclass
class Page:
    url: str
    status: str                  # ok | not_found | blocked | robots_disallowed | error
    http_status: int = None
    final_url: str = ""
    title: str = ""
    text: str = ""
    links: list = field(default_factory=list)   # [(href, anchor_text)]
    note: str = ""

    @property
    def ok(self):
        return self.status == "ok"


def _strip_fragment(url):
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, ""))


def fetch_page(conn, url, use_cache=True, respect_robots=True):
    url = _strip_fragment(url)
    if use_cache:
        r = conn.execute("SELECT * FROM page_cache WHERE url=?", (url,)).fetchone()
        if r and _age(r["fetched_at"]) < (PAGE_TTL if r["status"] == "ok" else ERROR_TTL):
            return Page(url, r["status"], r["http_status"], r["final_url"] or url, r["title"], r["text"],
                        [tuple(x) for x in json.loads(r["links_json"])], "cached")
    page = _fetch_live(conn, url, respect_robots)
    conn.execute("INSERT OR REPLACE INTO page_cache(url, status, http_status, final_url, title, text, links_json,"
                 " fetched_at) VALUES (?,?,?,?,?,?,?,?)",
                 (url, page.status, page.http_status, page.final_url, page.title, page.text,
                  json.dumps(page.links[:400]), db.now()))
    return page


def _fetch_live(conn, url, respect_robots):
    deadline = time.monotonic() + TIMEOUT
    current = url
    with client() as http:
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(current)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return Page(url, "error", note="bad url")
            if not host_is_public(parts.hostname):
                return Page(url, "error", note="private or unresolvable address")
            if respect_robots and not robots_allows(conn, current, http):
                return Page(url, "robots_disallowed", final_url=current)
            polite_wait(parts.hostname)
            try:
                with http.stream("GET", current, follow_redirects=False) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                        current = urljoin(current, resp.headers["location"])
                        continue
                    code = resp.status_code
                    if code in (404, 410):
                        return Page(url, "not_found", code, current)
                    if code in (401, 403, 429) or resp.headers.get("cf-mitigated"):
                        return Page(url, "blocked", code, current)
                    if code >= 400:
                        return Page(url, "blocked" if code == 503 else "error", code, current)
                    ctype = resp.headers.get("content-type", "text/html").lower()
                    if not any(t in ctype for t in _TEXT_TYPES):
                        return Page(url, "error", code, current, note=f"content-type {ctype}")
                    raw = read_capped(resp, deadline)
            except (httpx.HTTPError, FetchError) as e:
                return Page(url, "error", final_url=current, note=type(e).__name__ + ": " + str(e)[:120])
            html = raw.decode(resp.encoding or "utf-8", errors="replace")
            if "text/plain" in ctype:
                return Page(url, "ok", code, current, "", html[:20000])
            if _CHALLENGE.search(html[:30000]):
                return Page(url, "blocked", code, current, note="bot challenge: stopped, not bypassed")
            title, text, links = clean_html(html, current)
            if len(text) <= 80:
                rendered = render_headless(current)
                if rendered:
                    return rendered
                return Page(url, "error", code, current, title, text, links, note="JavaScript-only or empty page")
            return Page(url, "ok", code, current, title, text, links)
    return Page(url, "error", note="too many redirects")


def headless_available():
    if _transport_override is not None or config.env("HEADLESS", "1") != "1":
        return False
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except ImportError:
        return False


def render_headless(url):
    """S2 p30 rung 2: render a JavaScript-only page once. robots.txt was already checked for this URL.
    Returns a Page or None (no Playwright, render failed, or the rendered page is a bot challenge)."""
    if not headless_available():
        return None
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(user_agent=config.USER_AGENT)
                page.goto(url, wait_until="networkidle", timeout=TIMEOUT * 1000)
                html, final = page.content(), page.url
            finally:
                browser.close()
    except Exception:
        return None
    if _CHALLENGE.search(html[:30000]):
        return Page(url, "blocked", None, final, note="bot challenge after render: stopped")
    if urlsplit(final).hostname != urlsplit(url).hostname or not host_is_public(urlsplit(final).hostname or ""):
        return None
    title, text, links = clean_html(html, final)
    if len(text) <= 80:
        return None
    return Page(url, "ok", 200, final, title, text, links, note="rendered (headless)")


def get_json(url, *, method="GET", headers=None, params=None, json_body=None, timeout=TIMEOUT):
    """For APIs. Returns (status_code, parsed_json_or_None)."""
    with client(timeout=timeout) as http:
        resp = http.request(method, url, headers=headers, params=params, json=json_body)
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, None
