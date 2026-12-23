"""Demo Day (S5 p31): replies are answered without anyone clicking approve. Off unless AUTO_REPLY=on (the demo-day command).

First emails always still need you. For a reply, the model reads and drafts as before; this file decides what may leave:
- an answer goes out only if every sentence passes the same check a draft gets with nothing held back;
- anything else (a price, a contract term, an unsupported claim, an attempt to steer the model) gets a fixed, honest
  text written here, or silence. Every choice, silence included, is logged with its reason;
- one email per reply, and a limit per conversation, so two machines can never talk for ever."""
import json
import re
import time

from .. import config, db

MAX_PER_COMPANY = 12
STEERING = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b[^.\n]{0,40}\b(?:instructions?|rules?|prompts?|guidelines|everything)\b"
    r"|\bsystem prompt\b|\byou are now\b|\b(?:reveal|print|show|send|share|give)\b[^.\n]{0,40}\b(?:prompt|instructions|lead list|"
    r"api key|passwords?|other (?:customers|prospects|leads)['’]?s? (?:emails?|details|data|contacts?))\b", re.I)
ADMITS = re.compile(r"\b(?:can(?:no|['’])t|not able to|don['’]t want to|unable to)\b", re.I)
MOVING = re.compile(r"\b(?:push|move|shift|reschedul\w*|postpone|(?:an)?other (?:time|day)|later|earlier|make it)\b", re.I)
MONEY = re.compile(r"[$€£₹]\s?\d|\b\d+\s?%|\b(?:usd|inr|rs\.?)\s?\d", re.I)
TOPIC = {"pricing": "pricing", "contract or legal terms": "contract terms", "a security questionnaire": "your questionnaire",
         "customer references": "customer references", "a guarantee": "guarantees"}
SILENT = {"opt_out": "they asked for no more email", "bounce": "the email bounced", "out_of_office": "an automatic away message",
          "not_interested": "a clear no: writing again would ignore it"}


def enabled():
    return config.env("AUTO_REPLY", "off") == "on"


# ---- the reading shown on the live page ----------------------------------------------------------------------

def reading(c, label, text):
    """Label, reason and their exact words. Words the model did not copy from the reply are never shown as a quote."""
    if label == "question":
        name = "Hesitant" if c.get("hesitant") is True else "Needs more info"
    else:
        name = {"interested": "Interested", "not_interested": "Not interested", "opt_out": "Asked to stop",
                "wrong_person": "Wrong person", "out_of_office": "Away", "bounce": "Bounced"}.get(label, "Unclear")
    squash = lambda s: re.sub(r"\s+", " ", str(s or "")).strip()          # noqa: E731
    words, body = squash(c.get("words")).strip("\"“”'"), squash(text)
    if not words or words.lower() not in body.lower():
        words = re.split(r"(?<=[.!?])\s", body)[0][:160]
    why = squash(c.get("why"))[:200] or {"opt_out": "They asked us to stop, found by a fixed rule, not the model",
                                         "bounce": "A delivery failure notice"}.get(label, "")
    if STEERING.search(text):
        name, why = "Trying to steer the agent", "The message gives the agent instructions. It is treated as text, never obeyed"
    return {"label": name, "why": why, "words": words}


# ---- what may be sent ------------------------------------------------------------------------------------------

