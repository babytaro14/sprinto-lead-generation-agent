"""Company name -> website. A wrong website would qualify the wrong company, so return None when unsure."""
import re
from collections import Counter
from urllib.parse import urlsplit

from . import fetch, search

_TWO_PART_SUFFIXES = {"co.uk", "org.uk", "ac.uk", "com.au", "net.au", "co.in", "com.br", "co.jp", "com.sg",
                      "co.nz", "co.za", "com.mx", "co.il", "com.cn", "com.hk", "co.kr", "com.tr"}
SKIP_DOMAINS = {
    "twitter.com", "x.com", "linkedin.com", "facebook.com", "instagram.com", "youtube.com", "tiktok.com",
    "crunchbase.com", "pitchbook.com", "dealroom.co", "tracxn.com", "cbinsights.com", "google.com",
    "apple.com", "github.com", "medium.com", "wikipedia.org", "techcrunch.com", "prnewswire.com",
    "businesswire.com", "globenewswire.com", "bit.ly", "t.co", "lnkd.in", "substack.com", "yahoo.com",
    "reuters.com", "bloomberg.com", "forbes.com", "venturebeat.com", "axios.com", "fortune.com", "cnbc.com",
    "inc42.com", "yourstory.com", "economictimes.indiatimes.com", "indiatimes.com", "entrackr.com", "sifted.eu",
    "finsmes.com", "eu-startups.com", "siliconangle.com", "theinformation.com", "wsj.com", "ft.com",
    "g2.com", "glassdoor.com", "indeed.com", "wellfound.com", "ycombinator.com", "news.google.com",
}
_LEGAL_WORDS = {"inc", "ltd", "llc", "limited", "corp", "corporation", "co", "the", "pvt", "gmbh", "sas", "bv"}
_GENERIC_WORDS = _LEGAL_WORDS | {"technologies", "technology", "labs", "software", "systems", "group", "hq"}
_COMMON_TAIL = _GENERIC_WORDS | {"global", "capital", "ventures", "partners", "fund", "funds", "health", "bank",
                                 "cloud", "data", "security", "finance", "financial", "network", "networks",
                                 "energy", "robotics", "therapeutics", "bio", "media", "studio", "studios",
                                 "platform", "startup", "company", "holdings", "international", "solutions"}
_PREFIXES = ("get", "try", "use", "join", "hello", "go")
_SUFFIXES = ("hq", "app", "ai", "io", "labs", "tech", "inc", "software", "security", "health", "pay", "platform")
_PARKED = re.compile(r"domain (?:is )?for sale|buy this domain|this domain may be for sale|parked free", re.I)
_STOP = {"with", "from", "that", "this", "their", "raises", "raised", "funding", "round", "series", "million",
         "startup", "company", "platform", "announces", "secures", "led", "investors", "billion", "using", "help",
         "helps", "based", "about", "into", "more", "your", "will", "have", "news"}


def registrable(host):
    parts = (host or "").lower().rstrip(".").split(".")
    n = 3 if len(parts) >= 3 and ".".join(parts[-2:]) in _TWO_PART_SUFFIXES else 2
    return ".".join(parts[-n:])


