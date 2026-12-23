"""Everything the live page (/live) shows, in one read-only call (S5 p32 and p35). The page asks for it every 2 seconds."""
import json
import statistics

from . import access, config, contacts, db, rubric, scan
from .booking import calendar as cal
from .outreach import attempts, auto, replies, review, rich, second, senders


def state(conn, operator=True):
    names = {r["id"]: r["name"] or r["website"] for r in conn.execute("SELECT id, name, website FROM company")}
    fit = companies(conn)
    if not operator:
        for c in fit:
            c["email"] = access.hide_email(c["email"])
    box = senders.get_sender(conn)
    chats = conversations(conn)
    took = [r[0] for r in conn.execute("SELECT answered_s FROM reply WHERE answered_s IS NOT NULL")]
    q = lambda sql: conn.execute(sql).fetchone()[0]                        # noqa: E731
    meets = meetings(conn)
    drafts = db.rows(conn.execute(
        "SELECT d.id, d.kind, d.subject, d.body, d.body_html, d.status, d.held_reason, c.id AS company_id, c.name, k.name AS person, k.title FROM draft d "
        "JOIN company c ON c.id=d.company_id JOIN contact k ON k.id=d.contact_id WHERE d.status IN ('pending','edited',"
        "'approved') ORDER BY d.kind<>'outreach', c.score DESC, d.id"))
    for d in drafts:                                                       # cleaned again: the page shows it as HTML
        d["html"] = rich.clean(d.pop("body_html") or "") or None
        d["hash"] = review.text_hash(d["subject"], d["body"])                # an old tab cannot approve or replace newer words
    return with_practice({
        "auto": auto.enabled(), "dataset": db.dataset(conn), "to": config.env("REDIRECT_TO"),
        "sender": config.env("SENDER_NAME"), "from": box.mailbox() if hasattr(box, "mailbox") else None,
        "operator": operator, "scan": {k: scan.state[k] for k in ("running", "step", "done", "error")}, "paused": attempts.paused(conn), "second_model": second.model(), "readings": readings(conn, names), "wanted": config.env_int("MIN_FIT", 3), "fit": fit, "check": replies.poll_state,
        "drafts": drafts,
        "counters": {"sent": q("SELECT (SELECT COUNT(*) FROM send)+(SELECT COUNT(*) FROM booking_message)"),
                     "first": q("SELECT COUNT(*) FROM send WHERE kind='outreach'"),
                     "replies": q("SELECT COUNT(*) FROM reply WHERE classification<>'bounce'"),
                     "meetings": sum(1 for m in meets if m["time"]),
                     "seconds": round(statistics.mean(took), 1) if took else None, "answered": len(took)},
        "conversations": chats, "reading": next((m["reading"] | {"company": c["name"], "at": m["at"]}
                                                 for c in chats[:1] for m in reversed(c["messages"]) if m["who"] == "them"), None),
        "log": log(conn, names), "meetings": meets,
        "scores": db.rows(conn.execute("SELECT o.score, o.outcome, o.why, c.name FROM review_outcome o JOIN company c ON "
                                       "c.id=o.company_id ORDER BY o.id DESC LIMIT 30"))[::-1]})


PRACTICE = config.ROOT / "leadengine" / "practice.json"


def with_practice(s):
    """The public page also shows practice conversations: invented prospects, answered by the same agent and models with
    simulated mail. They live in a file, never in the database, so the agent cannot act on them; each is marked."""
    if not config.LOCKED or not PRACTICE.exists():
        return s
    p = json.loads(PRACTICE.read_text())
    mark = lambda rows: [r | ({"id": -r["id"]} if "id" in r else {}) | {"practice": True} for r in rows]    # noqa: E731
    s["practice"] = p["counters"]
    s["conversations"] += mark(p["conversations"])
    s["meetings"] += mark(p["meetings"])
    s["readings"] = mark(p["readings"]) + s["readings"]
    s["log"] += mark(p["log"])
    return s


def readings(conn, names):
    """One point per reply for the disagreement chart: the agent's label against the second reader's."""
    out = []
    for r in conn.execute("SELECT company_id, body, reading_json, second_json FROM reply WHERE reading_json IS NOT NULL AND "
                          "classification NOT IN ('bounce','out_of_office') ORDER BY id"):
        s = json.loads(r["second_json"]) if r["second_json"] else None
        out.append({"id": r["company_id"], "company": names.get(r["company_id"]), "text": replies.strip_quoted(r["body"]), "agent": json.loads(r["reading_json"])["label"],
                    "second": s and s["label"], "why": s and s["why"], "score": s and s["score"]})
    return out[-30:]


