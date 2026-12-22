"""Point of contact for the top-ranked companies only. Strict mode (decision D3):
Hunter emails only; a pattern guess is kept only when Hunter's verifier says 'valid'; no LinkedIn.
Ladder (S2 p6): security/compliance head -> IT/infrastructure head -> CTO/VP Eng -> Founder/CEO; under ~50 people
start at the CTO or Founder. Nobody on the ladder -> the company is flagged for human triage.
"""
import re
import unicodedata

from . import config, db, evidence as E, rubric
from .fetch import get_json

HUNTER = "https://api.hunter.io/v2"
CACHE_TTL = 30 * 86400
MIN_CONFIDENCE = 50
GENERIC = re.compile(r"^(?:info|hello|contact|sales|support|team|admin|office|hi|careers|jobs|press|media|marketing|"
                     r"billing|noreply|no-reply)@", re.I)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)
state = {"hunter_off": False, "credits_used": 0}


def enabled():
    return config.DEMO or bool(config.env("HUNTER_API_KEY"))


def reset_run():
    state.update(hunter_off=False, credits_used=0)


def hunter(conn, path, params, cache=True):
    if not enabled() or state["hunter_off"]:
        return None
    key = "hunter:" + path + ":" + "&".join(f"{k}={params[k]}" for k in sorted(params))
    if cache:
        hit = db.cache_get(conn, key, CACHE_TTL)
        if hit is not None:
            return hit
    try:
        code, data = get_json(f"{HUNTER}/{path}", params=params,
                              headers={"X-API-KEY": config.env("HUNTER_API_KEY", "demo")})
    except Exception:
        return None
    if code in (401, 402, 403, 429):
        state["hunter_off"] = True      # quota or auth: stop for the rest of the run, change nothing
        return None
    if code >= 400 or not isinstance(data, dict):
        return None
    state["credits_used"] += 1
    data = data.get("data") or {}
    if cache:
        db.cache_put(conn, key, data)
    return data


def account(conn):
    if not enabled():
        return None
    hit = db.cache_get(conn, "hunter:account", 600)
    if hit is not None:
        return hit
    try:
        code, data = get_json(f"{HUNTER}/account", headers={"X-API-KEY": config.env("HUNTER_API_KEY", "demo")})
    except Exception:
        return None
    if code != 200 or not isinstance(data, dict):
        return None
    d = data.get("data") or {}
    req = d.get("requests") or {}
    out = {"searches_used": (req.get("searches") or {}).get("used"),
           "searches_available": (req.get("searches") or {}).get("available"),
           "verifications_used": (req.get("verifications") or {}).get("used"),
           "verifications_available": (req.get("verifications") or {}).get("available"),
           "plan": d.get("plan_name")}
    db.cache_put(conn, "hunter:account", out)
    return out


def _fold(name):
    return unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower().strip()


def _render_pattern(pattern, first, last):
    f, l = re.sub(r"[^a-z]", "", _fold(first)), re.sub(r"[^a-z]", "", _fold(last))
    if not f:
        return None
    return (pattern or "{first}").replace("{first}", f).replace("{last}", l).replace("{f}", f[:1]).replace("{l}", l[:1])


