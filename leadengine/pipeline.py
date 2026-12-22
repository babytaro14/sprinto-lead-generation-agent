"""The daily run: news -> candidates -> shortlist -> website -> research -> rank -> contacts -> drafts -> replies.

It never sends. One run at a time (a process-wide lock). Every missing key just skips that step, with a note.
"""
import json
import re
import threading
import traceback
from datetime import datetime, timezone

from collections import Counter

from . import config, contacts, db, evidence, fetch, ingest, llm, research, resolve, search
from .outreach import drafter, replies

_lock = threading.Lock()
NEWS_QUERIES = (
    "SaaS startup raises Series A funding",
    "SaaS raises Series B funding",
    "B2B software startup announces Series A round",
    "fintech software startup raises Series B",
    "healthcare software startup raises Series A",
    "AI infrastructure startup raises Series A enterprise customers",
)
# Plain words only: Serper's free plan rejects quoted phrases on the news endpoint, and returns 10 per query.
SERPER_NEWS_QUERIES = (
    "raises Series A software",
    "raises Series B software",
    "raises Series C platform",
    "Series A SaaS startup funding",
    "Series B B2B startup funding",
    "Series A fintech raises",
    "Series A healthtech raises",
    "Series A cybersecurity startup raises",
)
TARGET = {"Series A", "Series B", "Series C"}


def is_running():
    return _lock.locked()


def norm_name(name):
    n = re.sub(r"\b(inc|ltd|llc|corp|technologies|labs|hq|co)\b", "", (name or "").lower())
    return re.sub(r"[^a-z0-9]", "", n)


class RunLog:
    def __init__(self, conn, run_id):
        self.conn, self.run_id, self.lines = conn, run_id, []

    def __call__(self, msg):
        line = f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        self.lines.append(line)
        self.conn.execute("UPDATE run SET log=? WHERE id=?", ("\n".join(self.lines[-2000:]), self.run_id))
        self.conn.commit()


def collect_news(conn, log, stats, wide=False):
    """wide: the second look when too few companies fit. The last month instead of the last days."""
    items, per_source = [], Counter()
    days = 45 if wide else config.env_int("NEWS_LOOKBACK_DAYS", 10)
    for name, url in ingest.NEWS_FEEDS.items():
        got = [i for i in ingest.recent(ingest.read_feed(conn, url), days) if ingest.FUNDING_FILTER.search(i["title"])]
        items += [{**i, "source": name} for i in got]
        per_source[name] = len(got)
    log(f"RSS feeds: {sum(per_source.values())} funding items from {sum(1 for v in per_source.values() if v)}/"
        f"{len(ingest.NEWS_FEEDS)} feeds ({', '.join(f'{k} {v}' for k, v in per_source.most_common() if v)})")
    n_tav = 0
    if search.tavily_enabled():
        for q in NEWS_QUERIES[:config.env_int("NEWS_QUERIES_PER_RUN", 6)]:
            res = search.tavily(conn, q, topic="news", time_range="month" if wide else "week", max_results=20, ttl=search.NEWS_TTL)
            for r in res or []:
                items.append({"title": r["title"], "link": r["url"], "key": r["url"], "summary": r["content"][:300],
                              "published": None, "source": "tavily_news"})
                n_tav += 1
        log(f"Tavily news: {n_tav} results")
    else:
        log("Tavily key missing: news search skipped")
    n_ser = 0
    if search.serper_enabled():
        for q in SERPER_NEWS_QUERIES[:config.env_int("SERPER_NEWS_QUERIES_PER_RUN", 8)]:
            res = search.serper(conn, q, num=10, ttl=search.NEWS_TTL, kind="news", tbs="qdr:m" if wide else "qdr:w")
            for r in res or []:
                items.append({"title": r["title"], "link": r["link"], "key": r["link"], "summary": r["snippet"][:300],
                              "published": None, "source": "google_news"})
                n_ser += 1
        log(f"Google News (via Serper): {n_ser} results")
    seen, out, roundups = set(), [], []
    for i in items:
        k = re.sub(r"[^a-z0-9]", "", i["title"].lower())[:80]
        if not k or k in seen or not ingest.FUNDING_FILTER.search(i["title"]):
            continue
        seen.add(k)
        (roundups if ingest.ROUNDUP_TITLE.search(i["title"]) else out).append(i)
    out += expand_roundups(conn, roundups, log)
    stats["news_items"] = len(out)
    return out