TELLING = {"compliance_hiring": 0, "jd_compliance": 1, "security_hiring": 2}


def _telling(e):
    """What says most about compliance first, then a quote that starts like a sentence, not in the middle of one."""
    q = e["quote"] or ""
    return not q, TELLING.get(e["dim"], 9), not q[:1].isupper()


def points(c):
    """The rubric for the company panel: points per signal, and in plain words what earned them."""
    bd = json.loads(c["breakdown_json"] or "{}")
    says = rubric.PHRASES | {"funding_stage": c["funding_stage"], "open_roles": "open roles on the job board", "company_size": "10 to 1,000 people",
                             "compliance": "no certification shown", "regulated_data": next((w for w in json.loads(c["reasons_json"] or "[]") if w.startswith("handles ")), "handles sensitive data")}
    out = []
    for key, label, most, _ in rubric.RUBRIC:
        b = bd.get(key)
        if b:
            got = [(says.get(p["dim"]) or p["dim"].replace("_", " "), p["points"]) for p in b["parts"] if p["points"]]
            if key == "certification_gap" and b["points"] in (5, 15):
                got = [("certification only in hosting or partner wording" if b["points"] == 5 else "working toward a certification", b["points"])]
            out.append({"label": label, "points": b["points"], "max": most, "why": got, "known": b["known"]})
    return out


def companies(conn):
    out = []
    for c in db.rows(conn.execute(
            "SELECT * FROM company WHERE disqualifier IS NULL AND (icp_fit=1 OR score>=70) AND status IN ('qualified','flagged','contacted','replied') "
            "ORDER BY status IN ('contacted','replied') DESC, score DESC, id LIMIT 12")):
        k = contacts.primary_contact(conn, c["id"]) or {}
        links = {}                                       # one per page, with the quote that says the most about compliance
        for e in db.rows(conn.execute("SELECT dim, source_url, quote FROM evidence WHERE company_id=? AND positive=1 "
                                      "AND method<>'absent' ORDER BY id", (c["id"],))):
            old = links.get(e["source_url"])
            if not old or _telling(e) < _telling(old):
                links[e["source_url"]] = e
        links = list(links.values())[:5]
        why = json.loads(c["reasons_json"] or "[]") or [f"{rubric.PHRASES.get(e['dim'], e['dim'].replace('_', ' '))}: {e['quote'][:110]}" for e in links if e["quote"]]
        out.append({"id": c["id"], "name": c["name"] or c["website"], "website": c["website"], "score": c["score"],
                    "stage": c["funding_stage"], "rubric": points(c), "bar": rubric.QUALIFY, "why": why[:4], "news": c["source_url"],
                    "links": links, "person": k.get("name"), "title": k.get("title"), "email": k.get("email")})
    return out


def _text(final):
    return final.split("\n\n", 1)[-1] if final.startswith("Subject:") else final


def conversations(conn):
    msgs = {}
    for s in db.rows(conn.execute("SELECT s.*, d.body_html FROM send s LEFT JOIN draft d ON d.id=s.draft_id ORDER BY s.id")):
        msgs.setdefault(s["company_id"], []).append({"at": s["sent_at"], "o": -1 if s["kind"] == "outreach" else 1, "who": "us", "subject": s["subject"],
                                                    "text": _text(s["final_text"]), "html": rich.clean(s["body_html"] or "") or None, "auto": s["kind"] == "answer"})
    for m in db.rows(conn.execute("SELECT m.*, b.company_id FROM booking_message m JOIN booking b ON b.id=m.booking_id ORDER BY m.id")):
        msgs.setdefault(m["company_id"], []).append({"at": m["at"], "o": 1, "who": "us", "subject": m["subject"],
                                                    "text": m["body"], "auto": True})
    for r in db.rows(conn.execute("SELECT * FROM reply ORDER BY id")):
        text = replies.strip_quoted(r["body"])
        read = json.loads(r["reading_json"]) if r["reading_json"] else auto.reading({}, r["detail"] or r["classification"], text)
        msgs.setdefault(r["company_id"], []).append({"at": r["received_at"], "o": 0, "who": "them", "text": text, "reading": read,
                                                    "seconds": r["answered_s"], "second": json.loads(r["second_json"]) if r["second_json"] else None, "open": not r["resolved"], "waiting": not r["resolved"] and r["handled_by"] == "human"})
    out = []
    for cid, ms in msgs.items():
        ms.sort(key=lambda m: (m["at"], m["o"]))
        theirs = [m for m in ms if m["who"] == "them"]
        k = contacts.primary_contact(conn, cid) or {}
        out.append({"id": cid, "person": k.get("name"), "name": conn.execute("SELECT COALESCE(name, website) FROM company WHERE id=?", (cid,)).fetchone()[0],
                    "label": theirs[-1]["reading"]["label"] if theirs else "No reply yet", "messages": ms, "last": ms[-1]["at"],
                    "last_in": theirs[-1]["at"] if theirs else "", "waiting": bool(theirs and theirs[-1]["waiting"])})
    return sorted(out, key=lambda c: (c["last_in"], c["last"]), reverse=True)