def find_contact(conn, company, ev, log=print):
    """Collect, rank, resolve an email, verify; save up to 6 people. Returns the primary contact dict or None."""
    domain, name = company["website"], company["name"] or company["website"]
    people = {}

    def add(p):
        key = _fold(p.get("name") or p.get("email") or "")
        if not key:
            return
        cur = people.setdefault(key, {})
        for k, v in p.items():
            if v and not cur.get(k):
                cur[k] = v

    data = hunter(conn, "domain-search", {"domain": domain, "limit": 10, "type": "personal"})
    pattern = (data or {}).get("pattern")
    for e in (data or {}).get("emails") or []:
        nm = " ".join(x for x in (e.get("first_name"), e.get("last_name")) if x)
        verification = (e.get("verification") or {}).get("status")
        add({"name": nm or None, "title": e.get("position"), "email": e.get("value"), "email_source": "hunter",
             "email_status": verification or "unknown", "confidence": e.get("confidence"), "source": "hunter",
             "source_url": ((e.get("sources") or [{}])[0] or {}).get("uri")})
    for p in ev.get("_people") or []:
        if E.works_here(p["title"], name):
            add({"name": p["name"], "title": p["title"], "source": "website", "source_url": p["url"]})

    headcount = (ev.get("company_size") or {}).get("min")
    ranked = []
    for p in people.values():
        t = rubric.poc_tier(p.get("title"), headcount)
        if t is None:
            continue
        if p.get("email") and (GENERIC.match(p["email"]) or p.get("email_status") == "invalid"):
            continue
        if p.get("email") and (p.get("confidence") or 0) < MIN_CONFIDENCE and p.get("email_source") == "hunter":
            continue
        p["tier"] = t
        ranked.append(p)
    ranked.sort(key=lambda p: (p["tier"], not rubric.EXACT_TITLES.match((p.get("title") or "").strip()),
                               not p.get("email"), -(p.get("confidence") or 0)))

    chosen = []
    for p in ranked[:4]:
        if not p.get("email") and p.get("name") and len(p["name"].split()) >= 2:
            first, last = p["name"].split()[0], p["name"].split()[-1]
            f = hunter(conn, "email-finder", {"domain": domain, "first_name": first, "last_name": last})
            if f and f.get("email") and (f.get("score") or 0) >= MIN_CONFIDENCE:
                p.update(email=f["email"], email_source="hunter finder", confidence=f.get("score"),
                         email_status=(f.get("verification") or {}).get("status") or "unknown")
            elif pattern:
                guess = _render_pattern(pattern, first, last)
                if guess:
                    p.update(email=f"{guess}@{domain}", email_source="pattern", email_status="unverified guess")
        if p.get("email"):
            chosen.append(p)
        if len(chosen) >= 2:
            break

    # Verify the primary (and any pattern guess: strict mode keeps a guess only if Hunter says 'valid').
    final = []
    for i, p in enumerate(chosen):
        needs = p.get("email_source") == "pattern" or (
            i == 0 and config.env("HUNTER_VERIFY", "1") == "1" and p.get("email_status") not in ("valid", "invalid"))
        if needs:
            v = hunter(conn, "email-verifier", {"email": p["email"]}, cache=False)
            if v:
                p["email_status"] = v.get("status") or v.get("result") or p.get("email_status")
        if p.get("email_source") == "pattern" and p.get("email_status") != "valid":
            continue
        if p.get("email_status") in ("invalid", "disposable"):
            continue
        final.append(p)

    conn.execute("DELETE FROM contact WHERE company_id=? AND id NOT IN (SELECT contact_id FROM draft)", (company["id"],))
    primary = None
    for i, p in enumerate(final):
        if not EMAIL_RE.match(p["email"] or ""):
            continue
        conn.execute("INSERT OR IGNORE INTO contact(company_id, name, title, tier, email, email_source, email_status,"
                     " confidence, source, source_url, is_primary) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (company["id"], p.get("name"), p.get("title"), p.get("tier"), p["email"].lower(),
                      p.get("email_source"), p.get("email_status"), p.get("confidence"), p.get("source"),
                      p.get("source_url"), 1 if i == 0 else 0))
        if i == 0:
            primary = p
    if primary is None:          # S2 p6: no one on the ladder -> human triage, never a generic inbox
        flags = db.company_flags(company) + ["no_contact", "needs_human_triage"]
        db.update_company(conn, company["id"], flags=",".join(dict.fromkeys(flags)))
    log(f"  contact for {name}: " + (f"{primary.get('name') or ''} <{primary['email']}> ({primary.get('title')}, "
                                     f"{primary.get('email_status')})" if primary else "none found"))
    return primary


def primary_contact(conn, company_id):
    return db.one(conn.execute("SELECT * FROM contact WHERE company_id=? ORDER BY is_primary DESC, tier, id LIMIT 1",
                               (company_id,)))
