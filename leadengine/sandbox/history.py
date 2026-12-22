"""Made-up review history, so the Learning page has something to show in a demo. Only ever in a sandbox database.

The reviews are SCRIPTED to need fewer edits each week. They show how the page works, not that the engine learned anything.
Everything still goes through the real code: draft, edit, approve, dry-run send, score, remember."""
from datetime import datetime, timedelta, timezone

from .. import config, db
from ..learning import disagreement
from ..outreach import review, sending

ROLES = [("Head of Compliance", 1), ("CTO", 3)]
WEEKS, PER_WEEK = 5, 5
OPENER = "Hope you're doing great! "
SIGNAL = "I saw {co} is hiring a GRC manager."
QUESTION = "Who collects the audit evidence today?"
PITCH = "Sprinto connects to the tools you already use and collects audit evidence automatically."
EXTRA = "Many companies at your stage find compliance hard, and we would love to show you all of our features on a call."
CTA = "Would you be open to a 15-minute walkthrough next week?"
BY_HAND = "Your team could spend less time gathering proof before the audit."


def _mail(name, *paras):
    return f"Hi {name},\n\n" + "\n\n".join(paras) + f"\n\n{CTA}\n\nBest,\nDemo Sender"


def _pair(week, n, name, co):
    """(AI draft, what the reviewer sent, why). Week 0 needs the most work; by the last week most go out untouched."""
    signal = SIGNAL.format(co=co)
    final = _mail(name, f"{signal} {QUESTION}", f"{BY_HAND} {PITCH}")
    if week == 0:
        return _mail(name, OPENER + signal, PITCH, EXTRA), final, "No small talk, ask about their work, cut the pitch"
    if week == 1:
        return _mail(name, OPENER + signal, f"{BY_HAND} {PITCH}", *([EXTRA] if n % 2 else [])), final, "No small talk; one question"
    if week == 2:
        return _mail(name, signal, f"{BY_HAND} {PITCH}"), final, "Ask one question"
    if (week == 3 and n % 2) or (week == 4 and n == 0):
        return _mail(name, f"{signal} {QUESTION}", PITCH), final, "Outcome first"
    return final, final, None


def build(path, log=print):
    with db.connect(path) as conn:
        if not config.DEMO or db.dataset(conn) != "demo":
            raise SystemExit("Made-up history is only for the sandbox: this database was not touched.")
        if db.get_setting(conn, "simulated_history"):
            return 0
        total, now = 0, datetime.now(timezone.utc)
        for week in range(WEEKS):
            for title, tier in ROLES:
                for n in range(PER_WEEK):
                    total += 1
                    co, first = f"Sample Company {total}", f"Person{total}"
                    at = now - timedelta(weeks=WEEKS - week, minutes=-total)
                    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
                    site = f"sample-{total}.example"
                    cid, _ = db.add_company(conn, site, co, "simulated", f"https://{site}/", f"{co} raises a Series A", "Series A", "$10M")
                    db.add_evidence(conn, cid, "compliance_hiring", "True", f"https://{site}/careers", "GRC manager", positive=True)
                    db.update_company(conn, cid, summary="Made up for the Learning page", score=70, tier="Qualify")
                    db.set_company_status(conn, cid, "qualified")
                    kid = conn.execute("INSERT INTO contact(company_id, name, title, tier, email, email_source, email_status, is_primary)"
                                       " VALUES (?,?,?,?,?,'simulated','valid',1)", (cid, f"{first} Sample", title, tier, f"{first.lower()}@{site}")).lastrowid
                    ai, final, why = _pair(week if tier == 1 else max(0, week - 1), n, first, co)   # the CTO group lags a week
                    subject = "Who collects the audit evidence?"
                    did = conn.execute("INSERT INTO draft(company_id, contact_id, kind, subject, body, ai_subject, ai_body, created_at)"
                                       " VALUES (?,?,'outreach',?,?,?,?,?)", (cid, kid, subject, ai, subject, ai, stamp)).lastrowid
                    review.approve(conn, did, subject, final, why=why)
                    res = sending.send_draft(conn, did, override_facts=True, learn_async=False)
                    if not res["ok"] or res["real"]:
                        raise RuntimeError(f"history: {res}")
                    conn.execute("UPDATE send SET sent_at=? WHERE draft_id=?", (stamp, did))
                    # 'cold' = finished, so no follow-ups are drafted for them.
                    conn.execute("UPDATE company SET created_at=?, status='cold' WHERE id=?", (stamp, cid))
                    conn.execute("UPDATE email_memory SET created_at=? WHERE send_id=?", (stamp, res["send_id"]))
                    conn.execute("UPDATE review_outcome SET created_at=?, week=? WHERE draft_id=?", (stamp, disagreement.iso_week(stamp), did))
                    for table, col in (("audit_log", "at"), ("evidence", "created_at"), ("contact", "created_at")):
                        conn.execute(f"UPDATE {table} SET {col}=? WHERE company_id=?", (stamp, cid))
        db.set_setting(conn, "simulated_history", total)
    log(f"demo: {total} made-up reviews added (scripted, not real learning)")
    return total