def expand_roundups(conn, roundups, log):
    """A roundup post lists many rounds: each verified line becomes its own news item."""
    if not roundups or not config.llm_enabled():
        return []
    new, budget = [], config.env_int("ROUNDUPS_PER_RUN", 8)
    for r in roundups[:budget]:
        page = fetch.fetch_page(conn, r["link"])
        if not page.ok:
            continue
        for x in ingest.rounds_from_roundup(page.text):
            new.append({"title": x["quote"], "link": r["link"], "key": f"{r['link']}#{x['company'].lower()}",
                        "summary": x["quote"], "published": r.get("published"), "source": r["source"] + "_roundup",
                        "preset": x})
    log(f"Roundup posts: {len(new)} rounds read from {min(len(roundups), budget)} of {len(roundups)} roundups")
    return new


def named_in_item(name, item):
    """The model may only pick a company the headline or summary actually names."""
    text = evidence.norm(item["title"] + " \n " + (item.get("summary") or ""))
    return bool(name) and search.mentions(evidence.norm(name), text)


def prefer_named_headline(fresh):
    """Of several headlines about one company, the first seen is kept. If that one never names the company (the model
    took the name from the summary), put a later one that does in its place: its words steer the website search.
    Only a headline with the same stage is swapped in, and a 'not B2B' verdict on either is kept, so fit is unchanged."""
    first = {}
    for i, c in enumerate(fresh):
        if c["company"]:
            first.setdefault(norm_name(c["company"]), i)
    for j, new in enumerate(fresh):
        i = first.get(norm_name(new["company"])) if new["company"] else None
        if i is None or j <= i:
            continue
        old = fresh[i]
        if (search.mentions(old["company"], old["title"]) or not search.mentions(new["company"], new["title"])
                or new["stage"] != old["stage"]):
            continue
        if old["b2b"] is False or new["b2b"] is None:
            new["b2b"] = old["b2b"]
        fresh[i], fresh[j] = new, old
    return fresh


def stage1(conn, items, log, stats):
    """Headline -> candidate. Rules first; the LLM only for headlines the rules could not parse."""
    fresh = []
    for it in items:
        exists = conn.execute("SELECT 1 FROM feed_item WHERE source=? AND item_key=?", (it["source"], it["key"])).fetchone()
        if exists:
            continue
        pre = it.get("preset")
        if pre:     # from a roundup: name, stage and amount were already checked against the post's text
            fresh.append({**it, "company": pre["company"], "stage": pre["stage"], "amount": pre["amount"],
                          "b2b": pre["b2b"], "one_liner": pre["one_liner"],
                          "stage_quote": pre["quote"] if pre["stage"] else None})
            continue
        name = ingest.company_name_from_title(it["title"])
        fresh.append({**it, "company": name, "stage": ingest.stage_from_title(it["title"]),
                      "amount": ingest.amount_from_title(it["title"]), "b2b": None, "one_liner": None})
    need_llm = [i for i, c in enumerate(fresh) if not c["company"] or not c["stage"]]
    if need_llm and config.llm_enabled():
        got = ingest.llm_extract([fresh[i] for i in need_llm])
        for j, r in got.items():
            c = fresh[need_llm[j]]
            if not c["company"] and not named_in_item(ingest.clean_name(r.get("company")), c):
                c["name_rejected"] = True       # the rest of the answer is about that company, so none of it counts
                continue
            c["company"] = c["company"] or ingest.clean_name(r.get("company"))
            if not c["stage"] and r.get("stage"):
                # The model may only confirm a stage that is literally named in the headline or summary.
                st = str(r["stage"])
                if st.lower() in (c["title"] + " " + (c.get("summary") or "")).lower():
                    c["stage"] = st
            c["b2b"] = r.get("b2b_software")
            c["amount"] = c["amount"] or r.get("amount")
            c["one_liner"] = r.get("one_liner")
    for c in fresh:     # a bundled headline can pair one company with another's round
        if c["company"] and c["stage"] and not c.get("preset") and not ingest.stage_in_same_clause(c["title"], c["company"]):
            c["stage"] = None
    # Headlines often omit the round ("X raises $40M"). Read the article and accept a stage only when a sentence
    # about this raise names it; never infer it from the amount.
    budget = config.env_int("ARTICLE_READS_PER_RUN", 40)
    for c in fresh:
        if budget <= 0:
            break
        if c["company"] and not c["stage"] and c["b2b"] is not False and c["link"].startswith("http"):
            budget -= 1
            page = fetch.fetch_page(conn, c["link"])
            if page.ok:
                st, why = ingest.stage_from_article(page.text, c["company"])
                if st:
                    c["stage"], c["stage_quote"] = st, why
    stats["stage_from_article"] = sum(1 for c in fresh if c.get("stage_quote"))
    prefer_named_headline(fresh)
    passed, seen = [], set()
    known = {norm_name(r["name"]) for r in conn.execute("SELECT name FROM company WHERE name IS NOT NULL")}
    for c in fresh:
        reason = None
        nn = norm_name(c["company"])
        if not c["company"]:
            reason = ("company name not found in the news item" if c.get("name_rejected")
                      else "no company name in the headline")
        elif nn in seen:
            reason = "duplicate today"
        elif any(nn == norm_name(x) for x in ["vanta", "drata", "secureframe", "thoropass", "sprinto", "scrut", "hyperproof"]):
            reason = "competitor"
        elif c["stage"] not in TARGET:
            reason = f"stage {c['stage'] or 'not stated'} (need Series A–C)"
        elif c["b2b"] is False:
            reason = "not B2B software"
        elif nn in known:
            reason = "already known"
        seen.add(nn)
        conn.execute("INSERT OR IGNORE INTO feed_item(source, item_key, title, link, published_at, company_name, stage,"
                     " amount, status, skip_reason) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (c["source"], c["key"], c["title"][:300], c["link"],
                      c["published"].strftime("%Y-%m-%dT%H:%M:%SZ") if c["published"] else None,
                      c["company"], c["stage"], c["amount"], "skipped" if reason else "unresolved", reason))
        if not reason:
            passed.append(c)
        elif reason == "already known":
            requeue_on_funding(conn, nn, c)
    stats["candidates"], stats["stage1_passed"] = len(fresh), len(passed)
    passed.sort(key=lambda c: (c["b2b"] is not True, -(c["published"].timestamp() if c["published"] else 0)))
    log(f"Stage 1: {len(fresh)} new headlines, {len(passed)} passed (Series A–C, B2B, not seen before); "
        f"stage read from the article for {stats['stage_from_article']}")
    return passed


