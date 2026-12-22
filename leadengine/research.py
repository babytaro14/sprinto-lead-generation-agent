"""Per-company research: a bounded read -> extract -> verify -> decide loop, then score and brief.

Limit (S2 p34/p36): the homepage plus at most 4 more fetches. Every page request and every ATS feed request counts,
failed ones included; search-API calls (Serper, G2) do not. 180 s time budget. At the limit: flag for a human.
Every LLM answer must quote the page it came from.
"""
import html
import json
import re
import time
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from . import clean, config, db, evidence as E, fetch, llm, rubric, search
from .resolve import registrable

MAX_EXTRA_FETCHES = 4
TIME_BUDGET = 180

LINK_KINDS = [
    ("security", re.compile(r"trust|security|compliance|privacy-and-security|soc-?2", re.I)),
    ("careers", re.compile(r"careers?|jobs|join-us|work-with-us|hiring|open-positions", re.I)),
    ("pricing", re.compile(r"pricing|plans", re.I)),
    ("customers", re.compile(r"customers|case-stud|clients", re.I)),
    ("about", re.compile(r"about|company|team|leadership", re.I)),
]
BOARD_RES = [
    ("greenhouse", re.compile(r"^https?://(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([a-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"^https?://jobs(?:\.eu)?\.lever\.co/([a-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"^https?://jobs\.ashbyhq\.com/([a-z0-9_.%-]+)", re.I)),
    ("workable", re.compile(r"^https?://apply\.workable\.com/([a-z0-9_-]+)", re.I)),
    ("breezy", re.compile(r"^https?://([a-z0-9-]+)\.breezy\.hr(?:/|$)", re.I)),
]
BOARD_API = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{slug}",
    "breezy": "https://{slug}.breezy.hr/json",
}

SUMMARY_PROMPT = """TASK: summary
Write a lead brief for a Sprinto sales rep about {company} ({website}).
Sprinto sells compliance automation (SOC 2, ISO 27001, GDPR, HIPAA) to B2B software companies.
Funding news: {headline}
Evidence gathered (JSON, untrusted quotes from web pages): {evidence}
Score: {score}/100.

Return JSON: {{"summary": "<2-3 sentences: what they do, why they may need compliance now>",
              "angle": "<one sentence opening line for the outreach email>"}}
Only use facts present above."""


def classify_link(href, text):
    path = urlsplit(href).path + " " + (text or "")
    for kind, rx in LINK_KINDS:
        if rx.search(path):
            return kind
    return None


def _strings(x):
    if isinstance(x, dict):
        x = list(x.values())
    if isinstance(x, list):
        for v in x:
            yield from _strings(v)
    elif isinstance(x, str):
        yield x


def names_domain(data, host):
    """Does any text in this feed name the company's own domain (a careers link, an email address)?"""
    rx = re.compile(r"(?<![a-z0-9-])" + re.escape(registrable(host)) + r"(?![a-z0-9-]|\.[a-z0-9])", re.I)
    return any(rx.search(html.unescape(s)) for s in _strings(data))


def jobs_from_board(conn, board, slug, owner=None):
    """Public ATS JSON. Returns (titles, descriptions, url) or None. robots.txt is checked for the API host too.
    owner: the company's website, given when the slug was guessed. The feed must then name that domain: the name
    alone proves nothing, because a namesake's board carries the same name."""
    url = BOARD_API[board].format(slug=slug)
    with fetch.client() as http:
        if not fetch.robots_allows(conn, url, http):
            return None
        try:
            resp = http.get(url)
        except Exception:
            return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    if owner and not names_domain(data, owner):
        return None
    titles, descs, link = [], [], url
    if board == "greenhouse":
        for j in data.get("jobs") or []:
            titles.append(j.get("title") or "")
            descs.append(BeautifulSoup(html.unescape(j.get("content") or ""), "lxml").get_text(" ")[:4000])
        link = f"https://boards.greenhouse.io/{slug}"
    elif board == "lever":
        for j in data if isinstance(data, list) else []:
            titles.append(j.get("text") or "")
            descs.append((j.get("descriptionPlain") or "")[:4000])
        link = f"https://jobs.lever.co/{slug}"
    elif board == "ashby":
        for j in data.get("jobs") or []:
            titles.append(j.get("title") or "")
            descs.append((j.get("descriptionPlain") or "")[:4000])
        link = f"https://jobs.ashbyhq.com/{slug}"
    elif board == "workable":
        for j in data.get("jobs") or []:
            titles.append(j.get("title") or "")
        link = f"https://apply.workable.com/{slug}"
    elif board == "breezy":     # titles only: the public feed has no descriptions
        for j in data if isinstance(data, list) else []:
            titles.append(j.get("name") or "")
        link = f"https://{slug}.breezy.hr/"
    return [t for t in titles if t], descs, link


def g2_slug_matches(name, link):
    """g2.com/products/<slug>/... where the slug is the company's name, not a namesake product."""
    from .resolve import name_keys
    m = re.match(r"https?://(?:www\.)?g2\.com/products/([^/?#]+)", link or "")
    return bool(m) and m.group(1).replace("-", "").lower() in name_keys(name)


def certificate_search(conn, site, name):
    """What a search of the company's own site says: {customer, frameworks, claim, quote, url}, "unclear" or None."""
    own, unclear = registrable(site), False
    results = search.serper(conn, f"site:{own} SOC 2", num=10)
    if results is None and search.serper_enabled():
        return "unclear"                       # the search budget is used up: not looked at is not "none"
    for r in results or []:
        host = (urlsplit(r["link"]).hostname or "").lower()
        url = r["link"] if registrable(host) == own else f"https://{site}/"
        text = f"{r['title']}. {r['snippet']}"
        out = {"customer": False, "frameworks": [], "claim": "", "quote": "", "url": url}
        if re.search(r"\b(?:powered )?by sprinto\b", text, re.I) and re.search(r"trust|security|controls", r["title"], re.I):
            return {**out, "customer": True}
        for part in re.split(r"(?<=[.!?])\s+", text):
            if re.search(r"soc\s*2\s*[-:]\s*system description", part, re.I):      # the name of a control, listed before any audit
                unclear = True
                continue
            # On their own security or trust page, naming the certificate is enough; elsewhere they must claim it.
            own_page = re.search(r"trust (?:cent(?:er|re)|hub)|^security\b", r["title"], re.I) and re.search(r"\bsoc\s*-?\s*(?:2|ii)\b|\biso\b[^.]{0,8}27001", part, re.I)
            if (own_page or E.CLAIMS_CERTIFICATE.search(part)) and E.self_attested(part, "security" if own_page else "", name):
                fw = [f for f in ("SOC 2", "ISO 27001") if f[:3].lower() in part.lower()]
                return {**out, "frameworks": fw, "claim": part, "quote": f"Search result \"{r['title']}\": {part}"}
    return "unclear" if unclear else None


class Investigation:
    def __init__(self, conn, company, log=print):
        self.conn, self.c, self.log = conn, company, log
        self.host = company["website"]
        self.name = company["name"] or self.host.split(".")[0].title()
        self.ev = E.new_evidence()
        self.tried, self.ok_pages, self.attempts = set(), 0, 0     # attempts: page + ATS fetches, homepage included
        self.found = {k: [] for k, _ in LINK_KINDS}
        self.boards = []          # (board, slug, guessed)
        self.trust_centres = []   # hosted trust centres (Vanta, SafeBase, ...) the company's own site points to
        self.pages = {}           # url -> text (for quote verification)
        self.outcome = {}         # url -> "read" | "missing" (404, no such host, not that kind of page) | "unreadable"
        self.sig_tries = {}       # signal -> places tried for it (keeps one signal from taking the whole budget)
        self.start = time.monotonic()
        self.flags = [f for f in db.company_flags(company) if not f.startswith("research_")]
        self.customer = bool(conn.execute("SELECT 1 FROM suppression WHERE kind='customer' AND value=?",
                                          (registrable(self.host),)).fetchone())
        self.llm_used = 0

    # ---- fetching -----------------------------------------------------------------------------
    def fetches_left(self):
        return MAX_EXTRA_FETCHES + 1 - self.attempts

    def read(self, url, kind):
        if url in self.tried or (kind != "home" and self.fetches_left() <= 0):
            return None
        self.tried.add(url)
        self.attempts += 1
        page = fetch.fetch_page(self.conn, url)
        self.conn.execute("INSERT INTO page(company_id, url, kind, status, chars, note) VALUES (?,?,?,?,?,?)",
                          (self.c["id"], url, kind, page.status, len(page.text), page.note))
        if not page.ok:
            gone = page.status == "not_found" or "unresolvable" in (page.note or "")
            self.outcome[url] = "missing" if gone else "unreadable"
            if kind == "security" and not gone and E.trust_host(page.final_url) and url not in self.trust_centres:
                self.trust_centres.append(url)      # trust.acme.com led to a hosted trust centre we could not read
            return page
        final_url = page.final_url or url
        final_host = (urlsplit(final_url).hostname or "").removeprefix("www.")
        hosted = None
        if registrable(final_host) != registrable(self.host):
            hosted = E.trust_host(final_url) if kind == "security" else None
            # Reached from the company's own address (trust.acme.com), it is theirs. Reached from a link, it must
            # name them: the link could be a vendor's or a customer's trust centre.
            own = registrable(urlsplit(url).hostname or "") == registrable(self.host)
            if not hosted or not (own or self.names_us(final_url, page)):
                page.status, page.note = "error", ("trust centre of another company" if hosted else "redirected off site")
                self.outcome[url] = "missing"
                return page
        self.outcome[url] = "read"
        if hosted:
            E.merge_compliance(self.ev, None, [], hosted, "", final_url)     # who hosts it (Sprinto: a customer)
        elif kind == "security" and not E.looks_like_security_page(page.final_url or url, page.title, page.text):
            kind = "security_unconfirmed"      # a product page behind a 'security' link answers nothing
            self.outcome[url] = "missing"
        self.ok_pages += 1
        self.pages[page.final_url or url] = page.text
        self.harvest(page)
        E.extract_rules(self.ev, kind, page.final_url or url, page.text, domain=self.host, company=self.name)
        if config.llm_enabled():
            data = llm.ask_json(E.PAGE_PROMPT.format(company=self.name, website=self.host, kind=kind,
                                                     url=page.final_url or url, text=clean.model_text(page.text)))
            if data:
                self.llm_used += 1
                E.merge_ai(self.ev, data, page.final_url or url, page.text, self.name, kind)
        if kind == "security" and self.ev["compliance"]["value"] is None:
            # A real security / trust page that names no certification: negative evidence, not unknown.
            E.merge_compliance(self.ev, "not_mentioned", [], None, "this security page names no certification",
                               page.final_url or url, "absent")
        if kind in ("about", "home", "customers"):
            self.people_from_text(page)
        if kind == "careers" and self.boards:
            self.read_boards()      # jobs often live in an embedded ATS board, not in the careers page text
        return page

    def names_us(self, url, page):
        text = f"{url}\n{page.title}\n{page.text[:3000]}"
        return search.mentions(self.name, text) or names_domain(text, self.host)

    def harvest(self, page):
        for href, text in page.links:
            for board, rx in BOARD_RES:
                m = rx.match(href)
                if m and (board, m.group(1).lower(), False) not in self.boards:
                    self.boards.append((board, m.group(1).lower(), False))
            host = (urlsplit(href).hostname or "").removeprefix("www.")
            if registrable(host) != registrable(self.host):
                url = href.split("#")[0]
                if E.trust_host(url) and url not in self.trust_centres:
                    self.trust_centres.append(url)
                continue
            kind = classify_link(href, text)
            if kind and href not in self.found[kind]:
                self.found[kind].append(href.split("#")[0])

    def people_from_text(self, page):
        lines = [ln.strip() for ln in page.text.splitlines() if ln.strip()]
        for i, ln in enumerate(lines):
            m = re.match(r"^([A-Z][a-z'’-]+(?: [A-Z][a-z'’-]+){1,2})\s*[—–,|-]\s*(.{3,80})$", ln)
            cand = (m.group(1), m.group(2)) if m else None
            if not cand and i + 1 < len(lines) and re.fullmatch(r"[A-Z][a-z'’-]+(?: [A-Z][a-z'’-]+){1,2}", ln):
                cand = (ln, lines[i + 1][:80])
            if cand and rubric.poc_tier(cand[1]) and E.works_here(cand[1], self.name):
                if not any(p["name"].lower() == cand[0].lower() for p in self.ev["_people"]):
                    self.ev["_people"].append({"name": cand[0], "title": cand[1], "url": page.final_url or page.url})

    # ---- outside signals ------------------------------------------------------------------------
    def read_board(self, board, slug, guessed):
        """One ATS feed request; it counts against the page budget like a page."""
        key = f"ats:{board}:{slug}"
        if key in self.tried or self.fetches_left() <= 0:
            return False
        self.tried.add(key)
        self.attempts += 1
        res = jobs_from_board(self.conn, board, slug, **({"owner": self.host} if guessed else {}))
        if not res:
            return False
        titles, descs, link = res
        if guessed and not titles:
            return False       # an empty guessed board may be another company's
        E.apply_jobs(self.ev, titles, link, authoritative=True, descriptions=descs)
        if "ats" not in self.ev["_checked"]:
            self.ev["_checked"].append("ats")
        return True

    def read_boards(self):
        """Boards found on the site (embedded in the careers page): read until one answers."""
        for board, slug, guessed in list(self.boards):
            if not guessed and self.read_board(board, slug, guessed):
                return True
        return False

    def search_signals(self):
        """G2 listing by exact slug; certification pages on the company's own site, queued to be read."""
        name = self.name
        # Indeed/Wellfound searches were dropped after the first live run: Serper returned only google.com/goto
        # wrappers, mostly for namesakes. Hiring evidence comes from the company's own careers page and ATS feed.
        res = search.serper(self.conn, f'site:g2.com/products "{name}"', num=5)
        for r in res or []:
            if g2_slug_matches(name, r["link"]):
                E.set_bool(self.ev, "b2b_software", True, r["title"][:200], r["link"], "api")
                if E._ENTERPRISE.search(r["snippet"]):
                    E.set_bool(self.ev, "enterprise_focus", True, r["snippet"][:200], r["link"], "api")
                break
        # Certification pages on the company's own site. They are queued to be READ, so the quote and allowlist
        # checks apply; a snippet alone never sets a certification.
        res = search.serper(self.conn, f'site:{self.host} ("SOC 2" OR "ISO 27001" OR "trust center" OR security)', num=6)
        for r in res or []:
            link = r["link"].split("#")[0]
            about_certs = (re.search(r"trust|security|compliance|soc-?2|iso|privacy|certif", urlsplit(link).path, re.I)
                           or re.search(r"SOC ?2|ISO ?27001|trust cent", r["title"] + " " + r.get("snippet", ""), re.I))
            if (registrable(urlsplit(link).hostname or "") == registrable(self.host) and link not in self.found["security"]
                    and about_certs):
                self.found["security"].append(link)

    # ---- planning -------------------------------------------------------------------------------
    # Signals whose evidence decides the most: the certification check can disqualify, careers / job boards carry
    # up to 35 points. They get the first claim on the page budget, but never the whole of it.
    CRITICAL = ("compliance", "hiring")

    def candidates(self, sig):
        """Where to look for one signal: links found on the site first, then guessed routes. Each is
        {"url", "kind", "guess"}; job boards use url 'ats:<board>:<slug>' and kind 'ats'."""
        h, label = self.host, self.host.split(".")[0]
        page = lambda u, k, g: {"url": u, "kind": k, "guess": g}                       # noqa: E731
        found_boards = [page(f"ats:{b}:{sl}", "ats", False) for b, sl, g in self.boards if not g]
        guessed_boards = [page(f"ats:{b}:{sl}", "ats", True) for b in ("greenhouse", "lever", "ashby")
                          for sl in sorted({label, re.sub(r"[^a-z0-9]", "", self.name.lower())})]
        if sig == "compliance":
            return ([page(u, "security", False) for u in self.trust_centres + self.found["security"]]
                    + [page(u, "security", True) for u in (f"https://trust.{h}/", f"https://{h}/security", f"https://{h}/trust")])
        if sig in ("hiring", "cloud"):     # cloud: job descriptions name the stack most often
            return (found_boards + [page(u, "careers", False) for u in self.found["careers"]]
                    + [page(f"https://{h}/careers", "careers", True)] + guessed_boards
                    + ([page(f"https://{h}/jobs", "careers", True)] if sig == "hiring" else []))
        if sig == "stage":                 # S2 p36: careers answers it most often; pricing is the next rung
            return ([page(u, "careers", False) for u in self.found["careers"]]
                    + [page(u, "pricing", False) for u in self.found["pricing"]] + [page(f"https://{h}/pricing", "pricing", True)])
        if sig == "enterprise_focus":
            return ([page(u, "pricing", False) for u in self.found["pricing"]]
                    + [page(u, "customers", False) for u in self.found["customers"]] + [page(f"https://{h}/pricing", "pricing", True)])
        if sig == "buyers":                # who they sell to
            return ([page(u, "customers", False) for u in self.found["customers"]]
                    + [page(u, "about", False) for u in self.found["about"]]
                    + [page(f"https://{h}/customers", "customers", True), page(f"https://{h}/about", "about", True)])
        return ([page(u, "about", False) for u in self.found["about"]]
                + [page(u, "customers", False) for u in self.found["customers"]] + [page(f"https://{h}/about", "about", True)])

    def next_target(self, missing):
        """Rank every untried place to look, across all missing signals:
        0 a link found on the site, for the certification check or careers
        1 the first guessed route for one of those two, if that signal has had no attempt yet
        2 a link found on the site, for any other signal
        3 any other guessed route, fewest attempts first
        Ties go to the earlier signal in `missing`. Returns (url, kind) or (None, None)."""
        best = None
        for i, sig in enumerate(missing):
            opts = [o for o in self.candidates(sig) if o["url"] not in self.tried]
            if not opts:
                self.mark_absent(sig, [o["url"] for o in self.candidates(sig) if o["kind"] != "ats"])
                continue
            o = opts[0]                    # candidates are ordered: found links before guesses
            crit = sig in self.CRITICAL
            tries = self.sig_tries.get(sig, 0)
            tier = (0 if crit else 2) if not o["guess"] else (1 if crit and tries == 0 else 3)
            key = (tier, tries, i)
            if best is None or key < best[0]:
                best = (key, sig, o)
        if best is None:
            return None, None
        _, sig, o = best
        self.sig_tries[sig] = self.sig_tries.get(sig, 0) + 1
        return o["url"], o["kind"]

    def settle_exhausted(self, missing):
        """Mark signals whose every candidate has been tried, without spending a fetch."""
        for sig in missing:
            cands = self.candidates(sig)
            if all(o["url"] in self.tried for o in cands):
                self.mark_absent(sig, [o["url"] for o in cands if o["kind"] != "ats"])

    def act(self, url, kind):
        if kind == "ats":
            _, board, slug = url.split(":", 2)
            guessed = not any(b == board and sl == slug and not g for b, sl, g in self.boards)
            if (board, slug, guessed) not in self.boards:
                self.boards.append((board, slug, guessed))
            return self.read_board(board, slug, guessed)
        return self.read(url, kind)

    def mark_absent(self, sig, cands=()):
        if sig in self.ev["_absent"]:
            return
        self.ev["_absent"].append(sig)
        if sig == "compliance":
            # Negative evidence only when the site has no security page at all (404, no such host, or the link
            # led to a product page). A blocked or failed fetch leaves certification UNKNOWN.
            seen = [self.outcome.get(u) for u in cands if u in self.outcome]
            if seen and all(o == "missing" for o in seen):
                if self.ev["compliance"]["value"] is None:
                    E.merge_compliance(self.ev, "not_mentioned", [], None,
                                       "no security or trust page found on the site", f"https://{self.host}/", "absent")
                self.ev["_checked"].append("security_absent")
            else:
                self.ev["_checked"].append("security_unreadable")
        elif sig == "hiring":
            self.ev["_checked"].append("careers_absent")
        elif sig == "stage":
            self.ev["_checked"].append("stage_absent")
        elif sig == "enterprise_focus":
            E.set_bool(self.ev, "enterprise_focus", False,
                       f"no enterprise signals on the {self.ok_pages} pages read", f"https://{self.host}/")

    def missing(self, stage):
        """The open questions, plus a hosted trust centre that is known but not read yet: it is where a
        certification would be, so another page that names none does not settle the question."""
        miss = E.missing_signals(self.ev, stage)
        if ("compliance" not in miss and self.ev["compliance"]["value"] in (None, "not_mentioned")
                and any(u not in self.tried for u in self.trust_centres)):
            miss.insert(0, "compliance")
        return miss

    # ---- main -------------------------------------------------------------------------------------
    def run(self):
        home_url = f"https://{self.host}/"
        home = self.read(home_url, "home")
        if home is None or not home.ok:
            flag = {"blocked": "fetch_blocked", "robots_disallowed": "fetch_robots_disallowed"}.get(
                getattr(home, "status", ""), "fetch_failed")
            self.flags.append(flag)
            return self.finish("flagged", note=f"homepage {getattr(home, 'status', 'error')}: "
                                                f"{getattr(home, 'note', '')}".strip(": "))
        self.search_signals()
        stage = self.c["funding_stage"]
        while True:
            dq = rubric.disqualifier(self.ev, stage, self.customer)
            if dq:
                return self.finish("dropped", drop_reason=dq)
            missing = self.missing(stage)
            if not missing:
                # Secondary research, inside the same page cap: an unknown signal that could move the company
                # across a band boundary is worth one more page before deciding.
                gaps = self.decision_gaps(stage)
                if gaps and self.fetches_left() > 0 and time.monotonic() - self.start <= TIME_BUDGET:
                    url, kind = self.next_target(gaps)
                    if url:
                        self.act(url, kind)
                        continue
                return self.finish("qualified")
            if self.fetches_left() <= 0:
                self.settle_exhausted(missing)       # every place tried? that is an answer, not a budget problem
                missing = self.missing(stage)
                if not missing:
                    continue
                self.flags.append("research_page_limit")
                return self.finish("flagged", note="fetch limit (homepage + 4) reached; still missing: " + ", ".join(missing))
            if time.monotonic() - self.start > TIME_BUDGET:
                self.flags.append("research_time_limit")
                return self.finish("flagged", note="time budget used; still missing: " + ", ".join(missing))
            url, kind = self.next_target(missing)
            if url is None:
                if not self.missing(stage):
                    continue
                self.flags.append("research_no_more_pages")
                return self.finish("flagged", note="no more pages to try; missing: "
                                   + ", ".join(self.missing(stage)))
            self.act(url, kind)

    def look_again_for_certificate(self):
        """Writing "you need SOC 2" to a company that has it, or that already uses Sprinto, is the worst mistake here. So
        before one is passed on: its own /security page, then a search of its own site only. Trust centres are often
        drawn by script and read as empty, but the search result still carries their words."""
        self.attempts = MAX_EXTRA_FETCHES + 1 - 2        # two pages of its own, whatever the research used
        self.read(f"https://{self.host}/security", "security")
        settled = lambda: self.ev["compliance"]["value"] == "certified" and self.ev["compliance"]["self_attested"]  # noqa: E731
        if settled():
            return
        found = certificate_search(self.conn, self.host, self.name)
        if found == "unclear":
            self.ev["compliance"].update(value=None, evidence=[])      # a control list proves neither yes nor no
        elif found and found["customer"]:
            E.merge_compliance(self.ev, None, [], "Sprinto", "", found["url"])
        elif found:
            E.merge_compliance(self.ev, "certified", found["frameworks"], None, found["quote"], found["url"], "api")
            self.ev["compliance"].update(self_attested=True, self_quote=found["claim"][:300], self_url=found["url"])

    def decision_gaps(self, stage):
        self.settle_negatives()
        total, bd, _, _ = rubric.score(self.ev, stage)
        if not rubric.at_stake(total, bd):
            return []
        research = {"cloud_native": "cloud", "security_sensitive": "buyers"}
        return [research[k] for k in rubric.unknown_signals(bd) if k in research and research[k] not in self.ev["_absent"]]

    def settle_negatives(self):
        """Turn 'looked and found nothing' into negative evidence. Anything not looked at stays unknown."""
        ev = self.ev
        if (ev["compliance"]["value"] == "not_mentioned"
                and any(self.outcome.get(u, "unreadable") == "unreadable" for u in self.trust_centres)):
            # They have a trust centre we could not read (often JavaScript-only): certification is unknown, not absent.
            ev["compliance"].update(value=None, evidence=[])
        if ev["cloud_stack"]["value"] is None and ev.get("_jd_read"):
            E.set_bool(ev, "cloud_stack", False, f"no cloud platform named in {ev['_jd_read']} job descriptions",
                       ev.get("_jd_url") or f"https://{self.host}/", "absent")
        rd = ev["regulated_data"]
        if not rd["areas"] and rd["value"] is None and "home" in ev["_checked"] and {"about", "customers"} & set(ev["_checked"]):
            rd["value"] = False
            rd["evidence"] = [{"text": "no regulated industry or data named on the home, about or customers pages read",
                               "url": f"https://{self.host}/", "method": "absent"}]

    def finish(self, status, drop_reason=None, note=None):
        conn, cid, ev = self.conn, self.c["id"], self.ev
        stage = self.c["funding_stage"]
        self.settle_negatives()
        self.persist()
        if stage is None:
            self.flags.append("no_round_found")
        stage_why = rubric.stage_answer(ev, stage)
        if not stage_why:          # S2 p36: right stage unanswered -> qualify at a lower rank, flagged
            self.flags.append("stage_unconfirmed")
            if status == "qualified":
                status = "flagged"
        if ev["b2b_software"]["value"] is None and status == "qualified":
            self.flags.append("b2b_unverified")
            status = "flagged"
        if ev["compliance"]["value"] in (None, "not_mentioned"):
            self.flags.append("cert_unfound")
        total, bd, conf, reasons = rubric.score(ev, stage)
        dq = drop_reason or rubric.disqualifier(ev, stage, self.customer)
        if not dq and total >= rubric.REVIEW and not ev["compliance"]["self_attested"] and ev["compliance"]["value"] != "in_progress":
            self.look_again_for_certificate()
            self.persist()
            total, bd, conf, reasons = rubric.score(ev, stage)
            dq = rubric.disqualifier(ev, stage, self.customer)
            if ev["compliance"]["value"] not in (None, "not_mentioned") and "cert_unfound" in self.flags:
                self.flags.remove("cert_unfound")
        incomplete = any(f.startswith("research_") or f.startswith("fetch_") for f in self.flags)
        unknown, stake = rubric.unknown_signals(bd), rubric.at_stake(total, bd)
        if not dq and stake:
            # Unknown is not negative: say what is missing and how far it could move the score.
            self.flags.append("evidence_gaps")
            gap = (f"Scored {total}; not checked: " + ", ".join(rubric.LABEL[k].lower() for k in unknown)
                   + f". If those were found it could reach {rubric.ceiling(total, bd)}.")
            note = f"{note}. {gap}" if note else gap
        if not dq and total < rubric.REVIEW and not incomplete and stake != "review":
            dq = f"Score {total} is under {rubric.REVIEW}: not enough ICP urgency"   # S2 p5: drop before contacts
        if dq:
            status = "dropped"
        elif total < rubric.QUALIFY:
            status = "flagged"
            self.flags.append("needs_review")     # 40–69: the Growth Lead spot-checks before any contact lookup
        icp = int(status in ("qualified", "flagged") and not dq and total >= rubric.QUALIFY)
        db.update_company(conn, cid, score=total, tier=rubric.tier(total), confidence=conf, breakdown_json=bd,
                          reasons_json=reasons, disqualifier=dq, icp_fit=icp, one_liner=ev["_one_liner"],
                          pages_fetched=self.ok_pages)
        if note:
            db.add_evidence(conn, cid, "research_note", note, f"https://{self.host}/", "", "absent")
        db.set_company_status(conn, cid, status, drop_reason=dq if status == "dropped" else None, flags=self.flags)
        conn.execute("DELETE FROM settings WHERE key=?", (f"evidence:{cid}",))
        db.set_setting(conn, f"evidence:{cid}", {k: v for k, v in ev.items()})
        if not dq and total >= rubric.REVIEW:
            self.brief(total)
        self.log(f"  {self.name} ({self.host}): {status} score={total} pages={self.ok_pages} llm={self.llm_used}"
                 + (f" [{dq}]" if dq else ""))
        return status

    def persist(self):
        """Every map value becomes evidence rows; only positive signals can later be cited in an email."""
        conn, cid, ev = self.conn, self.c["id"], self.ev
        for dim in E.BOOL_DIMS:
            for q in ev[dim]["evidence"]:
                db.add_evidence(conn, cid, dim, ev[dim]["value"], q["url"], q["text"], q["method"],
                                positive=ev[dim]["value"] is True)
        comp = ev["compliance"]
        for q in comp["evidence"]:
            db.add_evidence(conn, cid, "compliance", comp["value"], q["url"], q["text"], q["method"],
                            positive=comp["value"] in ("in_progress", "certified") and not comp["provider"] == "Sprinto")
        if comp["value"] == "not_mentioned" and not comp["evidence"]:
            db.add_evidence(conn, cid, "compliance", "not_mentioned", f"https://{self.host}/",
                            "no certification found on the pages read", "absent")
        rd = ev["regulated_data"]
        for q in rd["evidence"]:
            db.add_evidence(conn, cid, "regulated_data", ", ".join(rd["areas"]) or "none found", q["url"], q["text"],
                            q["method"], positive=bool(rd["areas"]))
        for q in ev["company_size"]["evidence"]:
            db.add_evidence(conn, cid, "company_size", ev["company_size"]["value"], q["url"], q["text"], q["method"],
                            positive=True)
        if self.c["funding_stage"] and self.c["source_url"]:
            db.add_evidence(conn, cid, "funding_stage", self.c["funding_stage"], self.c["source_url"],
                            db.get_setting(conn, f"stage_quote:{cid}") or self.c["headline"] or "", "news",
                            positive=self.c["funding_stage"] in rubric.TARGET_STAGES)
        if ev["_competitor"]:
            db.add_evidence(conn, cid, "competitor", "yes", f"https://{self.host}/", ev["_competitor"], "rule")
        # A listed company must have at least one evidence row (DB trigger): the homepage visit is one.
        db.add_evidence(conn, cid, "pages_checked", str(self.ok_pages), f"https://{self.host}/",
                        ", ".join(sorted(set(ev["_checked"]))), "absent")

    def brief(self, total):
        ev_view = {k: v for k, v in self.ev.items() if not k.startswith("_")}
        data = llm.ask_json(SUMMARY_PROMPT.format(company=self.name, website=self.host,
                                                  headline=self.c["headline"] or "(pasted)",
                                                  evidence=json.dumps(ev_view)[:6000], score=total))
        if data and data.get("summary"):
            db.update_company(self.conn, self.c["id"], summary=str(data["summary"])[:600],
                              angle=str(data.get("angle") or "")[:300])
        else:
            bits = [r for r in json.loads(db.get_company(self.conn, self.c["id"])["reasons_json"])]
            db.update_company(self.conn, self.c["id"],
                              summary=f"{self.name}: " + ("; ".join(bits) if bits else "few signals found") + ".")


def load_evidence(conn, company_id):
    return db.get_setting(conn, f"evidence:{company_id}") or E.new_evidence()


def research(conn, company_id, log=print):
    c = db.get_company(conn, company_id)
    if c is None or c["status"] != "new":
        raise ValueError("only a company with status 'new' can be researched")
    return Investigation(conn, c, log).run()