def _compact(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def name_keys(name):
    words = re.findall(r"[a-z0-9]+", (name or "").lower().replace("&", " and "))
    keys = {_compact(name)}
    for drop in (_LEGAL_WORDS, _GENERIC_WORDS):
        kept = [w for w in words if w not in drop]
        if kept:
            keys.add("".join(kept))
    core = [w for w in words if w not in _LEGAL_WORDS]
    for n in (1, 2, 3):
        tail = core[-n:]
        if len(core) > n and len("".join(tail)) >= 4 and not (n == 1 and tail[0] in _COMMON_TAIL):
            keys.add("".join(tail))
    return {k for k in keys if len(k) >= 3}


def match_score(name, host):
    reg = registrable(host)
    label, _, tld = reg.partition(".")
    label = _compact(label)
    best = 0
    for key in name_keys(name):
        if label == key or label + tld.replace(".", "") == key:
            return 3
        if any(label == p + key for p in _PREFIXES) or any(label == key + s for s in _SUFFIXES):
            best = 2
        # Name plus one short word ("neviswealth.com", "convergeins.com"): weakest match, so the homepage must confirm.
        if not best and len(key) >= 4 and label.startswith(key) and re.fullmatch(r"[a-z]{2,8}", label[len(key):]):
            best = 1
    return best


def pick_site(name, urls, exclude_host=""):
    skip = {registrable(exclude_host)} | SKIP_DOMAINS
    scored = Counter()
    for u in urls or []:
        parts = urlsplit(u if "//" in u else "https://" + u)
        host = (parts.hostname or "").lower()
        if not host or parts.scheme not in ("http", "https"):
            continue
        reg = registrable(host)
        if reg in skip or reg.endswith((".edu", ".gov", ".ac.uk", ".mil")):      # "Pace" is not Pace University
            continue
        score = match_score(name, host)
        if score:
            scored[(score, reg)] += 1
    if not scored:
        return None
    top = max(s for s, _ in scored)
    domains = {reg for s, reg in scored if s == top}
    return domains.pop() if len(domains) == 1 else None


def context_words(*texts, name=""):
    name_bits = set(re.findall(r"[a-z]{4,}", (name or "").lower()))
    words = set()
    for t in texts:
        for w in re.findall(r"[a-z]{4,}", (t or "").lower()):
            if w not in _STOP and w not in name_bits:
                words.add(w)
    return words


def homepage_matches(conn, name, host, context=None):
    """The homepage loads, is not parked, names the company, and (when given) shares a context word."""
    page = fetch.fetch_page(conn, f"https://{host}/")
    if not page.ok or _PARKED.search(page.text[:3000]):
        return False
    head = (page.title + "\n" + page.text[:3000]).lower()
    compact = _compact(name)
    named = (search.mentions(name, head) or (len(compact) >= 6 and compact in _compact(head))
             or (len(name.split()[0]) >= 5 and search.mentions(name.split()[0], head)))
    if not named:
        return False
    if context:
        body = page.text.lower()
        return any(w in body for w in context)
    return True


_OUTLET_SUFFIX = re.compile(r"\s+[-–—|]\s+[^-–—|]{2,40}$")


def resolve_website(conn, name, headline="", article_url="", one_liner=""):
    """Returns (host, how) or (None, reason)."""
    # " - SecurityWeek" names the outlet, not the company: it must not steer the search.
    context = context_words(_OUTLET_SUFFIX.sub("", headline or ""), one_liner, name=name)
    # 1. The name is itself a domain ("Acme.ai").
    if re.fullmatch(r"[A-Za-z0-9-]+\.[A-Za-z]{2,}", name.strip()):
        host = name.strip().lower()
        if homepage_matches(conn, name.split(".")[0], host):
            return host, "name is a domain"
    # 2. Outbound links in the news article whose domain matches the name.
    if article_url and "techcrunch.com" in article_url:
        page = fetch.fetch_page(conn, article_url)
        if page.ok:
            site = pick_site(name, [h for h, _ in page.links], exclude_host=urlsplit(article_url).hostname or "")
            if site and homepage_matches(conn, name, site):
                return site, "link in the article"
    # 3. Tavily search of the full headline (never a bare name: that finds namesakes).
    if headline:
        res = search.tavily(conn, headline, max_results=8)
        if res:
            urls = [r["url"] for r in res]
            urls += re.findall(r"\b(?:https?://)?(?:www\.)?([a-z0-9-]+\.(?:com|ai|io|co|app|dev|tech|so|xyz|net|org))\b",
                               " ".join(r["content"] for r in res).lower())
            site = pick_site(name, urls)
            if site and homepage_matches(conn, name, site, context):
                return site, "news search"
    # 4. Google results for the name plus context words, then the name alone (the homepage check guards namesakes).
    ctx = " ".join(sorted(context, key=len, reverse=True)[:3])
    for q in (f'"{name}" {ctx}'.strip(), f'"{name}" company website'):
        res = search.serper(conn, q, num=10)
        if res:
            site = pick_site(name, [r["link"] for r in res])
            if site and homepage_matches(conn, name, site, context):
                return site, "web search"
    return None, "website not found; add it by hand"