def requeue_on_funding(conn, nn, cand):
    """A company flagged 'no_round_found' comes back when fresh Series A–C news arrives (BUILD_SPEC)."""
    for r in db.rows(conn.execute("SELECT * FROM company WHERE status='flagged'")):
        if norm_name(r["name"]) == nn and "no_round_found" in db.company_flags(r):
            flags = [f for f in db.company_flags(r) if f != "no_round_found"]
            db.update_company(conn, r["id"], funding_stage=cand["stage"], funding_amount=cand["amount"],
                              headline=cand["title"], source_url=cand["link"])
            db.set_company_status(conn, r["id"], "new", flags=flags)


def add_candidates(conn, cands, run_id, log, stats):
    size = config.env_int("SHORTLIST_SIZE", 20)
    added, unresolved = 0, 0
    for c in cands:
        if added >= size:
            conn.execute("UPDATE feed_item SET status='skipped', skip_reason=? WHERE source=? AND item_key=?",
                         ("passed Stage 1, outside today's shortlist", c["source"], c["key"]))
            continue
        host, how = resolve.resolve_website(conn, c["company"], c["title"], c["link"], c.get("one_liner") or "")
        if not host:
            # Never guess a domain: the item stays 'unresolved' and is listed on Leads for you to fill in or dismiss.
            conn.execute("UPDATE feed_item SET skip_reason=? WHERE source=? AND item_key=?", (how, c["source"], c["key"]))
            log(f"  {c['company']}: {how} (kept for you under Leads → Website not found)")
            unresolved += 1
            continue
        cid, created = db.add_company(conn, host, c["company"], c["source"], c["link"], c["title"], c["stage"],
                                      c["amount"], run_id)
        if created and c.get("stage_quote"):
            db.set_setting(conn, f"stage_quote:{cid}", c["stage_quote"])     # the article sentence naming the round
        conn.execute("UPDATE feed_item SET status='resolved', company_id=? WHERE source=? AND item_key=?",
                     (cid, c["source"], c["key"]))
        if created:
            added += 1
            log(f"  {c['company']} -> {host} ({how})")
        conn.commit()
    stats["shortlisted"] = added
    stats["website_not_found"] = unresolved


def unresolved_items(conn):
    """Candidates that passed Stage 1 but have no confirmed website. Kept visible until you decide."""
    return db.rows(conn.execute(
        "SELECT id, source, title, link, company_name, stage, amount, skip_reason, fetched_at FROM feed_item"
        " WHERE status='unresolved' AND company_id IS NULL ORDER BY fetched_at DESC, id DESC"))


