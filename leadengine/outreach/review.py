"""Human review: edit, approve exactly-this-text, reject (+ immediate redraft). No bulk approve, no auto-approve."""
import hashlib
import json

from .. import db
from . import attempts, drafter, rich, senders

TAGS = {"too_generic": "Too generic", "too_long": "Too long", "too_pushy": "Too pushy",
        "wrong_angle": "Wrong angle", "factual_error": "Factual error", "wrong_person": "Wrong person"}


class StaleDraft(Exception):
    pass


def text_hash(subject, body):
    return hashlib.sha256(f"{subject}\n\n{body}".encode()).hexdigest()[:16]


def get(conn, draft_id):
    d = db.one(conn.execute("SELECT * FROM draft WHERE id=?", (draft_id,)))
    if not d:
        raise ValueError("no such draft")
    return d


def _guard(conn, d, expected_hash):
    if expected_hash and expected_hash != text_hash(d["subject"], d["body"]):
        raise StaleDraft("This draft changed since you opened it. Reload and review again.")
    if d["status"] in ("sent", "rejected"):
        raise ValueError(f"draft is {d['status']}")
    if attempts.open_for_draft(conn, d["id"]):       # its text must stay what may have been delivered
        raise ValueError("this email may already have gone out: press Send to check Gmail before changing it")


def save_edit(conn, draft_id, subject, body, expected_hash=None, actor="human", why=None, html=None):
    """why: the reviewer's one-line reason (S3 p34: a correction is before + after + why).
    html: the formatted email from the editor. Its words replace `body`, so what is checked is what gets sent."""
    d = get(conn, draft_id)
    _guard(conn, d, expected_hash)
    formatting = None
    if html is not None:
        html = rich.clean(html)
        body = rich.to_text(html)
        if not rich.is_plain(html):
            formatting = html
        elif body == rich.to_text(senders.as_html(d["body"])):     # only the spacing differs: not an edit
            body = d["body"]
    subject, body = subject.strip(), body.strip()
    if html is None and body == d["body"]:
        formatting = d["body_html"]      # same words keep their formatting; new words never go out in the old one
    if why is not None and why.strip() and why.strip() != (d["review_why"] or ""):
        conn.execute("UPDATE draft SET review_why=? WHERE id=?", (why.strip()[:300], draft_id))
        d = get(conn, draft_id)
    if (subject, body) == (d["subject"], d["body"]):
        if formatting != d["body_html"]:     # the words and their checks stand, but what was approved does not
            conn.execute("UPDATE draft SET body_html=?, status='edited', approved_at=NULL WHERE id=?", (formatting, draft_id))
            db.audit(conn, "draft_edited", actor, d["company_id"], draft_id, formatting_only=True)
        return get(conn, draft_id)
    if not subject or len(body) < 20:
        raise ValueError("subject and a body of 20+ characters are required")
    # Any text change voids approval (the DB trigger refuses approved -> approved with new text).
    conn.execute("UPDATE draft SET subject=?, body=?, body_html=?, status='edited', approved_at=NULL WHERE id=?",
                 (subject, body, formatting, draft_id))
    d = get(conn, draft_id)
    res = drafter.recheck(conn, d)
    conn.execute("UPDATE draft SET held_reason=?, claims_json=? WHERE id=?",
                 ("; ".join(res["problems"]) or None, json.dumps(res["claims"]), draft_id))
    db.audit(conn, "draft_edited", actor, d["company_id"], draft_id)
    return get(conn, draft_id)


def approve(conn, draft_id, subject, body, expected_hash=None, actor="human", why=None, html=None):
    """Saves what the reviewer sees first, then approves that exact text."""
    d = save_edit(conn, draft_id, subject, body, expected_hash, actor, why, html)
    if d["status"] not in ("pending", "edited"):
        raise ValueError(f"cannot approve a draft that is {d['status']}")
    conn.execute("UPDATE draft SET status='approved', approved_at=? WHERE id=?", (db.now(), draft_id))
    db.audit(conn, "draft_approved", actor, d["company_id"], draft_id, hash=text_hash(d["subject"], d["body"]))
    return get(conn, draft_id)


def reject(conn, draft_id, note="", tags=(), subject=None, body=None, expected_hash=None, actor="human"):
    d = get(conn, draft_id)
    _guard(conn, d, expected_hash)
    if subject is not None and body is not None and (subject.strip(), body.strip()) != (d["subject"], d["body"]):
        d = save_edit(conn, draft_id, subject, body, None, actor)
    tags = ",".join(t for t in tags if t in TAGS)
    conn.execute("UPDATE draft SET status='rejected', approved_at=NULL, reject_note=?, review_tags=? WHERE id=?",
                 (note.strip()[:500] or None, tags, draft_id))
    from ..learning import disagreement
    why = "; ".join(filter(None, [note.strip(), ", ".join(TAGS[t] for t in tags.split(",") if t)]))
    disagreement.record_outcome(conn, get(conn, draft_id), d["subject"], d["body"], rejected=True, why=why or None)
    db.audit(conn, "draft_rejected", actor, d["company_id"], draft_id, note=note, tags=tags)
    conn.commit()
    try:
        new_id = drafter.create_draft(conn, d["company_id"], d["kind"], actor=actor, redraft={
            "draft_id": draft_id, "note": note, "tags": tags, "text": f"Subject: {d['subject']}\n\n{d['body']}"})
    except Exception as e:
        db.audit(conn, "redraft_failed", "system", d["company_id"], draft_id, error=str(e)[:200])
        return None
    return new_id
