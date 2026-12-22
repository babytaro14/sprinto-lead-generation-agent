"""How much did the human disagree with the AI draft? 0 = sent as drafted, 100 = rewrote it. The loop drives it down."""
import difflib
import re
import statistics

from .. import config, llm

CATEGORIES = ["opener", "length", "subject", "sprinto_pitch", "claims", "personalization", "tone", "structure", "cta",
              "signoff", "other"]
JUDGE_PROMPT = """TASK: disagreement
A salesperson edited an AI-written cold email before sending it. Rate how much they DISAGREED with the AI draft,
in substance, from 0 (sent as drafted, or only typo fixes) to 100 (threw it away and wrote a different email).
Diff stats for reference: {stats}.

Categories you may use: {cats}.

AI DRAFT:
{before}

WHAT THEY SENT:
{after}

Return JSON {{"score": <0-100>, "categories": ["<category>", ...],
"reasons": ["<one short line per change, general enough to apply to other companies>", ...],
"summary": "<max 12 words, lowercase, semicolon-separated>"}}"""


def measure(before, after):
    bw, aw = before.split(), after.split()
    sm = difflib.SequenceMatcher(None, bw, aw, autojunk=False)
    added = removed = 0
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op in ("replace", "delete"):
            removed += i2 - i1
        if op in ("replace", "insert"):
            added += j2 - j1
    bl = [l.strip() for l in before.split("\n\n", 1)[-1].splitlines() if l.strip()]
    al = [l.strip() for l in after.split("\n\n", 1)[-1].splitlines() if l.strip()]
    lm = difflib.SequenceMatcher(None, bl, al, autojunk=False)
    l_add = l_rem = 0
    for op, i1, i2, j1, j2 in lm.get_opcodes():
        if op in ("replace", "delete"):
            l_rem += i2 - i1
        if op in ("replace", "insert"):
            l_add += j2 - j1
    subj = lambda t: t.split("\n", 1)[0]
    return {"words_added": added, "words_removed": removed, "lines_added": l_add, "lines_removed": l_rem,
            "word_ratio": round(1 - sm.ratio(), 4), "line_ratio": round(1 - lm.ratio(), 4),
            "subject_changed": int(subj(before).strip() != subj(after).strip())}


def structural(m):
    return round(100 * (0.45 * m["word_ratio"] + 0.20 * m["line_ratio"] + 0.05 * m["subject_changed"]) / 0.70, 1)


def severity(score):
    return "none" if score < 5 else "low" if score < 20 else "medium" if score < 45 else "high"


def rule_judge(before, after, m):
    cats, reasons = [], []
    b_body, a_body = before.split("\n\n", 1)[-1], after.split("\n\n", 1)[-1]
    b_first = next((l for l in b_body.splitlines()[1:] if l.strip()), "")
    if b_first and b_first not in a_body and re.search(r"hope|congrat|great|love|impressed|noticed", b_first, re.I):
        cats.append("opener"); reasons.append("removed small-talk opener; start with the reason for writing")
    lb, la = len(b_body.split()), len(a_body.split())
    if lb and la < lb * 0.85:
        cats.append("length"); reasons.append("shorter")
    elif lb and la > lb * 1.15:
        cats.append("length"); reasons.append("longer, added detail")
    if m["subject_changed"]:
        cats.append("subject")
        reasons.append("rewrote subject" + (" (shorter)" if len(after.split("\n", 1)[0]) < len(before.split("\n", 1)[0])
                                            else ""))
    if "sprinto" in b_body.lower() and b_body.lower().count("sprinto") > a_body.lower().count("sprinto"):
        cats.append("sprinto_pitch"); reasons.append("cut the generic product pitch")
    if b_body.count("?") > 1 and a_body.count("?") <= 1:
        cats.append("cta"); reasons.append("one ask only")
    bs, as_ = b_body.strip().splitlines()[-1:], a_body.strip().splitlines()[-1:]
    if bs != as_:
        cats.append("signoff"); reasons.append("changed sign-off")
    if m["line_ratio"] > 0.3 and not cats:
        cats.append("structure"); reasons.append("restructured paragraphs")
    return cats, reasons, "; ".join(reasons)[:80]


def score_edit(before, after):
    m = measure(before, after)
    s = structural(m)
    if before.strip() == after.strip():
        return {**m, "structural": 0.0, "llm_score": None, "score": 0.0, "severity": "none", "categories": [],
                "reasons": [], "summary": "sent as drafted", "judge": "rules"}
    llm_score, cats, reasons, summary, judge = None, None, None, None, "rules"
    if config.env("DISAGREE_LLM", "on") != "off":
        stats = (f"{m['words_added']} words added, {m['words_removed']} removed, {m['lines_added']} lines added, "
                 f"{m['lines_removed']} removed" + (", subject changed" if m["subject_changed"] else ""))
        data = llm.ask_json(JUDGE_PROMPT.format(stats=stats, cats=", ".join(CATEGORIES), before=before[:3000],
                                                after=after[:3000]), retries=1)
        if data and isinstance(data.get("score"), (int, float)):
            llm_score = max(0.0, min(100.0, float(data["score"])))
            cats = [c for c in data.get("categories") or [] if c in CATEGORIES]
            reasons = [str(r)[:140] for r in (data.get("reasons") or [])][:6]
            summary = str(data.get("summary") or "")[:100]
            judge = "llm"
    if llm_score is None:
        cats, reasons, summary = rule_judge(before, after, m)
        final = s
    else:
        final = round(s * 0.70 + llm_score * 0.30, 1)
    return {**m, "structural": s, "llm_score": llm_score, "score": final, "severity": severity(final),
            "categories": cats, "reasons": reasons, "summary": summary, "judge": judge}