def set_website_by_hand(conn, item_id, website):
    """You supply the website for an unresolved candidate. Returns (company_id, created)."""
    item = conn.execute("SELECT * FROM feed_item WHERE id=? AND status='unresolved'", (item_id,)).fetchone()
    if not item:
        raise ValueError("no unresolved item with that id")
    host = db.normalize_website(website)             # raises ValueError on anything that is not a host
    if resolve.registrable(host) in resolve.SKIP_DOMAINS:
        raise ValueError(f"{host} is a news, social or directory site, not the company's own website")
    cid, created = db.add_company(conn, host, item["company_name"], item["source"], item["link"], item["title"],
                                  item["stage"], item["amount"])
    conn.execute("UPDATE feed_item SET status='resolved', company_id=?, skip_reason=? WHERE id=?",
                 (cid, "website added by you", item_id))
    db.audit(conn, "website_set_by_human", "human", cid, item_id=item_id, website=host)
    return cid, created


def dismiss_unresolved(conn, item_id):
    n = conn.execute("UPDATE feed_item SET status='skipped', skip_reason='dismissed by you' WHERE id=? "
                     "AND status='unresolved'", (item_id,)).rowcount
    if not n:
        raise ValueError("no unresolved item with that id")
    db.audit(conn, "unresolved_dismissed", "human", None, item_id=item_id)


def notify_drafts_waiting(conn, log):
    """Optional (ALERT_DRAFTS=1, Gmail connected): one short note to your own inbox when drafts wait for review."""
    if config.env("ALERT_DRAFTS", "0") != "1":
        return
    from .outreach import senders
    n = conn.execute("SELECT COUNT(*) FROM draft WHERE status IN ('pending','edited')").fetchone()[0]
    to = config.env("REDIRECT_TO")
    sender = senders.get_sender(conn)
    if not n or not to or "@" not in to or not getattr(sender, "real", False) or not sender.ready()[0]:
        return
    body = (f"{n} draft{'s' if n != 1 else ''} waiting for your review.\n\n"
            f"Open http://127.0.0.1:{config.env('PORT', '8000')}/#review")
    try:
        sender.send(senders.build_message(None, to, f"[Lead engine] {n} drafts waiting", body))
        log(f"Alert sent to your inbox: {n} drafts waiting")
    except Exception as e:
        log(f"Drafts-waiting alert failed: {type(e).__name__}")


def run_cost():
    """S2 p34 'cost per run'. LLM dollars come from OpenRouter's usage report; searches and Hunter lookups are
    counted and priced at the paid-plan unit prices in .env (they are free-tier credits in this build)."""
    u = llm.usage
    serper, tavily, hunter = search.state["serper_queries"], search.state["tavily_queries"], contacts.state["credits_used"]
    unit = {"serper": float(config.env("SERPER_UNIT_USD", "0.001")), "tavily": float(config.env("TAVILY_UNIT_USD", "0.008")),
            "hunter": float(config.env("HUNTER_UNIT_USD", "0.049"))}
    paid = serper * unit["serper"] + tavily * unit["tavily"] + hunter * unit["hunter"]
    return {"llm_calls": u["calls"], "llm_tokens": u["prompt_tokens"] + u["completion_tokens"],
            "llm_usd": round(u["cost"], 4), "serper": serper, "tavily": tavily, "hunter": hunter,
            "apis_usd_at_paid_prices": round(paid, 4), "total_usd": round(u["cost"] + paid, 4)}


def rank_and_contact(conn, log, stats, run_id):
    top_n = config.env_int("TOP_N", 10)
    # S2 p34: shortlist of 10; ties go to the company funded in the last 18 months
    fit = db.rows(conn.execute(
        "SELECT c.*, (SELECT MAX(f.published_at) FROM feed_item f WHERE f.company_id=c.id) AS funded_at "
        "FROM company c WHERE c.icp_fit=1 AND c.status IN ('qualified','flagged') "
        "ORDER BY c.score DESC, (funded_at >= strftime('%Y-%m-%dT%H:%M:%SZ','now','-548 days')) DESC, "
        "c.confidence DESC LIMIT ?", (top_n,)))
    conn.execute("UPDATE company SET rank=NULL WHERE status IN ('qualified','flagged')")
    for i, c in enumerate(fit, 1):
        conn.execute("UPDATE company SET rank=? WHERE id=?", (i, c["id"]))
    stats["icp_fit"] = len(fit)
    if not contacts.enabled():
        log("Hunter key missing: contact lookup skipped")
    with_email, drafted = 0, 0
    for c in fit:
        if contacts.primary_contact(conn, c["id"]):
            with_email += 1
        elif contacts.enabled() and "no_contact" not in db.company_flags(c):
            ev = research.load_evidence(conn, c["id"])
            if contacts.find_contact(conn, c, ev, log):
                with_email += 1
        conn.commit()
        if contacts.primary_contact(conn, c["id"]) and not conn.execute(
                "SELECT 1 FROM draft WHERE company_id=? AND kind='outreach'", (c["id"],)).fetchone():
            try:
                drafter.create_draft(conn, c["id"], "outreach")
                drafted += 1
            except ValueError as e:
                log(f"  draft skipped for {c['name']}: {e}")
            conn.commit()
    stats["with_email"], stats["drafted"] = with_email, drafted
    log(f"Top {len(fit)}: {with_email} with a contact email, {drafted} new drafts waiting for review")


