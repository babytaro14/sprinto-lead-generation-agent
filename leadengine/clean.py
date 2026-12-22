"""HTML -> cleaned text (stored, read by the rule extractors and the quote check) plus the page's links.

model_text() is the stricter S2 p31 cut used only for what the LLM reads: blocks under 8 words dropped (unless they
carry evidence such as a certification badge or a job title), repeated blocks removed, capped near 2,000 tokens."""
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

MAX_STORED = 20_000
_CLIP_JOIN = "\n[...]\n"
_NOISE_RE = re.compile(r"cookie|consent|onetrust|cookiebot|announcement|promo-bar|popup|newsletter-modal", re.I)
_EVIDENCE_RE = re.compile(
    r"\bseries\s+[a-z]\b|\braise[sd]?\b|\bfunding\b|\bsoc\s*-?\s*2\b|\biso\s*(?:/?\s*iec\s*)?27001\b"
    r"|\bhipaa\b|\bpci[\s-]*dss\b|\bcertifi(?:ed|cation)\b", re.I)


def clip(text, max_chars):
    """Keep the first two thirds and the last third: footers often hold certifications."""
    if len(text) <= max_chars:
        return text
    room = max_chars - len(_CLIP_JOIN)
    if room <= 0:
        return text[:max_chars]
    head = room * 2 // 3
    return text[:head] + _CLIP_JOIN + text[len(text) - (room - head):]


def clean_html(html, base_url):
    soup = BeautifulSoup(html, "lxml")
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:200]
    links = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"].strip())
        if href.startswith(("http://", "https://")):
            links.append((href, a.get_text(" ", strip=True)[:80]))
    for tag in soup.find_all(["iframe", "script"], src=True):     # job-board embeds
        links.append((urljoin(base_url, tag["src"]), "embed"))
    meta = soup.find("meta", attrs={"name": "description"})
    meta_text = (meta.get("content") or "").strip() if meta else ""

    for t in soup(["script", "style", "noscript", "svg", "iframe", "template"]):
        t.decompose()
    # Drop duplicate nav menus but keep the footer.
    for t in soup.find_all("nav"):
        t.decompose()
    total = len(soup.get_text(" ", strip=True)) or 1
    noisy = []
    for t in soup.find_all(True):
        ident = " ".join([t.get("id") or ""] + list(t.get("class") or []))
        if ident.strip() and _NOISE_RE.search(ident):
            inner = t.get_text(" ", strip=True)
            if len(inner) < total / 2 and not _EVIDENCE_RE.search(inner):
                noisy.append(t)
    for t in noisy:
        if not t.decomposed:
            t.decompose()
    for img in soup.find_all("img"):
        alt = (img.get("alt") or "").strip()
        img.replace_with(f" {alt} " if alt else " ")

    blocks = []
    for line in soup.get_text("\n").splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            blocks.append(line)
    text = "\n".join(blocks)
    if meta_text and meta_text not in text:
        text = meta_text + "\n" + text
    return title, clip(text, MAX_STORED), links


MODEL_TOKENS = 2000
_KEEP_SHORT = re.compile(_EVIDENCE_RE.pattern + r"|@|\$\d|€\d|£\d|\bengineer|\bmanager|\bhead of|\bdirector|\bofficer|"
                         r"\benterprise\b|\bsso\b|\bsaml\b|\bpricing\b|\bemployees\b|\bgdpr\b|\bciso\b|\bcto\b|\bceo\b",
                         re.I)


def model_text(text, max_tokens=MODEL_TOKENS):
    """S2 p31: strip what a model does not need. ~4 characters per token."""
    seen, out = set(), []
    for block in (text or "").splitlines():
        b = block.strip()
        if not b or b == _CLIP_JOIN.strip():
            continue
        key = re.sub(r"\W+", " ", b.lower()).strip()
        if key in seen:
            continue
        seen.add(key)
        if len(b.split()) < 8 and not _KEEP_SHORT.search(b):
            continue
        out.append(b)
    return clip("\n".join(out), max_tokens * 4)