def meetings(conn):
    out = []
    for b in db.rows(conn.execute("SELECT b.*, COALESCE(c.name, c.website) name FROM booking b JOIN company c ON c.id=b.company_id "
                                  "ORDER BY b.updated_at DESC")):
        st = json.loads(b["state_json"])
        booked = st.get("confirmed_time") if st.get("event_id") else None
        out.append({"id": b["company_id"], "name": b["name"], "time": cal.fmt(booked) if booked else None, "invite": bool(booked),
                    "offered": [cal.fmt(t) for t in st.get("times_proposed") or []] if not booked else [],
                    "status": b["status"], "note": b["note"]})
    return out


def log(conn, names, limit=40):
    out = []
    read = {r["id"]: json.loads(r["reading_json"])["label"] for r in conn.execute("SELECT id, reading_json FROM reply WHERE reading_json IS NOT NULL")}
    for a in db.rows(conn.execute("SELECT * FROM audit_log WHERE company_id IS NOT NULL OR action IN ('reply_unmatched','paused','resumed') ORDER BY id DESC LIMIT 400")):
        d = json.loads(a["detail_json"] or "{}")
        if a["action"] == "reply_labelled":                # the same word as in the reading panel
            d["label"] = read.get(d.get("reply_id"), d.get("label"))
        line = sentence(a["action"], names.get(a["company_id"], "someone"), d, a["actor"])
        if line and a["action"] == "reply_unmatched" and out and out[-1].get("n"):
            out[-1]["n"] += 1                              # one line, not one for every newsletter
            out[-1]["text"] = f"Got {out[-1]['n']} emails that fit no single company: left alone"
            continue
        if line:
            out.append({"at": a["at"], "text": line, "kind": "quiet" if a["action"] == "auto_silent" else "",
                        **({"n": 1} if a["action"] == "reply_unmatched" else {})})
        if len(out) == limit:
            break
    return out


def sentence(action, who, d, actor):
    if action == "auto_silent":
        return f"{'Left for you' if d.get('person') else 'Deliberately did not reply'}: {who} ({str(d.get('why', '')).removeprefix('left for you: ')})"
    if action == "auto_replied":
        gap = f". Said plainly it cannot confirm: {d['missing']}" if d.get("missing") else ""
        safe = f". Used the fixed safe text: {d['replaced']}" if d.get("replaced") else ""
        return f"Replied to {who} in {d.get('seconds')} seconds: {d.get('what')}{gap}{safe}"
    if action == "sent" and not d.get("automatic"):
        return f"Sent an email to {who} after you approved it"
    if action == "booked_call_change":
        return f"{who} wrote about the booked call: " + {
            "moved": "moved it", "offered": "offered other times", "cancelled": "cancelled it", "none": "nothing to change"
        }.get(d.get("decision"), "the call was left as it is")
    return {"draft_edited": f"You edited the draft for {who}" if actor == "human" else None,
            "draft_rejected": f"You rejected the draft for {who}",
            "reply_labelled": f"Read the reply from {who}: {str(d.get('label', '')).replace('_', ' ')}",
            "reply_to_booking_agent": f"Read the reply from {who} about call times",
            "booking_started": f"{who} said yes: checking the calendar",
            "booking_times_sent": None if auto.enabled() else f"Offered {who} call times",
            "booking_escalated": f"Handed {who} to you: {d.get('why') or 'the agent could not decide'}",
            "send_blocked": f"Did not send to {who}: {'; '.join(d.get('blocks') or [])[:160]}",
            "send_failed": f"Sending to {who} failed: {str(d.get('error', ''))[:120]}",
            "send_unconfirmed": f"Unclear whether the email to {who} went out: checking Sent mail before anything else",
            "paused": "You paused everything: nothing is read or sent",
            "resumed": "You resumed the agent",
            "reply_unmatched": "Got an email that fits no single company: left alone"}.get(action)
