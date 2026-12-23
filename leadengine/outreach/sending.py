"""send_draft(): guardrails -> compose (footer, opt-out, redirect banner) -> provider -> record -> learn.
An earlier attempt with no clear result is settled against Gmail's Sent mail first (attempts.py)."""
import threading

from .. import config, db
from . import answers, attempts, guardrails, rich, senders


def compose(draft, contact, company):
    """Delivery is ALWAYS to REDIRECT_TO in this build (decision D4); the banner names the intended recipient."""
    sender_name, title = config.env("SENDER_NAME"), config.env("SENDER_TITLE")
    opt_out = config.env("OPT_OUT_LINE", "If this isn't relevant, reply \"no\" and I won't write again.")
    body = draft["body"].rstrip() + f"\n\n--\n{sender_name}\n{title}\n\n{opt_out}\n"
    redirect = config.env("REDIRECT_TO")
    subject = draft["subject"]
    if redirect:
        banner = (f"[DEMO REDIRECT] Written for {contact.get('name') or 'the contact'} "
                  f"({contact.get('title') or 'no title'}) <{contact['email']}> at {company['name'] or company['website']}."
                  " Delivered to this inbox instead. Reply to this thread to simulate the prospect's reply.\n\n")
        subject, body = senders.envelope(subject, body, contact, company, banner)
    return subject, body, redirect


def formatted(draft, text):
    """The HTML part of a formatted draft, with the same words as the plain `text` from compose(): what is around the
    draft there, its formatting, the rest. None sends the usual HTML, which is also the answer if the two disagree."""
    words = draft["body"].rstrip()
    markup = rich.clean(draft.get("body_html") or "")        # the stored value is never trusted
    before, found, after = text.rpartition(words)
    if not markup or not found or rich.to_text(markup) != words.strip():
        return None
    around = [senders.as_html(part) if part.strip() else "" for part in (before, after)]
    return f"{around[0]}<div>{markup}</div>{around[1]}"


def send_draft(conn, draft_id, override_facts=False, actor="human", learn_async=True):
    draft = db.one(conn.execute("SELECT * FROM draft WHERE id=?", (draft_id,)))
    if not draft:
        raise ValueError("no such draft")
    sender = senders.get_sender(conn)
    earlier = attempts.open_for_draft(conn, draft_id) if draft["status"] == "approved" else None
    if earlier:
        state, got = attempts.settle(conn, sender, earlier)
        if state == "wait":
            return {"ok": False, "blocks": [got], "warnings": []}
        if state == "sent":              # it did go out: record it, do not send it again
            return _record(conn, draft, earlier, got, actor, [], override_facts, learn_async, recovered=True)
    gate = guardrails.check_send(conn, draft, sender, override_facts)
    if not gate["ok"]:
        db.audit(conn, "send_blocked", actor, draft["company_id"], draft_id, blocks=gate["blocks"])
        return {"ok": False, **gate}
    contact = db.one(conn.execute("SELECT * FROM contact WHERE id=?", (draft["contact_id"],)))
    company = db.get_company(conn, draft["company_id"])
    subject, body, redirect = compose(draft, contact, company)
    deliver_to = redirect if sender.real else contact["email"]
    if sender.real and not redirect:      # belt and braces: never email a prospect from this build
        return {"ok": False, "blocks": ["REDIRECT_TO is not set"], "warnings": []}
    msg = senders.build_message(None, deliver_to, subject, body, reply_to=redirect or None,
                                body_html=formatted(draft, body))
    # Thread follow-ups onto the original email.
    if draft["kind"] != "outreach":
        prev = conn.execute("SELECT thread_id, subject FROM send WHERE company_id=? AND kind='outreach'",
                            (draft["company_id"],)).fetchone()
    else:
        prev = None
    thread = prev["thread_id"] if prev else None
    delivered = deliver_to if sender.real else None
    try:
        res = attempts.deliver(conn, sender, msg, company_id=draft["company_id"], draft_id=draft_id, thread_id=thread,
                               subject=draft["subject"], body=draft["body"], intended_to=contact["email"],
                               delivered_to=delivered)
    except senders.SendUnknown as e:
        db.audit(conn, "send_unconfirmed", actor, draft["company_id"], draft_id, error=str(e))
        return {"ok": False, "warnings": gate["warnings"], "blocks": [
            f"No clear answer from Gmail ({e}). The email may have gone out, so it was not resent. "
            "Send again in 2 minutes: Sent mail is checked first"]}
    except senders.SendError as e:
        db.audit(conn, "send_failed", actor, draft["company_id"], draft_id, error=str(e))
        return {"ok": False, "blocks": [f"Provider error: {e}"], "warnings": gate["warnings"]}
    return _record(conn, draft, attempts.open_for_draft(conn, draft_id), res, actor, gate["warnings"], override_facts,
                   learn_async)


