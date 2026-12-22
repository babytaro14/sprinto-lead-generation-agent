"""Hybrid retrieval over past sends: metadata similarity + BM25 keywords, fused with Reciprocal Rank Fusion.

Examples shape style, never facts: the claim check still runs on every new draft.
"""
import json
import math
import re

from .. import db
from ..research import load_evidence
from ..rubric import poc_tier

META_W = {"stage": 0.20, "size": 0.20, "industry": 0.20, "lead": 0.15, "signals": 0.10, "poc": 0.10, "frameworks": 0.05}
STAGE_RANK = {"Series A": 1, "Series B": 2, "Series C": 3}
RRF_K = 60
FEW_SHOT_K = 3
CORRECTIONS_K = 3
WORD = re.compile(r"[a-z][a-z0-9+-]{2,}")
STOP = {"the", "and", "for", "with", "that", "this", "from", "their", "are", "has", "have", "they", "you", "your"}


def profile(company, contact, lead_key, ev=None):
    ev = ev or {}
    comp = ev.get("compliance") or {}
    signals = sorted(k for k in ("compliance_hiring", "security_hiring", "enterprise_focus", "enterprise_sales_hiring",
                                 "jd_compliance") if (ev.get(k) or {}).get("value") is True)
    return {"stage": company.get("funding_stage"), "stage_rank": STAGE_RANK.get(company.get("funding_stage")),
            "size_min": (ev.get("company_size") or {}).get("min"),
            "industries": (ev.get("regulated_data") or {}).get("areas") or [],
            "frameworks": comp.get("frameworks") or [], "compliance": comp.get("value"),
            "signals": signals, "lead": (lead_key or "").split("#")[0] or None,
            "poc_tier": poc_tier((contact or {}).get("title")) or (contact or {}).get("tier")}


def keywords(company, prof, ev=None):
    text = " ".join(filter(None, [company.get("one_liner"), company.get("summary"), company.get("headline"),
                                  " ".join(prof["industries"]), " ".join(prof["frameworks"]),
                                  " ".join(prof["signals"]), prof.get("stage") or ""]))
    for d in ("compliance_hiring", "security_hiring", "enterprise_sales_hiring"):
        text += " " + " ".join(((ev or {}).get(d) or {}).get("roles") or [])
    name_words = set(WORD.findall((company.get("name") or "").lower()))
    return " ".join(w for w in WORD.findall(text.lower()) if w not in STOP and w not in name_words)


def _jac(a, b):
    a, b = set(a or []), set(b or [])
    if not a and not b:
        return None
    return len(a & b) / len(a | b) if a | b else 0


def metadata_score(p, q):
    parts, why = {}, []
    if p["stage_rank"] and q.get("stage_rank"):
        d = abs(p["stage_rank"] - q["stage_rank"])
        parts["stage"] = 1.0 if d == 0 else 0.5 if d == 1 else 0
        if d == 0:
            why.append(p["stage"])
    if p["size_min"] and q.get("size_min"):
        parts["size"] = max(0, 1 - abs(math.log10(p["size_min"]) - math.log10(q["size_min"])))
    j = _jac(p["industries"], q.get("industries"))
    if j is not None:
        parts["industry"] = j
        if j > 0:
            why.append(", ".join(sorted(set(p["industries"]) & set(q.get("industries") or []))))
    if p["lead"] and q.get("lead"):
        parts["lead"] = 1.0 if p["lead"] == q["lead"] else 0
        if p["lead"] == q["lead"]:
            why.append("same lead signal")
    j = _jac(p["signals"], q.get("signals"))
    if j is not None:
        parts["signals"] = j
    if p["poc_tier"] and q.get("poc_tier"):
        d = abs(p["poc_tier"] - q["poc_tier"])
        parts["poc"] = 1.0 if d == 0 else 0.5 if d == 1 else 0
    j = _jac(p["frameworks"], q.get("frameworks"))
    if j is not None:
        parts["frameworks"] = j
    total = sum(META_W[k] * parts.get(k, 0.25) for k in META_W)   # unknown counts 0.25
    return round(total, 3), " · ".join(w for w in why if w) or "loosely similar"


def bm25(query, docs, k1=1.5, b=0.75):
    toks = [d.split() for d in docs]
    n = len(toks) or 1
    avg = sum(len(t) for t in toks) / n or 1
    df = {}
    for t in toks:
        for w in set(t):
            df[w] = df.get(w, 0) + 1
    out = []
    for t in toks:
        tf = {}
        for w in t:
            tf[w] = tf.get(w, 0) + 1
        s = 0.0
        for w in set(query.split()):
            if w in tf:
                idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
                s += idf * tf[w] * (k1 + 1) / (tf[w] + k1 * (1 - b + b * len(t) / avg))
        out.append(s)
    return out


def situation(company, prof, segment, ev=None):
    """S3 p34 'embed the situation, not just the correction': who it went to and what the company is."""
    bits = [company.get("one_liner") or company.get("summary") or "", f"stage {prof.get('stage') or 'unknown'}",
            f"recipient {segment}", "industries " + ", ".join(prof["industries"]) if prof["industries"] else "",
            "signals " + ", ".join(prof["signals"]) if prof["signals"] else "",
            "frameworks " + ", ".join(prof["frameworks"]) if prof["frameworks"] else "",
            f"lead signal {prof['lead']}" if prof.get("lead") else ""]
    return ". ".join(b for b in bits if b)[:600]


