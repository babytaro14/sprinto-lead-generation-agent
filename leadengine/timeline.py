"""Everything that happened with one company, in order, read from the records other parts already keep."""
import json

from . import db
from .booking import calendar as cal
from .outreach.replies import strip_quoted

KIND = {"outreach": "First email", "follow_up_1": "Follow-up 1", "follow_up_2": "Follow-up 2", "case_study": "Reply to a no",
        "answer": "Answer"}
AUDIT = {"draft_edited": "You edited the {k}", "draft_approved": "You approved the {k}", "send_blocked": "Sending the {k} was blocked",
         "send_failed": "Sending the {k} failed", "send_unconfirmed": "No clear answer when sending the {k}",
         "lead_promoted": "You passed the lead to outreach", "booked_call_handled": "You dealt with their message"}
LABEL = {"interested": "They want a call", "not_interested": "They said no", "unclear": "They replied", "out_of_office": "Out of office",
         "opt_out": "They opted out: no more emails", "bounce": "The email bounced", "wrong_person": "They pointed to someone else",
         "question": "They asked a question", "booked_call": "They wrote about the booked call"}


def build(conn, cid):
    """[{at, who, title, text}], oldest first. who: engine | you | them."""
    co, out = db.get_company(conn, cid), []

    def add(at, who, title, text=""):
        if at:
            out.append({"at": at, "who": who, "title": title, "text": " ".join(str(text or "").split())[:300]})

    def each(sql):
        return db.rows(conn.execute(sql, (cid,)))
    add(co["created_at"], "engine", "Company found", co["headline"] or co["source"])
    ev = db.one(conn.execute("SELECT MIN(created_at) AS at, SUM(positive) AS n FROM evidence WHERE company_id=?", (cid,)))
    add(ev["at"], "engine", "Website researched", f"{ev['n'] or 0} signals found with a source; score {co['score']}/100")
    for k in each("SELECT * FROM contact WHERE company_id=? AND is_primary=1"):
        add(k["created_at"], "engine", "Contact found", ", ".join(filter(None, [k["name"], k["title"]])))
    names = {d["id"]: KIND.get(d["kind"], d["kind"]) for d in each("SELECT id, kind FROM draft WHERE company_id=?")}
    for d in each("SELECT * FROM draft WHERE company_id=? ORDER BY id"):
        add(d["created_at"], "engine", f"{names[d['id']]} drafted", d["ai_subject"])
    for a in each("SELECT * FROM audit_log WHERE company_id=? ORDER BY id"):
        if a["action"] in AUDIT:
            detail = json.loads(a["detail_json"] or "{}")
            add(a["at"], "you" if a["actor"] == "human" else "engine",
                AUDIT[a["action"]].format(k=names.get(a["draft_id"], "email").lower()),
                "; ".join(detail.get("blocks") or []) or detail.get("error"))
    for s in each("SELECT * FROM send WHERE company_id=? ORDER BY id"):
        add(s["sent_at"], "engine", f"{KIND.get(s['kind'], s['kind'])} sent" + ("" if s["real"] else " (dry run)"), s["subject"])
    offers = each("SELECT m.* FROM booking_message m JOIN booking b ON b.id=m.booking_id WHERE b.company_id=? ORDER BY m.id")
    for r in each("SELECT * FROM reply WHERE company_id=? ORDER BY id"):
        label = LABEL.get(r["detail"]) or LABEL[r["classification"]]
        if r["classification"] == "not_interested" and offers and r["received_at"] >= offers[0]["at"]:
            label = "They replied"           # a no to the times, not to the call
        add(r["received_at"], "them", label, strip_quoted(r["body"]))
    for m in offers:
        add(m["at"], "engine", "Times offered", ", ".join(x[2:] for x in m["body"].splitlines() if x.startswith("- ")))
    changes = each("SELECT c.* FROM booking_change c JOIN booking b ON b.id=c.booking_id WHERE b.company_id=? ORDER BY c.id")
    for c in changes:
        add(c["at"], "engine", {"moved": "Call moved", "offered": "New times offered", "cancelled": "Call cancelled",
                                "none": "Nothing to change", "person": "Handed to you"}[c["decision"]], c["summary"])
    moved = {c["new_start"] for c in changes if c["decision"] == "moved"}
    for e in each("SELECT e.* FROM booking_event e JOIN booking b ON b.id=e.booking_id WHERE b.company_id=? ORDER BY e.id"):
        res = json.loads(e["result_json"] or "{}")
        if e["step"] == "book_meeting" and res.get("booked") and not (res.get("moved") and res["start"] in moved):
            add(e["at"], "engine", "Call moved" if res.get("moved") else "Call booked", cal.fmt(res["start"]))
        elif e["step"] in ("escalated", "aborted"):
            add(e["at"], "engine", "Booking handed to you", res.get("why"))
    for z in each("SELECT * FROM crm_sync WHERE company_id=? AND synced_at IS NOT NULL"):
        add(z["synced_at"], "engine", "Copied to Zoho CRM")
    # Same second: keep the order things happen in, a message before what the engine did about it.
    return sorted(out, key=lambda x: x["at"])