def fit_count(conn):
    return conn.execute("SELECT COUNT(*) FROM company WHERE icp_fit=1 AND status IN ('qualified','flagged')").fetchone()[0]


def second_pass(conn, log, stats, run_id):
    """S5 p31: at least 3 ICP-fit prospects. With fewer, look again further back, once per run. The bar stays the same."""
    want = config.env_int("MIN_FIT", 3)
    have = fit_count(conn)
    if have >= want:
        return
    log(f"Only {have} compan{'y fits' if have == 1 else 'ies fit'}, {want} wanted: second pass over the last month")
    extra = {}
    waiting = db.rows(conn.execute("SELECT * FROM feed_item WHERE status='skipped' AND company_id IS NULL AND "
                                   "skip_reason='passed Stage 1, outside today''s shortlist' ORDER BY published_at DESC LIMIT 20"))
    cands = [{"company": f["company_name"], "title": f["title"], "link": f["link"], "source": f["source"], "key": f["item_key"],
              "stage": f["stage"], "amount": f["amount"]} for f in waiting]
    cands += stage1(conn, collect_news(conn, log, extra, wide=True), log, extra)
    conn.commit()
    add_candidates(conn, cands, run_id, log, extra)
    for r in db.rows(conn.execute("SELECT id FROM company WHERE status='new' ORDER BY id LIMIT ?", (config.env_int("SHORTLIST_SIZE", 20),))):
        try:
            research.research(conn, r["id"], log)
        except Exception as e:
            log(f"  research failed for company {r['id']}: {type(e).__name__}: {e}")
        conn.commit()
        if fit_count(conn) >= want + 2:          # enough, with two spare: stop spending
            break
    again = {}
    rank_and_contact(conn, log, again, run_id)
    stats.update(icp_fit=again["icp_fit"], with_email=again["with_email"], drafted=stats["drafted"] + again["drafted"], second_pass=True)
    log(f"After the second pass: {fit_count(conn)} fit" + ("" if fit_count(conn) >= want else ". Still too few: the bar was not lowered"))


# `run --further`: the past year instead of the past weeks, in the fields where buyers ask for a certificate, and job ads
# that say the work on one has only begun. Same Stage 1, research, scoring and bar as every other search.
FURTHER_NEWS = [f'raises {st} {field} software' for field in (
    "healthcare operations", "HR payroll", "fintech infrastructure", "insurance", "legal", "procurement", "logistics", "data platform",
    "customer support AI", "construction", "manufacturing", "accounting automation", "recruiting", "clinical trials", "property management",
    "education", "supply chain", "government", "sales automation") for st in ("Series A", "Series B")]
# Plain words: the search service answers quoted phrases with nothing.
FURTHER_JOBS = [f"site:jobs.ashbyhq.com {words}" for words in (
    "first compliance hire SOC 2 Series A SaaS", "SOC 2 readiness Series A", "first GRC hire build compliance program",
    "GRC lead ISO 27001 from scratch startup", "security compliance lead first hire enterprise customers",
    "compliance manager SOC 2 Series B software", "founding security engineer SOC 2 customers",
    "we are pursuing SOC 2 enterprise customers", "lead our first SOC 2 audit", "obtain SOC 2 Type I startup",
    "HIPAA SOC 2 program from zero healthcare AI Series A", "first security hire Series A SaaS")]
FURTHER_JOBS += [f"site:{board} {words}" for board in ("job-boards.greenhouse.io", "jobs.lever.co") for words in (
    "first security compliance hire SOC 2 startup Series A", "build GRC program from scratch SOC 2 SaaS Series B")]
