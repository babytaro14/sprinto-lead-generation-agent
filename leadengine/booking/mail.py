"""The agent's only email: a fixed template that lists times. No free text from the model, no claims, so it needs
no claim check; it still goes through the do-not-email list, the redirect to your own inbox, and the audit log.
(The human approval gate stays on every email with content: drafts. This narrow path is for times only.)"""
from .. import config, db
from ..outreach import attempts, guardrails, senders
from .calendar import Permanent, Transient, Unconfirmed, fmt

TEMPLATE = ("Hi {first},\n\n{lead}\n\n{times}\n\n{tail}\n\nBest,\n{sender}")


def render(first, times, reply_round, lead_text=None):
    lead = ("Thanks for getting back to me. Would one of these work for a {m}-minute call?" if reply_round == 0
            else "No problem, thanks for letting me know. Would one of these suit you better?").format(
        m=config.env_int("MEETING_MINUTES", 30))
    if len(times) == 1:
        lead = "That time works on my side. Shall I send the invite for:"
    lead = lead_text or lead             # set by code when a booked call is being changed (change.py)
    tail = "Just reply with the one that suits, or send a time that does and I'll check it."
    return TEMPLATE.format(first=first, lead=lead, times="\n".join(f"- {fmt(t)}" for t in times), tail=tail,
                           sender=config.env("SENDER_NAME", "Growth Lead"))


def send_times(conn, b, state, times):
    contact = db.one(conn.execute("SELECT * FROM contact WHERE id=?", (b["contact_id"],))) or {}
    company = db.get_company(conn, b["company_id"])
    to = contact.get("email")
    if not to:
        raise Permanent("no contact email")
    if guardrails.suppressed(conn, to):
        raise Permanent("contact is on the do-not-email list")
    first = (contact.get("name") or "there").split()[0]
    lead, answer = state.get("lead"), state.pop("answer_first", None)
    if answer:                           # they asked something too: one email answers it and offers the times
        lead = f"{answer}\n\n" + (lead or f"Would one of these work for a {config.env_int('MEETING_MINUTES', 30)}-minute call?")
    _deliver(conn, b, contact, company, render(first, times, state["reply_round"], lead))
    db.audit(conn, "booking_times_sent", "system", b["company_id"], times=times, real=senders.get_sender(conn).real)


def send_note(conn, b, body):
    """A short confirmation written by code (booked, moved, cancelled). Only used when replies are automatic."""
    contact = db.one(conn.execute("SELECT * FROM contact WHERE id=?", (b["contact_id"],))) or {}
    if not contact.get("email") or guardrails.suppressed(conn, contact["email"]):
        raise Permanent("contact cannot be emailed")
    _deliver(conn, b, contact, db.get_company(conn, b["company_id"]), body)


def _deliver(conn, b, contact, company, body):
    to = contact["email"]
    orig = db.one(conn.execute("SELECT subject, thread_id FROM send WHERE company_id=? AND kind='outreach' "
                               "ORDER BY id LIMIT 1", (b["company_id"],))) or {}
    subject = "Re: " + (orig.get("subject") or f"{company['name']} + Sprinto")
    sender = senders.get_sender(conn)
    redirect = config.env("REDIRECT_TO")
    if sender.real and (not redirect or "@" not in redirect):
        raise Permanent("REDIRECT_TO is not set: this build only delivers to your own inbox")
    out_subject, out_body = subject, body
    if redirect:
        out_subject, out_body = senders.envelope(subject, body, contact, company, (
            f"[DEMO REDIRECT] Booking agent, written for {contact.get('name') or 'the contact'} <{to}> at "
            f"{company['name']}. Reply to this thread as the prospect.\n\n"))
    deliver = redirect if sender.real else to
    msg = senders.build_message(None, deliver, out_subject, out_body, reply_to=redirect or None)
    a = {"booking_id": b["id"], "company_id": b["company_id"], "subject": subject, "body": body, "intended_to": to,
         "delivered_to": deliver if sender.real else None, "thread_id": orig.get("thread_id")}
    try:
        res = attempts.deliver(conn, sender, msg, **a)
    except senders.SendUnknown as e:
        raise Unconfirmed(f"the email with times may or may not have gone out ({e}): check your Sent mail")
    except senders.SendError as e:
        txt = str(e)
        raise (Transient if "429" in txt or "timeout" in txt.lower() or "network" in txt.lower() else Permanent)(txt)
    record(conn, {**a, "provider": sender.name, "real": 1 if sender.real else 0}, res)


def record(conn, a, res):
    conn.execute("INSERT INTO booking_message(booking_id, subject, body, provider, real, message_id, thread_id,"
                 " intended_to, delivered_to) VALUES (?,?,?,?,?,?,?,?,?)",
                 (a["booking_id"], a["subject"], a["body"], a["provider"], a["real"], res.get("message_id"),
                  res.get("thread_id") or a["thread_id"], a["intended_to"], a["delivered_to"]))