def _record(conn, draft, attempt, res, actor, warnings, override_facts=False, learn_async=True, recovered=False):
    """The email is out: write the send row, close the draft, move the company on, learn from it."""
    draft_id, real, at = draft["id"], bool(attempt["real"]), attempt["created_at"]
    company = db.get_company(conn, draft["company_id"])
    final_text = f"Subject: {draft['subject']}\n\n{draft['body']}"
    conn.execute("INSERT INTO send(draft_id, company_id, contact_id, kind, provider, real, message_id, thread_id,"
                 " intended_to, delivered_to, subject, final_text, sent_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (draft_id, draft["company_id"], draft["contact_id"], draft["kind"], attempt["provider"], int(real),
                  res.get("message_id"), res.get("thread_id") or attempt["thread_id"], attempt["intended_to"],
                  attempt["delivered_to"], draft["subject"], final_text, at))
    send_id = conn.execute("SELECT id FROM send WHERE draft_id=?", (draft_id,)).fetchone()["id"]
    conn.execute("UPDATE draft SET status='sent', sent_at=? WHERE id=?", (at, draft_id))
    if actor != "agent":                 # nobody reviewed an automatic answer: it says nothing about your edits
        from ..learning import disagreement
        disagreement.record_outcome(conn, draft, draft["subject"], draft["body"], why=draft["review_why"])
    if draft["kind"] == "outreach" and company["status"] in ("qualified", "flagged"):
        db.set_company_status(conn, company["id"], "contacted", flags=db.company_flags(company))
    if draft["kind"] == "answer":
        answers.sent(conn, draft, "agent" if actor == "agent" else "human")
    db.audit(conn, "sent", actor, draft["company_id"], draft_id, provider=attempt["provider"], real=real,
             intended_to=attempt["intended_to"], delivered_to=attempt["delivered_to"],
             warnings=warnings, override_facts=override_facts, recovered=recovered)
    conn.commit()
    from ..learning import memory
    if actor == "agent":
        pass
    elif learn_async and not config.DEMO:
        path = conn.execute("PRAGMA database_list").fetchone()["file"]
        threading.Thread(target=_learn, args=(path, send_id), daemon=True).start()
    else:
        memory.capture(conn, send_id)
    return {"ok": True, "send_id": send_id, "provider": attempt["provider"], "real": real,
            "delivered_to": attempt["delivered_to"], "warnings": warnings, "recovered": recovered}


def settle_open(conn, sender):
    """Before replies are read: find out what happened to every unclear send. Never sends anything itself."""
    for a in db.rows(conn.execute(
            "SELECT a.* FROM send_attempt a LEFT JOIN draft d ON d.id=a.draft_id WHERE a.real=1 AND "
            "(a.status IN ('sending','unknown') OR (a.status='sent' AND d.status='approved'))")):
        state, got = attempts.settle(conn, sender, a)
        if state != "sent":
            continue
        if a["draft_id"]:
            draft = db.one(conn.execute("SELECT * FROM draft WHERE id=?", (a["draft_id"],)))
            if draft["status"] == "approved":
                _record(conn, draft, a, got, "system", [], recovered=True)
        elif a["booking_id"]:
            from ..booking import mail
            mail.record(conn, a, got)
            conn.commit()


def _learn(path, send_id):
    from ..learning import memory
    try:
        with db.connect(path) as c:
            memory.capture(c, send_id)
    except Exception as e:      # learning never breaks sending
        try:
            with db.connect(path) as c:
                db.audit(c, "learning_failed", "system", detail=str(e)[:300])
        except Exception:
            pass