_AD_NAME = re.compile(r"(?:\s@\s|\bat\s)([A-Z0-9][\w.&' -]{1,40}?)(?:\s*[-|(\u2013\u00b7].*)?$")


def funding_story(conn, name):
    """The headline that names this company and its Series A-C round, or None. An ad alone never proves a round."""
    # The past year only: an old round once passed a company that had long been listed.
    for r in search.serper(conn, f"{name} raises Series funding round startup", num=10, tbs="qdr:y") or []:
        title, st = r["title"], ingest.stage_from_title(r["title"])
        if st in TARGET and search.mentions(name, title) and ingest.FUNDING_FILTER.search(title) and ingest.stage_in_same_clause(title, name):
            return r
    return None


def collect_further(conn, log):
    items, seen, ads = [], set(), {}
    for q in FURTHER_JOBS:
        for r in search.serper(conn, q, num=10, ttl=search.NEWS_TTL) or []:
            m = _AD_NAME.search(r["title"])
            if m:
                ads.setdefault(ingest.clean_name(m.group(1)), r["title"])
    known = {norm_name(r["name"]) for r in conn.execute("SELECT name FROM company WHERE name IS NOT NULL")}
    for name in [n for n in ads if n and norm_name(n) not in known][:45]:
        r = funding_story(conn, name)
        if r:
            items.append({"title": r["title"], "link": r["link"], "key": r["link"], "summary": r["snippet"][:300], "published": None,
                          "source": "job_ad", "preset": {"company": name, "stage": ingest.stage_from_title(r["title"]), "b2b": None,
                          "amount": ingest.amount_from_title(r["title"]), "one_liner": None, "quote": r["title"]}})
    n = len(items)
    for q in FURTHER_NEWS:
        for r in search.serper(conn, q, num=10, ttl=search.NEWS_TTL, kind="news", tbs="qdr:y") or []:
            k = re.sub(r"[^a-z0-9]", "", r["title"].lower())[:80]
            if k and k not in seen and ingest.FUNDING_FILTER.search(r["title"]) and not ingest.ROUNDUP_TITLE.search(r["title"]):
                seen.add(k)
                items.append({"title": r["title"], "link": r["link"], "key": r["link"], "summary": r["snippet"][:300], "published": None,
                              "source": "google_news"})
    log(f"Further back: {len(ads)} companies advertising security or compliance work, {n} of them with a Series A-C story; "
        f"{len(items) - n} funding stories from the past year")
    return items


DIRECTORY = "https://yc-oss.github.io/api/tags/saas.json"      # a public list of the software companies Y Combinator funded
_ASKED = re.compile(r"health|fintech|financ|bank|insur|legal|hr\b|human resources|payroll|security|compliance|government|enterprise|"
                    r"infrastructure|data|procurement|accounting", re.I)      # fields whose buyers ask for a certificate


def collect_directory(conn, log, stats, limit=30):
    """Small, hiring companies from the directory. The list says nothing about certificates or rounds, so each company's
    own site is searched for a certificate first, and a round counts only when a story from the past year names it."""
    entries = db.cache_get(conn, "directory:saas", 86400)
    if entries is None:
        try:
            code, data = fetch.get_json(DIRECTORY)
        except Exception:
            code, data = 0, None
        if code != 200 or not isinstance(data, list):
            log("Startup directory: not available")
            return 0
        keep = ("name", "website", "url", "one_liner", "team_size", "isHiring", "status", "tags", "industries", "batch")
        entries = [{k: e.get(k) for k in keep} for e in data if isinstance(e, dict)]
        db.cache_put(conn, "directory:saas", entries)
    seen = {r[0] for r in conn.execute("SELECT item_key FROM feed_item WHERE source='yc_directory'")}
    names = {norm_name(r[0]) for r in conn.execute("SELECT name FROM company WHERE name IS NOT NULL")}
    fits = [e for e in entries if e["status"] == "Active" and e["isHiring"] and e["name"] and e["website"] and e["url"] not in seen
            and 20 <= (e["team_size"] or 0) <= 200 and norm_name(e["name"]) not in names]
    asked = lambda e: bool(_ASKED.search(" ".join([*(e["tags"] or []), *(e["industries"] or []), e["one_liner"] or ""])))   # noqa: E731
    fits.sort(key=lambda e: (not asked(e), abs(e["team_size"] - 60)))
    looked, certified, added = 0, 0, 0
    for e in fits:
        if added >= limit:
            break
        try:
            host = db.normalize_website(e["website"])
        except ValueError:
            continue
        looked += 1
        found, cid, why = research.certificate_search(conn, host, e["name"]), None, None
        if isinstance(found, dict):
            certified += 1
            why = "already a Sprinto customer" if found["customer"] else "already certified: " + found["quote"][:200]
        else:
            r = funding_story(conn, e["name"])
            st = ingest.stage_from_title(r["title"]) if r else None
            cid, new = db.add_company(conn, host, e["name"], "yc_directory", r["link"] if r else e["url"],
                                      r["title"] if r else None, st, ingest.amount_from_title(r["title"]) if r else None)
            added += new
        conn.execute("INSERT OR IGNORE INTO feed_item(source, item_key, title, link, company_name, status, skip_reason, company_id) "
                     "VALUES ('yc_directory',?,?,?,?,?,?,?)", (e["url"], (e["one_liner"] or e["name"])[:300], e["url"], e["name"],
                                                             "skipped" if why else "resolved", why, cid))
        conn.commit()
    stats.update(directory_checked=looked, directory_certified=certified, directory_added=added)
    log(f"Startup directory: {len(fits)} hiring companies of 20-200 people; {looked} looked at, {certified} already certified, {added} to research")
    return added