def trend(scores):
    if len(scores) < 6:
        return {"direction": "not enough data", "rolling": scores}
    k = len(scores) // 3
    first, last = statistics.mean(scores[:k]), statistics.mean(scores[-k:])
    rolling = [round(statistics.mean(scores[max(0, i - 4):i + 1]), 1) for i in range(len(scores))]
    d = "falling" if last < first - 2 else "rising" if last > first + 2 else "flat"
    return {"direction": d, "first": round(first, 1), "last": round(last, 1), "rolling": rolling}


# ---- the deck's disagreement score (S3 p36–p42) ------------------------------------------------------
# One number per output: approved untouched = 0, edited = the share of text changed, rejected = 100.
# Reported per segment (contact role) per week, only once a cell has MIN_N outputs; flagged above TRIPWIRE.
from datetime import datetime, timezone  # noqa: E402

from .. import db  # noqa: E402
from . import parts  # noqa: E402

SEGMENTS = {1: "Security / compliance head", 2: "IT / infrastructure head", 3: "CTO / VP Engineering",
            4: "Founder / CEO"}


def segment_of(contact):
    from ..rubric import poc_tier
    t = (contact or {}).get("tier") or poc_tier((contact or {}).get("title"))
    return SEGMENTS.get(t, "Other")


def deck_score(ai_text, final_text, rejected=False):
    if rejected:
        return 100.0, "rejected"
    share = parts.share_changed(ai_text, final_text)
    if share == 0:
        return 0.0, "untouched"
    return round(100 * share, 1), "edited"


def iso_week(ts=None):
    d = db.parse_ts(ts) if ts else datetime.now(timezone.utc)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def record_outcome(conn, draft, final_subject, final_body, rejected=False, why=None):
    """Called when a draft is sent (untouched / edited) or rejected. One row per draft."""
    if conn.execute("SELECT 1 FROM review_outcome WHERE draft_id=?", (draft["id"],)).fetchone():
        return None
    contact = db.one(conn.execute("SELECT * FROM contact WHERE id=?", (draft["contact_id"],)))
    company = db.get_company(conn, draft["company_id"])
    ai = f"Subject: {draft['ai_subject']}\n\n{draft['ai_body']}"
    final = f"Subject: {final_subject}\n\n{final_body}"
    score, outcome = deck_score(ai, final, rejected)
    cmp = parts.compare(ai, final)
    conn.execute("INSERT INTO review_outcome(draft_id, company_id, kind, stage, segment, outcome, score, hook_changed,"
                 " body_changed, cta_changed, subject_changed, why, week) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (draft["id"], draft["company_id"], draft["kind"], company["funding_stage"], segment_of(contact), outcome,
                  score, cmp["hook_changed"], cmp["body_changed"], cmp["cta_changed"], cmp["subject_changed"],
                  (why or "").strip()[:300] or None, iso_week()))
    return score, outcome


def weekly(conn, min_n=None, tripwire=None):
    """Per segment per week: the average score and the three rates (S3 p37). Cells under min_n are not scored."""
    from .. import config
    min_n = min_n or config.env_int("DISAGREE_MIN_N", 5)
    tripwire = tripwire or config.env_int("DISAGREE_TRIPWIRE", 40)
    rows = db.rows(conn.execute("SELECT segment, week, outcome, score, hook_changed, body_changed, cta_changed "
                                "FROM review_outcome ORDER BY week, segment"))
    cells = {}
    for r in rows:
        cells.setdefault((r["segment"], r["week"]), []).append(r)
    out = []
    for (seg, week), rs in sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        n = len(rs)
        edited = [r for r in rs if r["outcome"] == "edited"]
        cell = {"segment": seg, "week": week, "n": n, "enough": n >= min_n,
                "edit_rate": round(100 * len(edited) / n), "reject_rate": round(100 * sum(r["outcome"] == "rejected" for r in rs) / n),
                "magnitude": round(statistics.mean(r["score"] for r in edited), 1) if edited else 0.0,
                "parts": {p: sum(r[p + "_changed"] for r in edited) for p in ("hook", "body", "cta")}}
        cell["score"] = round(statistics.mean(r["score"] for r in rs), 1) if n >= min_n else None
        cell["tripwire"] = cell["score"] is not None and cell["score"] > tripwire
        out.append(cell)
    return {"cells": out, "min_n": min_n, "tripwire": tripwire, "total": len(rows)}
