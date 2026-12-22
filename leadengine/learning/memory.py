"""After each send: score the disagreement, store the profile + texts as retrievable memory, propose style rules."""
import json

from .. import db
from ..contacts import primary_contact
from ..research import load_evidence
from . import disagreement, embed, parts, retrieval, rules


def capture(conn, send_id):
    s = db.one(conn.execute("SELECT * FROM send WHERE id=?", (send_id,)))
    if not s or conn.execute("SELECT 1 FROM email_memory WHERE send_id=?", (send_id,)).fetchone():
        return None
    d = db.one(conn.execute("SELECT * FROM draft WHERE id=?", (s["draft_id"],)))
    company = db.get_company(conn, s["company_id"])
    contact = db.one(conn.execute("SELECT * FROM contact WHERE id=?", (s["contact_id"],))) or primary_contact(conn, company["id"])
    ai_text = f"Subject: {d['ai_subject']}\n\n{d['ai_body']}"
    final_text = s["final_text"]
    # A draft that replaced a rejected one: measure against the FIRST AI draft, and carry the reviewer's tags.
    tags, first = set(filter(None, (d["review_tags"] or "").split(","))), d
    seen = set()
    while first["replaces_id"] and first["replaces_id"] not in seen:
        seen.add(first["replaces_id"])
        prev = db.one(conn.execute("SELECT * FROM draft WHERE id=?", (first["replaces_id"],)))
        if not prev:
            break
        tags |= set(filter(None, (prev["review_tags"] or "").split(",")))
        first = prev
    if first is not d:
        ai_text = f"Subject: {first['ai_subject']}\n\n{first['ai_body']}"
    sc = disagreement.score_edit(ai_text, final_text)        # categories + reasons (what kind of change)
    sc["score"] = disagreement.deck_score(ai_text, final_text)[0]   # the number: share of text changed (S3 p39)
    sc["severity"] = disagreement.severity(sc["score"])
    ev = load_evidence(conn, company["id"])
    lead = None
    for c in json.loads(d["claims_json"] or "[]"):
        if c.get("ok") and c.get("kind") == "prospect":
            lead = c["evidence_id"]
            break
    prof = retrieval.profile(company, contact, lead, ev)
    segment = disagreement.segment_of(contact)
    situation = retrieval.situation(company, prof, segment, ev)
    vec = embed.embed([situation])[0]
    why = "; ".join(filter(None, [d["review_why"], first["review_why"] if first is not d else None,
                                  first["reject_note"] if first is not d else None]))
    cmp = parts.compare(ai_text, final_text)
    conn.execute(
        "INSERT INTO email_memory(send_id, company_id, kind, profile_json, keywords, ai_text, final_text, words_added,"
        " words_removed, lines_added, lines_removed, word_ratio, line_ratio, subject_changed, structural, llm_score,"
        " score, severity, categories_json, reasons_json, tags, retrieved_json) VALUES"
        " (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (send_id, company["id"], s["kind"], json.dumps(prof), retrieval.keywords(company, prof, ev), ai_text, final_text,
         sc["words_added"], sc["words_removed"], sc["lines_added"], sc["lines_removed"], sc["word_ratio"],
         sc["line_ratio"], sc["subject_changed"], sc["structural"], sc["llm_score"], sc["score"], sc["severity"],
         json.dumps(sc["categories"]), json.dumps(sc["reasons"] or ([sc["summary"]] if sc["summary"] else [])),
         ",".join(sorted(tags)), d["examples_json"]))
    conn.execute("UPDATE email_memory SET stage=?, segment=?, situation=?, embedding=?, embed_model=?, why=?, parts_json=?"
                 " WHERE send_id=?", (company["funding_stage"], segment, situation, json.dumps(vec), embed.model_name(),
                                      why or None, json.dumps(cmp), send_id))
    db.audit(conn, "learned", "system", company["id"], d["id"], score=sc["score"], judge=sc["judge"],
             summary=sc["summary"])
    conn.commit()
    if sc["score"] >= 5:
        rules.propose(conn)
    return sc