def run_further(path=None, limit=25):
    if not _lock.acquire(blocking=False):
        return None
    try:
        with db.connect(path) as conn:
            if db.dataset(conn) == "dummy":
                raise RuntimeError("this is the dummy dataset: live runs are refused")
            run_id = conn.execute("INSERT INTO run(trigger) VALUES ('further')").lastrowid
            conn.commit()
            log, stats, want = RunLog(conn, run_id), {}, config.env_int("MIN_FIT", 3)
            search.reset_run()
            contacts.reset_run()
            llm.reset_usage()
            try:
                cands = stage1(conn, collect_further(conn, log), log, stats)
                cands.sort(key=lambda c: c["source"] != "job_ad")          # the clearest need first
                add_candidates(conn, cands, run_id, log, stats)
                collect_directory(conn, log, stats, limit)
                for r in db.rows(conn.execute("SELECT id FROM company WHERE status='new' ORDER BY id LIMIT ?", (limit,))):
                    try:
                        research.research(conn, r["id"], log)
                    except Exception as e:
                        log(f"  research failed for company {r['id']}: {type(e).__name__}: {e}")
                    conn.commit()
                    if fit_count(conn) >= want + 2:
                        break
                rank_and_contact(conn, log, stats, run_id)
                status = "done"
            except Exception:
                log(traceback.format_exc())
                status = "failed"
            stats["cost"] = run_cost()
            conn.execute("UPDATE run SET status=?, stats_json=?, finished_at=? WHERE id=?", (status, json.dumps(stats), db.now(), run_id))
            return run_id
    finally:
        _lock.release()


def run_daily(trigger="manual", path=None, research_limit=None):
    if not _lock.acquire(blocking=False):
        return None
    try:
        with db.connect(path) as conn:
            if db.dataset(conn) == "dummy":
                raise RuntimeError("this is the dummy dataset: live runs are refused")
            cur = conn.execute("INSERT INTO run(trigger) VALUES (?)", (trigger,))
            run_id = cur.lastrowid
            conn.commit()
            log = RunLog(conn, run_id)
            stats = {}
            search.reset_run()
            contacts.reset_run()
            llm.reset_usage()
            try:
                log(f"Run {run_id} started ({trigger}). LLM {'on' if config.llm_enabled() else 'off'}, "
                    f"Tavily {'on' if search.tavily_enabled() else 'off'}, Serper {'on' if search.serper_enabled() else 'off'}, "
                    f"Hunter {'on' if contacts.enabled() else 'off'}")
                items = collect_news(conn, log, stats)
                cands = stage1(conn, items, log, stats)
                conn.commit()
                add_candidates(conn, cands, run_id, log, stats)
                todo = db.rows(conn.execute("SELECT id FROM company WHERE status='new' ORDER BY id LIMIT ?",
                                            (research_limit or config.env_int("SHORTLIST_SIZE", 20),)))
                log(f"Researching {len(todo)} companies")
                counts = {}
                for r in todo:
                    try:
                        st = research.research(conn, r["id"], log)
                    except Exception as e:
                        log(f"  research failed for company {r['id']}: {type(e).__name__}: {e}")
                        st = "error"
                    counts[st] = counts.get(st, 0) + 1
                    conn.commit()
                stats.update(counts)
                rank_and_contact(conn, log, stats, run_id)
                second_pass(conn, log, stats, run_id)
                n = replies.poll_gmail(conn, log)
                if n:
                    log(f"Gmail: {n} new replies")
                replies.due_followups(conn, log)
                from .booking import agent as booking
                booking.check_silence(conn, log)
                notify_drafts_waiting(conn, log)
                stats["search_queries"] = search.state["tavily_queries"] + search.state["serper_queries"]
                stats["hunter_calls"] = contacts.state["credits_used"]
                stats["cost"] = run_cost()
                if llm.last_error["msg"]:
                    stats["llm_last_error"] = llm.last_error["msg"]
                log("Done: " + json.dumps(stats))
                conn.execute("UPDATE run SET status='done', stats_json=?, finished_at=? WHERE id=?",
                             (json.dumps(stats), db.now(), run_id))
            except Exception:
                log(traceback.format_exc())
                conn.execute("UPDATE run SET status='failed', stats_json=?, finished_at=? WHERE id=?",
                             (json.dumps(stats), db.now(), run_id))
            return run_id
    finally:
        _lock.release()