TOP_K = 5                 # S3 p34: rerank to the top five
SCORE_FLOOR = 0.30        # meaning score (0..1) under which a record is not passed (S3 p34 'pass nothing')
HALF_LIFE_DAYS = 45       # recency weighting: a record loses half its weight every 45 days


def _age_days(ts):
    from datetime import datetime, timezone
    try:
        return max(0.0, (datetime.now(timezone.utc) - db.parse_ts(ts)).total_seconds() / 86400)
    except Exception:
        return 0.0


def retrieve(conn, company, contact, kind, lead_key, exclude_company=None):
    """S3 p34: filter by stage and segment, hybrid search (meaning + words) fused with RRF, recency weighting,
    score floor, top five before/after pairs with their context and the reviewer's why."""
    from . import disagreement, embed
    exclude_company = exclude_company or company["id"]
    ev = load_evidence(conn, company["id"])
    prof = profile(company, contact, lead_key, ev)
    segment = disagreement.segment_of(contact)
    q_kw = keywords(company, prof, ev)
    q_vec = embed.embed([situation(company, prof, segment, ev)])[0]
    # Only a yes is a success. "Replied" also covers a no, a wrong person and "please unsubscribe me".
    base = ("SELECT m.*, s.outcome, (EXISTS (SELECT 1 FROM reply r WHERE r.send_id=s.id AND r.classification="
            "'interested') AND NOT EXISTS (SELECT 1 FROM reply r WHERE r.company_id=s.company_id AND r.classification="
            "'opt_out')) AS got_yes FROM email_memory m JOIN send s ON s.id=m.send_id "
            "WHERE m.kind=? AND m.company_id<>? AND s.outcome NOT IN ('bounced')")
    stage = company.get("funding_stage")
    # Hard filter first (S3 p32: the meaning matcher confidently mixes up Series B and Series C).
    mem = db.rows(conn.execute(base + " AND m.stage IS ? AND m.segment=?", (kind, exclude_company, stage, segment)))
    scope = f"same stage ({stage or 'unknown'}) and recipient ({segment})"
    if not mem:
        mem = db.rows(conn.execute(base + " AND m.stage IS ?", (kind, exclude_company, stage)))
        scope = f"same stage ({stage or 'unknown'}); no past email to a {segment.lower()} yet"
    empty = {"examples_block": "", "corrections_block": "", "trace": [], "scope": scope}
    if not mem:
        empty["scope"] = f"nothing passed: no past email at {stage or 'an unknown stage'} yet"
        return empty
    current = embed.model_name()       # never compare vectors from two different embedders
    sem = [embed.cosine(q_vec, json.loads(m["embedding"])) if m.get("embedding") and m.get("embed_model") == current
           else 0.0 for m in mem]
    meta = [metadata_score(prof, json.loads(m["profile_json"])) for m in mem]
    kw = bm25(q_kw, [m["keywords"] for m in mem])
    rank_sem = sorted(range(len(mem)), key=lambda i: -sem[i])
    rank_kw = sorted((i for i in range(len(mem)) if kw[i] > 0), key=lambda i: -kw[i])
    fused = {}
    for ranking in (rank_sem, rank_kw):
        for r, i in enumerate(ranking):
            fused[i] = fused.get(i, 0) + 1 / (RRF_K + r + 1)
    for i in fused:
        fused[i] *= 0.5 ** (_age_days(mem[i]["created_at"]) / HALF_LIFE_DAYS)
        if mem[i]["got_yes"]:
            fused[i] *= 1.15
    keep = [i for i in fused if sem[i] >= SCORE_FLOOR]
    keep.sort(key=lambda i: -fused[i])
    top = keep[:TOP_K]
    if not top:
        empty["scope"] = scope + f"; nothing passed the score floor ({SCORE_FLOOR})"
        return empty
    examples = top[:FEW_SHOT_K]
    corrections = [i for i in top if mem[i]["score"] > 0]
    ex_block = ("\nEXAMPLES of emails the salesperson actually sent in SIMILAR situations "
                "(match this style, not these facts):\n")
    for i in examples:
        ex_block += f"[situation: {mem[i]['situation'][:200] or meta[i][1]}]\n{mem[i]['final_text'][:1200]}\n---\n"
    co_block = ""
    if corrections:
        co_block = ("\nCORRECTIONS: what the AI drafted, what the salesperson sent instead, and why "
                    "(these are evidence of their judgement, not rules; never copy facts from them):\n")
        for i in corrections:
            p = json.loads(mem[i].get("parts_json") or "{}")
            changed = [k for k in ("subject", "hook", "body", "cta") if p.get(k + "_changed")]
            why = mem[i].get("why") or "; ".join(json.loads(mem[i]["reasons_json"]) or []) or "(no reason given)"
            bef, aft = (p.get("before") or {}), (p.get("after") or {})
            co_block += (f"- situation: {mem[i]['situation'][:160]}\n  changed: {', '.join(changed) or 'wording'}"
                         f" · {round(mem[i]['score'])}% of the text\n  why: {why}\n")
            for k in changed[:2]:
                co_block += f"  {k} before: {(bef.get(k) or '')[:220]}\n  {k} after: {(aft.get(k) or '')[:220]}\n"
    trace = [{"send_id": mem[i]["send_id"], "company_id": mem[i]["company_id"], "why": meta[i][1],
              "meaning": round(sem[i], 3), "bm25": round(kw[i], 2), "rrf": round(fused[i], 4)} for i in top]
    return {"examples_block": ex_block, "corrections_block": co_block, "trace": trace, "scope": scope}