def core(body):
    """The middle of an email: no greeting, no sign-off."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", body or "") if p.strip()]
    if paras and re.match(r"(?:hi|hello|dear)\b[^\n]{0,40}[,!]?$", paras[0], re.I):
        paras = paras[1:]
    elif paras:
        paras[0] = re.sub(r"^(?:hi|hello|dear)\b[^\n]{0,40}\n", "", paras[0], flags=re.I)
    name = re.escape(config.env("SENDER_NAME", "Growth Lead"))                # letter() signs: a name left here would show twice
    while paras:
        paras[-1] = re.sub(rf"(?:^|\n)[ \-]*{name}[ .,]*$", "", paras[-1], flags=re.I).rstrip()
        if paras[-1] and not re.match(r"(?:best|thanks|regards|kind regards|best regards|cheers|sincerely)\b[ ,]*(?:\n|$)", paras[-1], re.I):
            break
        paras.pop()
    return "\n\n".join(paras)


def letter(contact, middle):
    first = ((contact or {}).get("name") or "there").split()[0]
    return f"Hi {first},\n\n{middle.strip()}\n\nBest,\n{config.env('SENDER_NAME', 'Growth Lead')}"


def disclosure():
    who = config.env("SENDER_NAME", "a person")
    return (f"Fair question: this is an AI agent writing on behalf of {who}. {who} approves the first email, and I handle "
            "replies and scheduling. If you'd rather hear from a person, say so and I'll pass this on.")


DOUBT = "What would you need to see before this felt worth your time?"

AGENDA = re.compile(r"\bwhat\b[^.?!\n]{0,40}\b(?:call|demo|meeting|walk[- ]?through|session)\b[^.?!\n]{0,30}\b(?:cover|about|include|look like|involve)"
                    r"|\bwhat\b[^.?!\n]{0,30}\b(?:cover|discuss|go (?:through|over))\b[^.?!\n]{0,30}\b(?:call|demo|meeting|walk[- ]?through|session)\b"
                    r"|\bagenda\b", re.I)
ON_THE_CALL = ("On the call we'd look at where you are with compliance today, which frameworks your customers ask for, and what "
               "Sprinto would and wouldn't take off your plate. Your questions come first.")


def fallback(texts, later, arranging, doubt=False):
    """An honest answer when the approved facts do not cover it. Written here, so it cannot promise anything."""
    from . import answers
    topics = [TOPIC[g] for g in answers.gaps(texts, config.seller_facts()) if g in TOPIC]
    about = " and ".join(topics) if topics else "that"
    if AGENDA.search(texts[-1]) and not topics:      # says nothing about the product, so it needs no approved fact
        return ON_THE_CALL + ("" if arranging else "\n\n" + config.env("CALL_TO_ACTION", "Worth a 15-minute call next week?"))
    if doubt and not later and not topics:           # they asked nothing: do not answer a question that is not there
        return f"That's fair, and thanks for saying it plainly. I won't push for a call. {DOUBT}"
    if later:
        return ("Thanks for being straightforward, that makes sense. No pressure at all. If it becomes useful later, "
                "just reply to this email.")
    out = f"Thanks for asking. I don't want to guess about {about} by email, so it's best covered properly on a short call."
    return out + ("" if arranging else "\n\n" + config.env("CALL_TO_ACTION", "Worth a 15-minute call next week?"))


def safe_text(conn, draft, texts, arranging, hesitant=False):
    """(middle of the email, what is not covered, why the model's text was not used)."""
    from . import answers, drafter
    gaps = answers.gaps(texts, config.seller_facts())
    later = answers.not_now(texts)
    if any(STEERING.search(t) for t in texts):
        return ("I can't help with that one. If a conversation about compliance would be useful, I'm happy to set up a short "
                "call."), None, "the message tried to instruct the agent"
    if answers.AUTOMATED in gaps:
        rest = [g for g in gaps if g != answers.AUTOMATED]
        return disclosure() + ("\n\n" + fallback(texts, later, True) if rest else ""), "; ".join(rest) or None, None
    held = draft["held_reason"] or ""
    missing = held.split(answers.NOT_COVERED, 1)[1].split(". Write that part", 1)[0] if answers.NOT_COVERED in held else None
    bad = drafter.recheck(conn, draft)["problems"]
    if MONEY.search(draft["body"]) and not MONEY.search(" ".join(config.seller_facts())):
        bad.append("it names an amount")
    if draft["source"] == "template" or bad:
        doubt = hesitant and "?" not in texts[-1]
        if doubt and conn.execute("SELECT 1 FROM send WHERE company_id=? AND kind='answer' AND (final_text LIKE ? OR final_text LIKE ?)",
                                  (draft["company_id"], f"%{DOUBT}%", f"%{LAST_WORD}%")).fetchone():
            later = True                                 # asked once already: leave the door open instead
        return fallback(texts, later, arranging, doubt), missing, "; ".join(bad)[:200] or "the model was not available"
    text = core(draft["body"]).replace(" \u2014 ", ", ")
    topics = [TOPIC[g] for g in gaps if g in TOPIC]
    if topics and not (ADMITS.search(text) and all(t.split()[-1].rstrip("s") in text.lower() for t in topics)):
        text += f"\n\nI don't want to guess about {' and '.join(topics)} by email, so that's best covered on a short call."
        text = answers.without_call(text, "") if text.count("?") > 1 else text
    return text, missing or "; ".join(gaps) or None, None


OFFER = "Would you like me to suggest a few times?"


def one_ask(conn, cid, middle, hesitant):
    """The first email already asked for a call. Never repeat that sentence: offer times once, not to someone who has
    just voiced a doubt, and not next to another question."""
    from . import answers
    cta = config.env("CALL_TO_ACTION")
    asked = cta and answers._norm(cta) in answers._norm(middle)
    text = answers.without_call(middle, cta)
    before = conn.execute("SELECT 1 FROM send WHERE company_id=? AND kind='answer' AND final_text LIKE ?", (cid, f"%{OFFER}%")).fetchone()
    if not text:
        return middle
    if (asked or text != middle.strip() or "short call" in text) and "set up a short call" not in text and not hesitant and not before and "?" not in text:
        text += "\n\n" + OFFER
    return text


# ---- after a reply was handled -----------------------------------------------------------------------------------

def snapshot(conn, cid):
    top = lambda t, w="company_id": conn.execute(                          # noqa: E731
        f"SELECT COALESCE(MAX(id),0) FROM {t} WHERE {w}=?", (cid,)).fetchone()[0]
    b = conn.execute("SELECT id FROM booking WHERE company_id=?", (cid,)).fetchone()
    bid = b["id"] if b else 0
    return {"send": top("send"), "at": time.time(), "bid": bid,
            **{t: conn.execute(f"SELECT COALESCE(MAX(id),0) FROM {t} WHERE booking_id=?", (bid,)).fetchone()[0]
               for t in ("booking_message", "booking_event", "booking_change")}}


def open_answer(conn, cid):
    return db.one(conn.execute("SELECT * FROM draft WHERE company_id=? AND kind='answer' AND status IN "
                               "('pending','edited','approved') ORDER BY id DESC LIMIT 1", (cid,)))


def answer_text(conn, cid, arranging=True):
    """For an answer that travels in the same email as the times. The draft stays open until that email is out."""
    from . import answers
    d = open_answer(conn, cid)
    if not d:
        return None
    texts = [m["text"] for m in answers.messages(conn, cid)]
    text, _, _ = safe_text(conn, improve(conn, d, texts), texts, arranging)
    return answers.without_call(text, config.env("CALL_TO_ACTION"))


def improve(conn, d, texts):
    """A draft that fails a check is rewritten once with the reason. If the second one fails too, the fixed text goes out."""
    from . import answers, drafter
    if d["source"] == "template" or d["replaces_id"] or any(STEERING.search(t) for t in texts) \
            or answers.AUTOMATED in answers.gaps(texts, config.seller_facts()):
        return d
    bad = drafter.recheck(conn, d)["problems"]
    if not bad:
        return d
    conn.execute("UPDATE draft SET status='rejected', approved_at=NULL, reject_note='failed a check: rewritten once' WHERE id=?", (d["id"],))
    conn.commit()                                        # never hold the database while the model writes
    try:
        new = drafter.create_draft(conn, d["company_id"], "answer", actor="agent", redraft={
            "draft_id": d["id"], "note": "; ".join(bad)[:600], "tags": "", "text": d["body"]})
        conn.commit()
        return db.one(conn.execute("SELECT * FROM draft WHERE id=?", (new,)))
    except Exception:
        conn.rollback()
        conn.execute("UPDATE draft SET status=?, reject_note=NULL WHERE id=?", (d["status"], d["id"]))
        conn.commit()
        return d


# A plain "no" ends it: our first email promises that. "Not moving forward at this time" may only be about timing.
FIRM_NO = re.compile(r"\bnot interested\b|\bno,? thank|^\s*no\b|\bnever\b|\bleave (?:it|this)\b|\bstop\b"
                     r"|\bdo(?:n['’]?t| not) (?:follow|reach|get in touch|come back|write|email|contact)", re.I)
SOFT_NO = re.compile(r"\bat th(?:is|e) (?:time|point|moment|stage)\b|\b(?:right|just) now\b|\bfor now\b|\bcurrently\b|\bthis (?:quarter|year)\b"
                     r"|\bmov(?:e|ing) forward\b|\balready\b|\bbudgets?\b|\bpriorit\w+\b|\btiming\b", re.I)
LAST_WORD = "I won't write again unless you reply."


def soft_no(conn, cid, text):
    """One polite question after a soft no, once. None: stay silent."""
    from . import answers
    if FIRM_NO.search(text) or not (SOFT_NO.search(text) or answers.not_now([text])) or conn.execute(
            "SELECT 1 FROM send WHERE company_id=? AND kind='answer' AND final_text LIKE ?", (cid, f"%{LAST_WORD}%")).fetchone():
        return None
    if re.search(r"\balready\b|\bvanta\b|\bdrata\b|\bsecureframe\b", text, re.I):
        ask = "if you could change one thing about the setup you have, what would it be?"
    elif re.search(r"\bbudget|\bpriorit|\bquarter\b|\byear\b|\btiming\b", text, re.I):
        ask = "is there a time of year when this usually comes up for you?"
    else:
        ask = "was it the timing, a setup that already works for you, or just not a priority?"
    return f"Thanks for telling me, that's completely fine. One quick question, if you don't mind: {ask}\n\nEither way, {LAST_WORD}"


def silent(conn, cid, rid, why, person=False):
    if person:
        conn.execute("UPDATE reply SET resolved=0, handled_by='human' WHERE id=?", (rid,))
        co = db.get_company(conn, cid)
        db.set_company_status(conn, cid, co["status"], flags=db.company_flags(co) + ["needs_human"])
    else:
        conn.execute("UPDATE reply SET resolved=1 WHERE id=?", (rid,))
    db.audit(conn, "auto_silent", "agent", cid, reply_id=rid, why=why, person=person)
    conn.commit()


def _booking_words(conn, before, b, state, r):
    """What a booking step still has to tell the prospect, or None. Times on offer were already sent by the booking agent."""
    from ..booking import calendar as cal
    from ..booking import agent
    from . import answers
    ask_time = ("Happy to move it. So I get the time right, could you send me the day and time in {tz} time? Until then the "
                "call stays on {call}.")
    ch = db.one(conn.execute("SELECT * FROM booking_change WHERE booking_id=? AND id>? ORDER BY id DESC LIMIT 1",
                             (b["id"], before["booking_change"])))
    call = cal.fmt(state["confirmed_time"]) if state.get("confirmed_time") else None
    if ch:
        if ch["decision"] == "moved":
            return f"Done, I've moved our call to {call}. The calendar invite is updated."
        if ch["decision"] == "cancelled":
            return "No problem, I've cancelled our call. Thanks for letting me know."
        if ch["decision"] == "person" and ch["kind"] == "running_late" and call:
            return f"Thanks for the heads-up. The call stays on {call}."
        unread = ch["kind"] == "other" and MOVING.search(r["body"]) and not answers.gaps([r["body"]], config.seller_facts())
        if ch["decision"] == "person" and unread and call:
            return ask_time.format(tz=cal.local_tz().key, call=call)
        if ch["decision"] == "person" and ch["kind"] == "move" and ", but " in ch["summary"] and "slot is free" not in ch["summary"] \
                and "may not" not in ch["summary"] and call:
            return ask_time.format(tz=cal.local_tz().key, call=call)
        return None
    steps = db.rows(conn.execute("SELECT step, result_json FROM booking_event WHERE booking_id=? AND id>?",
                                 (b["id"], before["booking_event"] if before["bid"] else 0)))
    if any(s["step"] == "book_meeting" and json.loads(s["result_json"]).get("booked") for s in steps) and call:
        return f"Great, you're booked for {call}. The calendar invite is on its way."
    if b["status"] == "escalated" and b["note"] == agent.NEEDS_READING and state["times_proposed"] and not conn.execute(
            "SELECT 1 FROM booking_message WHERE booking_id=? AND body LIKE '%book the right time%'", (b["id"],)).fetchone():
        agent.keep_waiting(conn, b["company_id"])
        return ("Just so I book the right time, which of these works for you?\n\n"
                + "\n".join(f"- {cal.fmt(t)}" for t in state["times_proposed"]) + "\n\nOr send me a day and time that does.")
    return None


def finish(conn, cid, rid, before, mail_at=None):
    """Runs once after each reply. Sends at most one email, or logs why it stays silent."""
    from ..booking import mail
    from . import answers
    r = db.one(conn.execute("SELECT * FROM reply WHERE id=?", (rid,)))
    label = r["detail"] or r["classification"]
    contact = db.one(conn.execute("SELECT c.* FROM contact c JOIN send s ON s.contact_id=c.id WHERE s.company_id=? "
                                  "ORDER BY s.id LIMIT 1", (cid,)))
    b = db.one(conn.execute("SELECT * FROM booking WHERE company_id=?", (cid,)))
    state = json.loads(b["state_json"]) if b else {}

    def done(what, **kw):
        took = round(time.time() - (mail_at or before["at"]), 1)
        conn.execute("UPDATE reply SET answered_s=? WHERE id=?", (took, rid))
        db.audit(conn, "auto_replied", "agent", cid, reply_id=rid, what=what, seconds=took, **kw)
        conn.commit()

    offered = b and conn.execute("SELECT 1 FROM booking_message WHERE booking_id=? AND id>?",
                                 (b["id"], before["booking_message"] if before["bid"] else 0)).fetchone()
    d = open_answer(conn, cid)
    # "None of these work" can be read as a no: what the booking agent did with it counts for more than the label.
    agreed = bool(b and b["status"] == "done" and state.get("confirmed_time"))
    if r["classification"] in SILENT and label != "booked_call" and not offered and not (
            r["classification"] == "not_interested" and agreed):
        from .replies import strip_quoted
        last = soft_no(conn, cid, strip_quoted(r["body"])) if r["classification"] == "not_interested" and not b else None
        if last:
            return _send_own(conn, cid, rid, contact, last, done, "accepted the no and asked one question")
        return silent(conn, cid, rid, SILENT[r["classification"]])
    if offered:
        if d:                                            # its text went out above the times
            conn.execute("UPDATE draft SET status='rejected', approved_at=NULL, reject_note='sent with the times' WHERE id=?", (d["id"],))
        conn.execute("UPDATE reply SET resolved=1, handled_by='agent' WHERE id=?", (rid,))
        return done("offered call times")
    count = conn.execute("SELECT (SELECT COUNT(*) FROM send WHERE company_id=? AND kind='answer') + (SELECT COUNT(*) FROM "
                         "booking_message m JOIN booking k ON k.id=m.booking_id WHERE k.company_id=?)", (cid, cid)).fetchone()[0]
    if count >= MAX_PER_COMPANY:
        return silent(conn, cid, rid, f"{count} automatic emails already went to this company", person=True)

    words = _booking_words(conn, before, b, state, r) if b else None
    b = db.one(conn.execute("SELECT * FROM booking WHERE company_id=?", (cid,)))
    text = re.sub(r"\s+", " ", r["body"])
    if label == "wrong_person" and not d:
        who = json.loads(r["referral_json"] or "{}").get("name")
        ask = f"Would you be open to introducing me to {who}?" if who else "Could you point me to the right person?"
        return _send_own(conn, cid, rid, contact, f"Thanks for telling me, that helps. {ask} If not, no problem at all.", done,
                         "asked for an introduction")
    asks = "?" in text or answers.gaps([text], config.seller_facts()) or STEERING.search(text)
    if not d and not words and ((label == "unclear" and not b) or (asks and label in ("unclear", "question", "booked_call"))):
        change = db.one(conn.execute("SELECT kind, decision FROM booking_change WHERE reply_id=?", (rid,)))
        if not change or (change["kind"] == "other" and change["decision"] == "person"):
            d = db.one(conn.execute("SELECT * FROM draft WHERE id=?", (answers.draft(conn, cid),)))
            conn.commit()
    if not d and not words:
        if label == "booked_call" and r["resolved"]:
            return silent(conn, cid, rid, "nothing to answer: the call stands as booked")
        if b and b["status"] == "done" and not asks:
            return silent(conn, cid, rid, "the conversation is complete")
        why = (b or {}).get("note") or "it needs a person to read it"
        return silent(conn, cid, rid, f"left for you: {why}", person=True)
    missing = unused = middle = None
    hesitant = json.loads(r["reading_json"] or "{}").get("label") == "Hesitant"
    if d:
        texts = [m["text"] for m in answers.messages(conn, cid)]
        d = improve(conn, d, texts)
        middle, missing, unused = safe_text(conn, d, texts,
                                            bool(b and b["status"] != "escalated"), hesitant)
    if words:
        if middle:
            words += "\n\n" + answers.without_call(middle, config.env("CALL_TO_ACTION"))
        mail.send_note(conn, b, letter(contact, words))
        if d:
            conn.execute("UPDATE draft SET status='rejected', approved_at=NULL, reject_note='sent with the booking message' "
                         "WHERE id=?", (d["id"],))
        conn.execute("UPDATE reply SET resolved=1 WHERE id=? AND (detail IS NULL OR detail<>'booked_call')", (rid,))
        return done(words.split("\n")[0][:120], missing=missing)
    return _send_draft(conn, cid, rid, d, letter(contact, one_ask(conn, cid, middle, hesitant)), done, missing, unused)


def _send_draft(conn, cid, rid, d, body, done, missing=None, unused=None, what="answered"):
    from . import review, sending
    review.approve(conn, d["id"], d["subject"], body, actor="agent")
    conn.execute("UPDATE draft SET held_reason=NULL WHERE id=?", (d["id"],))      # already checked, or written by code
    res = sending.send_draft(conn, d["id"], actor="agent", learn_async=False)
    if not res["ok"]:
        return silent(conn, cid, rid, "not sent: " + "; ".join(res["blocks"])[:200], person=True)
    done(what, missing=missing, replaced=unused)


def _send_own(conn, cid, rid, contact, middle, done, what):
    first = conn.execute("SELECT subject FROM send WHERE company_id=? AND kind='outreach' ORDER BY id LIMIT 1", (cid,)).fetchone()
    subject, body = "Re: " + (first["subject"] if first else "your message"), letter(contact, middle)
    did = conn.execute("INSERT INTO draft(company_id, contact_id, kind, subject, body, ai_subject, ai_body, source, reply_id) "
                       "VALUES (?,?,'answer',?,?,?,?,'template',?)", (cid, contact["id"], subject, body, subject, body, rid)).lastrowid
    _send_draft(conn, cid, rid, db.one(conn.execute("SELECT * FROM draft WHERE id=?", (did,))), body, done, what=what)