def research_pasted(path=None, log=print):
    """Research companies added by paste (status new), outside the daily schedule."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        with db.connect(path) as conn:
            search.reset_run()
            contacts.reset_run()
            llm.reset_usage()
            cur = conn.execute("INSERT INTO run(trigger) VALUES ('paste')")
            run_id = cur.lastrowid
            conn.commit()
            rl = RunLog(conn, run_id)
            stats = {}
            for r in db.rows(conn.execute("SELECT id FROM company WHERE status='new' ORDER BY id LIMIT 20")):
                st = research.research(conn, r["id"], rl)
                stats[st] = stats.get(st, 0) + 1
                conn.commit()
            rank_and_contact(conn, rl, stats, run_id)
            stats["cost"] = run_cost()
            conn.execute("UPDATE run SET status='done', stats_json=?, finished_at=? WHERE id=?",
                         (json.dumps(stats), db.now(), run_id))
            return run_id
    finally:
        _lock.release()


def mark_stale_runs(path=None):
    with db.connect(path) as conn:
        conn.execute("UPDATE run SET status='failed', log=log || '\nmarked failed: stale on startup' "
                     "WHERE status='running' AND started_at < strftime('%Y-%m-%dT%H:%M:%SZ','now','-2 hours')")


def rescore_all(path=None, log=print):
    """Re-research every listed company under the current rubric (pages come from the 7-day cache).
    Companies already contacted keep their state."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        with db.connect(path) as conn:
            search.reset_run()
            contacts.reset_run()
            llm.reset_usage()
            run_id = conn.execute("INSERT INTO run(trigger) VALUES ('rescore')").lastrowid
            conn.commit()
            rl = RunLog(conn, run_id)
            before = {r["id"]: (r["name"], r["score"], r["status"]) for r in db.rows(conn.execute(
                "SELECT id, name, score, status FROM company WHERE status IN ('qualified','flagged','dropped') "
                "AND id NOT IN (SELECT company_id FROM draft WHERE status='sent')"))}
            for cid, c in before.items():
                co = db.get_company(conn, cid)
                keep = [f for f in db.company_flags(co) if f in ("no_contact", "needs_human_triage")]
                conn.execute("UPDATE company SET status='new', drop_reason=NULL, disqualifier=NULL, icp_fit=0, rank=NULL,"
                             " flags=? WHERE id=?", (",".join(keep), cid))
                conn.execute("DELETE FROM evidence WHERE company_id=?", (cid,))
                conn.execute("DELETE FROM settings WHERE key=?", (f"evidence:{cid}",))
            conn.commit()
            stats = {}
            for cid in before:
                try:
                    st = research.research(conn, cid, rl)
                except Exception as e:
                    rl(f"  rescore failed for company {cid}: {type(e).__name__}: {e}")
                    st = "error"
                stats[st] = stats.get(st, 0) + 1
                conn.commit()
            rank_and_contact(conn, rl, stats, run_id)
            changes = []
            for cid, (name, old, old_status) in before.items():
                r = db.get_company(conn, cid)
                changes.append({"name": name, "before": old, "after": r["score"], "was": old_status,
                                "now": r["status"], "tier": r["tier"], "why": r["drop_reason"] or ""})
            stats["changes"] = changes
            stats["cost"] = run_cost()
            conn.execute("UPDATE run SET status='done', stats_json=?, finished_at=? WHERE id=?",
                         (json.dumps(stats), db.now(), run_id))
            return run_id, changes
    finally:
        _lock.release()
